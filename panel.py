"""Game panel configuration. Credentials cross a private socket only, never the file protocol."""

import json
import math

from decisions import ZHIPU_MODEL, ZHIPU_URL
from usage import ratio

GOALS = {
    "default": None,
    "clues": "优先调查环境和证物，获取新线索后结束本轮调查，避免危险与重复。",
    "safe": "稳妥推进案件，优先避免损失体力、士气、金钱或承担不可逆风险。",
    "talk": "优先和平交流，追问可用线索，尊重当事人，结束无新信息的对话。",
}


def write(folder, name, obj):
    tmp = folder / (name + ".pending")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False))
    tmp.replace(folder / name)


def initial(args):
    return dict(
        goal="default",
        effort=args.effort,
        explore=args.explore,
        limit=args.limit,
        requests=args.max_requests,
        solo=not args.ask_single,
        budget=args.budget_usd or 0,
        priced=args.model == ZHIPU_MODEL and args.url == ZHIPU_URL,
    )


def valid(config, original):
    if not isinstance(config, dict) or set(config) != set(original):
        return False
    if type(config["solo"]) is not bool or config["priced"] is not original["priced"]:
        return False
    if config["goal"] not in tuple(GOALS) or config["effort"] not in ("low", "high", "max"):
        return False
    for k, lo, hi in [("limit", 1, 300), ("requests", 1, 100), ("explore", 0, 10)]:
        if type(config[k]) is not int or not lo <= config[k] <= hi:
            return False
    b = config["budget"]
    if type(b) not in (int, float) or not math.isfinite(b):
        return False
    return 0 < b <= 2 if config["priced"] else b == 0


def recent(rows, count=5):
    window = rows[-count:]
    known = [r for r in window if "cached" in r]
    hits = sum(r["cached"] for r in known)
    total = sum(r["prompt"] for r in known)
    return dict(
        recentPct=ratio(hits, total),
        covered=len(known),
        window=len(window),
        recentTokens=total,
        recentCached=hits,
    )


def apply(driver, config):
    args = driver.args
    base = driver.original
    if not valid(config, base):
        raise RuntimeError("面板设置无效，停止操作")
    args.goal = GOALS[config["goal"]] or driver.default_goal
    args.effort = config["effort"]
    args.explore = config["explore"]
    args.limit = config["limit"]
    args.ask_single = not config["solo"]
    driver.meter.limit = config["requests"]
    driver.meter.budget = config["budget"] or None


def update(driver, phase, lock=False):
    if not getattr(driver.args, "panel", False):
        return
    driver.activity.poll()
    driver.phase = phase
    info = driver.meter.summary()
    write(
        driver.folder,
        "hud",
        dict(
            phase=phase,
            lock=lock,
            memories=len(getattr(driver.book, "cards", [])),
            lastUSD=driver.meter.rows[-1].get("usd") if driver.meter.rows else None,
            calls=info["calls"],
            usd=info.get("usd"),
            unknown=info["unknown_usage"],
            partial=info["calls"] != info["cache_covered_calls"],
            steps=driver.stats["confirmed"],
            summary=driver.activity.shown,
            detail=getattr(driver.activity, "detail", driver.activity.shown),
        ),
    )


def endpoint(address):
    """Never reuse a credential across different endpoint URLs."""
    from urllib.parse import urlsplit

    if not isinstance(address, str) or len(address) > 500:
        raise ValueError("API 地址无效")
    address = address.strip().rstrip("/")
    url = urlsplit(address)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.query
        or url.fragment
        or "\\" in address
        or not address.isascii()
        or any(ord(c) <= 32 or ord(c) == 127 for c in address)
    ):
        raise ValueError("请填写不含账号和参数的 HTTPS 地址")
    if not url.path.endswith("/chat/completions"):
        address += "/chat/completions"
    return address


def receive(driver, sock):
    # Private Unix socketpair. No listening port, key file or command-line argument.
    try:
        raw = sock.recv(8192)
    except BlockingIOError:
        return
    try:
        data = json.loads(raw)
        config = data["settings"]
        target = endpoint(data["url"])
        key = data.get("key", "").strip()
        if not valid(config, driver.original):
            raise ValueError
        if not key and target != driver.args.url:
            raise ValueError
        if key and (
            len(key) > 4096 or not key.isascii() or not all(33 <= ord(c) <= 126 for c in key)
        ):
            raise ValueError
        if data.get("clear"):
            key = ""
        elif not key:
            key = driver.key
        if not key and not data.get("clear"):
            raise ValueError
        if target != driver.args.url and driver.meter.calls:
            # Never mix incompatible rates or send existing history to another service.
            sock.send(b"locked")
            return
        if target != driver.args.url:
            driver.reset_memory()
            driver.checkpoints = None
            driver.args.url = target
        if driver.key != key:
            driver.cache.items.clear()
        driver.key = key
        driver.meter.priced = target == ZHIPU_URL and driver.args.model == ZHIPU_MODEL
        apply(driver, config)
        if not driver.meter.priced:
            driver.meter.budget = None
        # Config contains the endpoint and key presence, never the key value.
        write(driver.folder, "config", dict(settings=config, url=target, hasKey=bool(key)))
        sock.send(b"ok" if key else b"empty")
        update(driver, "待命")
    except (ValueError, KeyError, TypeError, AttributeError):
        sock.send(b"invalid")


class Activity:
    """Only summarize confirmed milestones. Coalesce fast changes, never call a model."""

    def __init__(self, clock=None):
        import time

        self.clock = clock or time.monotonic
        self.last = None
        self.pending = None
        self.shown = "等待游戏进展。"
        self.subject = ""
        self.lines = 0
        self.answers = 0

    def queue(self, short, detail=None):
        self.pending = (short, detail or short)

    def event(self, kind, state=None, label="", finished=False):
        if kind == "explore":
            self.subject = {
                "Viscal (Broken Window)": "破窗",
                "Bathroom Mirror": "浴室镜子",
                "Ceiling Fan": "吊扇",
            }.get(label, "房间物件")
            self.lines = self.answers = 0
            self.queue("正在调查" + self.subject + "。", "已走近" + self.subject + "。正在调查。")
        elif kind in ("model", "single", "continue"):
            self.lines += 1
            if kind != "continue":
                self.answers += 1
            speaker = (state or {}).get("speaker", "")
            if finished:
                task = self.subject + "调查" if self.subject else "对话"
                self.queue(task + "已结束。", f"{task}已结束。共完成 {self.answers} 次回答。")
                self.lines = self.answers = 0
                self.subject = ""
            elif self.lines == 1 and not self.subject:
                who = speaker if speaker and len(speaker) <= 8 else "当前角色"
                self.queue(f"正在与{who}交谈。")
            elif kind == "model" and self.answers and self.answers % 4 == 0:
                task = "调查" + self.subject if self.subject else "对话"
                self.queue(f"{task}中，已回答 {self.answers} 次。")
        elif kind == "saved":
            self.queue("记忆已绑定到存档。")
        elif kind == "resumed":
            self.queue("已恢复这份存档的记忆。")
        elif kind == "reset":
            self.subject = ""
            self.lines = self.answers = 0
            self.queue("已切换进度，重新观察。")

    def poll(self):
        if not self.pending:
            return False
        now = self.clock()
        if self.last is not None and now - self.last < 30:
            return False
        self.shown, self.detail = self.pending
        self.pending = None
        self.last = now
        return True


def phase_for(state, remaining_targets):
    """Live availability is independent of the slower narrative summary."""
    if not state.get("enabled"):
        return "已暂停"
    if not state.get("active"):
        return "等切回"
    if state.get("loadingSave") or state.get("loading"):
        return "读档中"
    if state.get("confirm"):
        return "等确认"
    if state.get("inMenu") or state.get("inWorld") is False:
        return "等开局"
    if state["status"] == "dialogue":
        return "选答中" if state.get("options") else "等选项"
    if state.get("moving"):
        return "移动中"
    if remaining_targets > 0:
        if state.get("canMove") is False:
            return "等移动"
        if state.get("nearby"):
            return "调查中"
        return "等目标"
    return "等对白"
