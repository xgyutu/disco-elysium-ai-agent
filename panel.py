"""Game panel configuration. Credentials cross a private socket only, never the file protocol."""

import json
import math
import subprocess
import time

import disco_vault
import routes
from context import text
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
        leveling=False,
        advance=getattr(args, "advance", True),
        budget=args.budget_usd or 0,
        priced=args.model == ZHIPU_MODEL and args.url == ZHIPU_URL,
    )


def valid(config, original):
    if not isinstance(config, dict) or set(config) != set(original):
        return False
    if (
        type(config["advance"]) is not bool
        or type(config["leveling"]) is not bool
        or type(config["solo"]) is not bool
        or config["priced"] is not original["priced"]
    ):
        return False
    if config["goal"] not in tuple(GOALS) or config["effort"] not in (
        "low",
        "high",
        "max",
    ):
        return False
    for k, lo, hi in [("limit", 1, 300), ("requests", 1, 100), ("explore", 0, 10)]:
        if config[k] == "unlimited":
            continue
        if type(config[k]) is not int or not lo <= config[k] <= hi:
            return False
    b = config["budget"]
    if b == "unlimited":
        return config["priced"]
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
    args.explore = math.inf if config["explore"] == "unlimited" else config["explore"]
    args.limit = math.inf if config["limit"] == "unlimited" else config["limit"]
    args.ask_single = not config["solo"]
    args.leveling = config["leveling"]
    args.advance = config["advance"]
    driver.goal_key = config["goal"]
    driver.meter.limit = math.inf if config["requests"] == "unlimited" else config["requests"]
    driver.meter.budget = None if config["budget"] == "unlimited" else config["budget"] or None


MESSAGES = {
    "等线索": "两次未选路线，移动后重查",
    "等选择": "模型未选，请选一句后自动继续",
    "等跳出": "对话重复，请手动换个话题",
    "等点击确认": "未收到回执，请点一次继续",
    "等对白变化": "对白未确认，变化后继续",
    "等路线变化": "寻路未确认，移动后重查",
    "运行中": "正在读取游戏状态",
    "待命": "设置已应用，点开启继续",
    "已暂停": "已停止操作，点开启继续",
    "等切回": "游戏在后台，切回后继续",
    "读档中": "加载场景和存档记忆",
    "初始化": "等待游戏启动完成",
    "等确认": "请先处理游戏里的确认框",
    "等开局": "请读档或开始新游戏",
    "等移动": "游戏暂未允许角色移动",
    "等点击": "检测到游戏在等继续",
    "继续中": "已点继续，等游戏确认",
    "请手动": "未能推进，请手动点一次",
    "核对中": "正在校验模型选择",
    "等对白": "等对话，或开启任务导航",
    "调查完成": "可在设置中增加导航次数",
    "等提示": "请先处理角色身旁的提示",
    "等操作": "游戏暂时锁定了场景操作",
    "等目标": "没有可达目标，请检查门锁",
    "等选项": "等待游戏显示可用选项",
    "调查中": "正在检查任务与可达路线",
    "探索中": "正在寻找新线索和互动目标",
    "收集中": "正在收取容器里的物品",
    "选答中": "正在核对对话选项",
    "移动中": "正在走向调查目标",
    "需接管": "未确认进展，请手动接管",
    "连接失败": "连接失败，稍后自动重试",
    "已达上限": "请检查费用或请求上限",
    "操作上限": "已达步数上限，可在设置调整",
    "钥匙串": "请解锁钥匙串或重新填写密钥",
    "待配置": "请点齿轮填写 API Key",
    "回复截断": "回复超限，稍后自动重试",
    "回复异常": "未收到有效选项，稍后自动重试",
    "接口 401": "鉴权未通过，请检查密钥",
    "接口 429": "智谱限流，稍后自动重试",
    "等待回执": "已提交选择，等待游戏确认",
    "待核对": "游戏状态已变化，放弃旧选择",
    "不可识别": "未能读取游戏状态，暂停操作",
    "等场景": "请先回到可自由行动的场景",
    "等新目标": "路线已查完，可手动换区",
    "等路线": "已走过附近路线，稍后重新检查",
}

TARGET_NAMES = {
    "Viscal (Broken Window)": "破窗",
    "Bathroom Mirror": "浴室镜子",
    "Ceiling Fan": "吊扇",
}


def target_name(label):
    return routes.NAMES.get(label, text(label, 36) if label else "房间物件")


def objective(driver):
    """Present the task being pursued, without asking a model to explain itself."""
    if getattr(driver, "task_committed", False) and driver.task_title:
        return "推进任务 · " + driver.task_title
    if getattr(driver, "travel_goal", ""):
        return driver.travel_goal
    if driver.activity.subject and driver.task_title:
        return "推进任务 · " + driver.task_title
    name = getattr(driver, "destination", "") or driver.activity.subject
    if name:
        return {
            "破窗": "调查破窗，查明碎裂原因",
            "浴室镜子": "检查镜子，了解自己的状况",
            "吊扇": "检查吊扇，寻找线索",
        }.get(name, "调查" + name + "，寻找线索")
    if getattr(driver, "opening", False):
        return "先清醒过来，弄清处境"
    mode = getattr(driver, "goal_key", "default")
    if mode != "default":
        return {
            "clues": "调查环境，收集破案线索",
            "safe": "稳妥推进，保护体力和士气",
            "talk": "和平交流，追问新线索",
        }[mode]
    if getattr(driver, "task_title", ""):
        return "推进任务 · " + driver.task_title
    if getattr(driver, "location_goal", False):
        return "调查周围，寻找案件线索"
    return "根据任务和已知线索推进案件"


def observe_task(driver, state):
    if state.get("active") and not state.get("loadingSave"):
        if state.get("advance") == "intro" or state.get("intro", {}).get("introClick"):
            driver.opening = True
        elif state.get("status") == "idle" and state.get("canInvestigate"):
            driver.opening = False
        if "tasks" in state:
            titles = [v for v in state["tasks"] if isinstance(v, str) and v.strip()]
            if getattr(driver, "task_committed", False) and driver.task_title not in titles:
                driver.task_committed = False
                driver.task_title = ""
                driver.proposed_task = None
            if driver.task_title not in titles and not driver.activity.subject:
                driver.task_title = titles[0] if titles else ""
        driver.location_goal = bool(
            driver.args.explore > len(driver.explored) and state.get("nearby")
        )


def update(driver, phase, lock=None, *, action=None, timer=False):

    if not getattr(driver.args, "panel", False):
        return
    driver.activity.poll()
    if lock is None:
        lock = phase == driver.phase and getattr(driver, "locked", False)
    driver.locked = lock
    if action is None and phase == driver.phase and hasattr(driver, "action_line"):
        action = driver.action_line
        timer = bool(driver.phase_since)
    action = action or MESSAGES.get(phase, "接口异常，请检查设置")
    if not timer:
        driver.phase_since = 0
    elif (
        phase != driver.phase
        or (phase != "移动中" and action != getattr(driver, "action_line", ""))
        or not getattr(driver, "phase_since", 0)
    ):
        driver.phase_since = time.time()
    driver.action_line = action
    driver.phase = phase
    info = driver.meter.summary()
    write(
        driver.folder,
        "hud",
        dict(
            phase=phase,
            objective=objective(driver),
            current=action,
            since=driver.phase_since,
            lock=lock,
            memories=len(getattr(driver.book, "cards", [])),
            lastUSD=driver.meter.rows[-1].get("usd") if driver.meter.rows else None,
            calls=info["calls"],
            usd=info.get("usd"),
            unknown=info["unknown_usage"],
            partial=len(driver.meter.rows) != info["cache_covered_calls"],
            steps=driver.stats["confirmed"],
            lastActions=driver.activity.last_actions,
            recentCache=recent(driver.meter.rows),
            summary=driver.activity.shown,
            detail=getattr(driver.activity, "detail", driver.activity.shown),
            wikiPlan=getattr(driver, "wiki_plan_text", ""),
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
        if data == {"command": "wiki_plan"}:
            driver.wiki_plan_requested = True
            sock.send(b"plan")
            return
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
        remember = data.get("remember", False)
        if type(remember) is not bool:
            raise ValueError
        supplied = bool(key)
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
        if data.get("clear"):
            if driver.key is disco_vault.SAVED:
                disco_vault.forget()
        elif remember and supplied:
            if target != ZHIPU_URL or driver.args.model != ZHIPU_MODEL:
                raise ValueError
            disco_vault.save(key, replace=True)
            key = disco_vault.SAVED
            driver.cache.items.clear()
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
        write(
            driver.folder,
            "config",
            dict(
                settings=config,
                url=target,
                hasKey=bool(key),
                stored=key is disco_vault.SAVED,
            ),
        )
        if hasattr(driver, "preferences") and target == ZHIPU_URL:
            try:
                write(driver.preferences.parent, driver.preferences.name, config)
            except OSError:
                driver.log("preferences_unavailable")
        sock.send(b"ok" if key else b"empty")
        update(driver, "待命")
    except (disco_vault.KeychainError, subprocess.SubprocessError, OSError):
        sock.send(b"keychain")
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
        self.last_actions = []
        self.subject = ""
        self.lines = 0
        self.answers = 0

    def queue(self, short, detail=None):
        self.pending = (short, detail or short)

    def event(self, kind, state=None, label="", finished=False):
        item = None
        if kind == "travel":
            item = label
            self.queue(label + "。")
        elif kind == "explore":
            item = "走近并调查" + target_name(label)
        elif kind in ("model", "single"):
            item = "选择「" + text(label, 32) + "」"
        elif kind == "continue":
            item = "推进对白"
        elif kind == "advance":
            item = "点击开场继续" if label == "intro" else "继续等待中的对白"
        elif kind == "reset":
            self.last_actions.clear()
            self.pending = None
            self.last = None
            self.shown = self.detail = "已切换进度，重新观察。"
        if item:
            self.last_actions = (self.last_actions + [item])[-5:]
        if kind == "explore":
            self.subject = target_name(label)
            self.lines = self.answers = 0
            self.queue(
                "已开始调查" + self.subject + "。",
                "已走近" + self.subject + "。正在调查。",
            )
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
                self.queue(f"已开始与{who}交谈。")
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


def can_investigate(state):
    if (
        state.get("loadingSave")
        or state.get("loadUnknown")
        or state.get("loading")
        or state.get("worldLocked")
        or state.get("blockedByOrb")
        or state.get("confirm")
        or state.get("moving")
        or state.get("inMenu")
        or state.get("inWorld") is False
        or state.get("status") != "idle"
        or not state.get("active", True)
        or state.get("enabled") is False
    ):
        return False
    return bool(state.get("canInvestigate", state.get("canMove", False)))


def phase_for(state, remaining_targets, *, explored=0, has_target=True, has_frontier=False):
    """Live availability is independent of the slower narrative summary."""
    if not state.get("enabled"):
        return "已暂停"
    if not state.get("active"):
        return "等切回"
    if state.get("loadUnknown"):
        return "不可识别"
    if state.get("status") == "initializing":
        return "初始化"
    if (
        state.get("loadingSave")
        or state.get("loading")
        or (
            not state.get("inWorld")
            and state.get("view") == "LobbyView"
            and (state.get("loadedData") or state.get("loadedName"))
        )
    ):
        return "读档中"
    if state.get("confirm"):
        return "等确认"
    if state.get("advance") and not state.get("options"):
        return "等点击"
    if state.get("inMenu") or state.get("inWorld") is False:
        return "等开局"
    if state["status"] == "waiting":
        return "等选项"
    if state["status"] == "loot":
        return "收集中"
    if state["status"] == "dialogue":
        return "选答中" if state.get("options") else "等选项"
    if state.get("moving"):
        return "移动中"
    if remaining_targets > 0:
        if state.get("blockedByOrb"):
            return "等提示"
        if state.get("worldLocked"):
            return "等操作"
        if state.get("view") and state["view"] != "ClearView":
            return "等场景"
        if not can_investigate(state):
            return "等移动"
        if state.get("nearby"):
            return (
                "调查中"
                if has_target
                else "探索中"
                if has_frontier
                else "等路线"
                if state.get("waypoints")
                else "等新目标"
            )
        if has_frontier:
            return "探索中"
        if state.get("waypoints"):
            return "等路线"
        return "等目标"
    if explored:
        return "调查完成"
    return "等对白"
