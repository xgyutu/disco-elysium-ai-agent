"""One decision per stable in-game state. Never replay a stale request."""

import json
import time
from collections import Counter
from pathlib import Path

import panel
from context import DecisionCache, Notebook, fingerprint, text
from decisions import choose, parse_choice, request
from usage import Meter


def publish(folder, payload):
    pending = folder / "pending"
    pending.write_text(json.dumps(payload))
    pending.replace(folder / "action")


def submit(folder, state, button):
    if json.loads((folder / "state").read_text()) != state:
        return False
    if (folder / "action").exists():
        return False
    publish(folder, dict(token=state["token"], id=button))
    return True


def matches_ack(folder, state, button):
    ack = folder / "ack"
    return ack.is_file() and json.loads(ack.read_text()) == dict(token=state["token"], id=button)


def node(state):
    if state["status"] == "dialogue":
        return (state["conversation"], state["node"])
    return None


def playable(state):
    return (
        node(state)
        and not state.get("loadingSave")
        and state.get("options")
        and (state.get("active", True) or state.get("backgroundAllowed"))
    )


class Driver:
    def __init__(self, args, key, folder, pid, saves=None):
        self.args = args
        self.key = key
        self.folder = folder
        self.pid = pid
        self.saves = saves
        self.checkpoints = None
        self.activity = panel.Activity()
        self.default_goal = args.goal
        self.phase = "运行中"
        self.destination = ""
        self.advanced = set()
        self.opening = False
        self.location_goal = False
        self.goal_key = "default"
        self.task_title = ""
        if getattr(args, "panel", False):
            self.original = panel.initial(args)
        self.book = Notebook()
        self.cache = DecisionCache()
        self.meter = Meter(args, getattr(args, "report", None) or folder / "usage.json")
        self.stats = Counter()
        self.used = set()
        self.explored = set()
        self.visits = Counter()

    def read(self):
        s = json.loads((self.folder / "state").read_text())
        if s["status"] == "error":
            raise RuntimeError("游戏接口错误 " + s.get("detail", ""))
        if self.saves and s["status"] != "submitted":
            if s.get("pid") != self.pid or Path(s.get("verifiedDirectory", "")) != self.saves:
                raise RuntimeError("测试路径或进程不符")
        return s

    def log(self, event, **fields):
        data = dict(event=event, **fields)
        print(json.dumps(data, ensure_ascii=False), flush=True)
        with (self.folder / "trace.jsonl").open("a") as f:
            f.write(json.dumps(data, ensure_ascii=False) + "\n")

    def ask(self, state, menu):
        data = self.book.data(state, menu, self.args.goal, panel.objective(self))
        cache_key = fingerprint(
            [
                self.args.url,
                self.args.model,
                self.args.goal,
                getattr(self.args, "effort", "high"),
                data,
            ]
        )
        hit = self.cache.get(cache_key)
        if hit is not None:
            self.stats["local_hits"] += 1
            self.log("local_hit")
            return hit
        self.meter.begin()
        kind = "调查目标" if state.get("status") == "idle" else "回答"
        panel.update(
            self, "思考中", action=f"智谱正在比较 {len(data['choices'])} 个{kind}", timer=True
        )
        self.stats["requests"] += 1

        def usage(tokens):
            row = self.meter.record(tokens)
            self.log("usage", **row)
            panel.update(self, "核对中", action="正在校验智谱的选择")
            self.meter.write(self.stats)

        try:
            result = request(self.args, self.key, data, usage)
        finally:
            if len(self.meter.rows) < self.meter.calls:
                usage({})
        if parse_choice(result, len(data["choices"])):
            self.cache.put(cache_key, result)
        return result

    def advance_key(self, state):
        kind = state.get("advance")
        if (
            not getattr(self.args, "advance", True)
            or kind not in ("intro", "subtitle")
            or not state.get("active")
            or not state.get("enabled")
            or any(
                state.get(k)
                for k in ("loading", "loadUnknown", "loadingSave", "confirm", "inMenu")
            )
            or self.stats["submitted"] >= self.args.limit
        ):
            return None
        options = state.get("options", [])
        if kind == "intro":
            if state["status"] != "idle" or options or state.get("nearby"):
                return None
        elif (
            state["status"] != "dialogue"
            or not state.get("conversation")
            or "node" not in state
            or (
                options
                and (
                    len(options) != 1 or not options[0].get("continue") or options[0].get("check")
                )
            )
        ):
            return None
        return (state.get("loadEpoch"), kind, node(state))

    def submit_advance(self, state):
        key = self.advance_key(state)
        if (
            not key
            or key in self.advanced
            or (self.folder / "action").exists()
            or state != self.read()
        ):
            return False
        self.advanced.add(key)
        publish(self.folder, dict(token=state["token"], advance=state["advance"]))
        self.stats["submitted"] += 1
        self.stats["advance_attempts"] += 1
        self.log("advance", kind=state["advance"], node=node(state))
        panel.update(self, "继续中", timer=True)
        return True

    def advance(self, state):
        """Respond once to an explicit wait-for-input signal with no response menu."""
        key = self.advance_key(state)
        if not key or key in self.advanced or state.get("options"):
            return False
        panel.update(self, "等点击", timer=True)
        time.sleep(2.5 if state["advance"] == "intro" else 4)
        if state != self.read():
            return True
        if not self.submit_advance(state):
            return False
        end = time.monotonic() + 12
        expected = dict(token=state["token"], advance=state["advance"])
        receipt = self.folder / "advance-ack"
        while time.monotonic() < end:
            time.sleep(0.25)
            after = self.read()
            if (
                after.get("epoch") != state.get("epoch")
                or not after.get("active")
                or after.get("loadEpoch") != state.get("loadEpoch")
                or after.get("confirm")
                or after.get("loadingSave")
                or not after.get("enabled")
            ):
                return False
            if not receipt.is_file() or json.loads(receipt.read_text()) != expected:
                continue
            if (
                after.get("advance") != state["advance"]
                or node(after) != node(state)
                or after.get("options")
            ):
                self.stats["confirmed"] += 1
                self.stats["advance"] += 1
                self.log("observed", mode="advance", kind=state["advance"])
                self.activity.event("advance", state, state["advance"])
                panel.update(self, "运行中", action="已继续，检查下个动作")
                self.meter.write(self.stats)
                return True
        self.log("unconfirmed", mode="advance")
        self.stats["unconfirmed"] += 1
        return False

    def step(self, state):
        """Return False to hand over to the player. A stale state is safely discarded."""
        if state["token"] in self.used or not playable(state):
            return True
        count = len(state["options"])
        hint = (
            "准备推进下一句"
            if count == 1 and state["options"][0]["continue"]
            else f"正在核对 {count} 个回答"
        )
        panel.update(self, "选答中", action=hint)
        time.sleep(1.25)
        if state != self.read():
            return True
        self.used.add(state["token"])
        options = state["options"]
        origin = node(state)
        key = (origin, tuple(o["text"] for o in options))
        self.visits[key] += 1
        if self.visits[key] > 2:
            self.log("loop", node=origin)
            return False
        single = (
            len(options) == 1
            and not options[0]["continue"]
            and not options[0].get("check")
            and not getattr(self.args, "ask_single", False)
        )
        if single:
            button = options[0]["id"]
        else:
            button = choose(state, lambda menu: self.ask(state, menu))
        if button is None:
            self.log("manual", node=origin)
            return False
        index = next(i for i, o in enumerate(options) if o["id"] == button)
        selected = options[index]
        mode = "continue" if selected["continue"] else "single" if single else "model"
        if not submit(self.folder, state, button):
            self.log("discarded", node=origin)
            return True
        self.stats["submitted"] += 1
        self.log("submitted", node=origin, mode=mode, choice=index + 1, options=len(options))
        # The engine's candidate order may differ from visual numbering.
        detail = (
            "推进对白，等游戏确认"
            if selected["continue"]
            else f"选择「{text(selected['text'], 48)}」"
        )
        panel.update(self, "等待回执", action=detail, timer=True)
        deadline = time.monotonic() + 20
        fallback_at = time.monotonic() + 5
        ack = False
        while time.monotonic() < deadline:
            time.sleep(0.25)
            after = self.read()
            ack = ack or matches_ack(self.folder, state, button)
            if not ack and after["token"] != state["token"]:
                if not (self.folder / "action").exists() and not matches_ack(
                    self.folder, state, button
                ):
                    self.log("rejected", node=origin)
                    return False
            if not ack:
                continue
            if (
                after.get("loadEpoch") != state.get("loadEpoch")
                or after.get("loadingSave")
                or after.get("epoch") != state.get("epoch")
            ):
                self.log("interrupted")
                return False
            if after.get("active") is False and not after.get("backgroundAllowed"):
                self.log("paused", node=origin)
                return False
            if after["status"] not in ("dialogue", "idle"):
                continue
            changed = node(after) != origin
            if (
                not changed
                and mode == "continue"
                and after.get("advance") == "subtitle"
                and after.get("options", []) in (options, [])
                and time.monotonic() >= fallback_at
            ):
                if self.submit_advance(after):
                    fallback_at = float("inf")
            if changed or (playable(after) and after["options"] != options):
                self.stats["confirmed"] += 1
                self.stats[mode] += 1
                if changed:
                    self.stats["node_changes"] += 1
                self.log(
                    "observed",
                    node=origin,
                    to=node(after),
                    mode=mode,
                    changed=changed,
                    status=after["status"],
                )
                self.book.confirm(state, mode, selected["text"], after)
                self.activity.event(mode, state, selected["text"], after["status"] == "idle")
                panel.update(
                    self,
                    "运行中",
                    action="对白已推进"
                    if mode == "continue"
                    else f"已选「{text(selected['text'], 48)}」",
                )
                self.meter.write(self.stats)
                return True
        self.stats["unconfirmed"] += 1
        self.log("unconfirmed", node=origin, acknowledged=ack)
        return False

    def targets(self, state):
        return [
            o
            for o in state.get("nearby", [])
            if o["id"] not in self.explored
            and (state.get("area", ""), o["text"]) not in self.book.targets
        ]

    def explore(self, state):
        if (
            state["status"] != "idle"
            or not panel.can_investigate(state)
            or state.get("moving")
            or not state.get("nearby")
            or state.get("confirm")
        ):
            return False
        panel.update(self, "调查中", action=f"检查 {len(self.targets(state))} 个附近物件")
        time.sleep(1.25)
        if state != self.read():
            return True
        # The model sees descriptions, never the native instance IDs or coordinates.
        menu = dict(
            speaker="调查目标", line="选择一个值得调查的近处物件，走近并检查。", options=[]
        )
        for o in self.targets(state):
            menu["options"].append(
                dict(o, text=f"{o['text']}（距离约 {o['distance'] / 10:.1f}）")
            )
        if not menu["options"]:
            return False
        target = choose(menu, lambda data: self.ask(state, data))
        if target is None:
            self.log("manual", mode="explore")
            return False
        index = next(i for i, o in enumerate(menu["options"]) if o["id"] == target)
        if not submit(self.folder, state, target):
            self.log("discarded", mode="explore")
            return True
        self.stats["submitted"] += 1
        name = next(o["text"] for o in state["nearby"] if o["id"] == target)
        target_name = panel.target_name(name)
        self.destination = target_name
        panel.update(self, "调查中", action=f"检查{target_name}，等游戏确认", timer=True)
        self.log("submitted", mode="explore", choice=index + 1, options=len(menu["options"]))
        deadline = time.monotonic() + 40
        moved = False
        while time.monotonic() < deadline:
            time.sleep(0.25)
            after = self.read()
            if (
                after.get("loadEpoch") != state.get("loadEpoch")
                or after.get("loadingSave")
                or after.get("epoch") != state.get("epoch")
            ):
                self.log("interrupted")
                return False
            if not matches_ack(self.folder, state, target):
                if after["token"] != state["token"] and not (self.folder / "action").is_file():
                    self.log("rejected", mode="explore")
                    return False
                continue
            if after.get("position") and state.get("position") != after["position"]:
                if not moved:
                    panel.update(self, "移动中", action=f"正在走向{target_name}", timer=True)
                moved = True
            if node(after):
                self.explored.add(target)
                self.stats["explore"] += 1
                self.activity.event("explore", state, name)
                self.destination = ""
                self.stats["confirmed"] += 1
                self.log("observed", mode="explore", to=node(after), moved=moved)
                self.book.confirm(state, "explore", name, after)
                panel.update(self, "运行中")
                self.meter.write(self.stats)
                return True
        self.stats["unconfirmed"] += 1
        self.log("unconfirmed", mode="explore", moved=moved)
        return False

    def reset_memory(self):
        self.book = Notebook()
        self.cache = DecisionCache()
        self.used.clear()
        self.advanced.clear()
        self.destination = ""
        self.opening = False
        self.location_goal = False
        self.task_title = ""
        self.visits.clear()
        self.explored.clear()
        self.activity.event("reset")
