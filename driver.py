"""One decision per stable in-game state. Never replay a stale request."""

import json
import time
from collections import Counter
from pathlib import Path

import panel
from context import DecisionCache, Notebook, fingerprint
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
        data = self.book.data(state, menu, self.args.goal)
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
        panel.update(self, "思考中")
        self.stats["requests"] += 1

        def usage(tokens):
            row = self.meter.record(tokens)
            self.log("usage", **row)
            panel.update(self, "运行中")
            self.meter.write(self.stats)

        try:
            result = request(self.args, self.key, data, usage)
        finally:
            if len(self.meter.rows) < self.meter.calls:
                usage({})
        if parse_choice(result, len(data["choices"])):
            self.cache.put(cache_key, result)
        return result

    def step(self, state):
        """Return False to hand over to the player. A stale state is safely discarded."""
        if state["token"] in self.used or not playable(state):
            return True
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
        deadline = time.monotonic() + 16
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
                panel.update(self, "运行中")
                self.meter.write(self.stats)
                return True
        self.stats["unconfirmed"] += 1
        self.log("unconfirmed", node=origin, acknowledged=ack)
        return False

    def explore(self, state):
        if (
            state["status"] != "idle"
            or not state.get("canMove")
            or state.get("moving")
            or not state.get("nearby")
            or state.get("confirm")
        ):
            return False
        time.sleep(1.25)
        if state != self.read():
            return True
        # The model sees descriptions, never the native instance IDs or coordinates.
        menu = dict(
            speaker="调查目标", line="选择一个值得调查的近处物件，走近并检查。", options=[]
        )
        for o in state["nearby"]:
            if (
                o["id"] not in self.explored
                and (state.get("area", ""), o["text"]) not in self.book.targets
            ):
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
        panel.update(self, "调查中")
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
                moved = True
            if node(after):
                self.explored.add(target)
                self.stats["explore"] += 1
                label = next(o["text"] for o in state["nearby"] if o["id"] == target)
                self.activity.event("explore", state, label)
                self.stats["confirmed"] += 1
                self.log("observed", mode="explore", to=node(after), moved=moved)
                self.book.confirm(state, "explore", label, after)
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
        self.visits.clear()
        self.explored.clear()
        self.activity.event("reset")
