"""One decision per stable in-game state. Never replay a stale request."""

import json
import time
from collections import Counter
from pathlib import Path

import panel
import planner
import reference
import routes
import wikiplan
from context import DecisionCache, Notebook, check_context, fingerprint, text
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
        self.task_committed = False
        self.proposed_task = None
        if getattr(args, "panel", False):
            self.original = panel.initial(args)
        self.book = Notebook()
        self.cache = DecisionCache()
        self.meter = Meter(args, getattr(args, "report", None) or folder / "usage.json")
        self.stats = Counter()
        self.used = set()
        self.explored = set()
        self.visited_steps = set()
        self.failed_routes = set()
        self.traversed = set()
        self.travel_goal = ""
        self.visits = Counter()
        self.hold = None
        self.retry_counts = Counter()
        self.route_failures = {}
        self.route_visits = {}
        self.route_progress = None
        self.scouted = {}
        self.wiki_plan = None
        self.wiki_plan_epoch = None
        self.wiki_plan_requested = False
        self.wiki_plan_text = ""
        self.level_attempt = None

    def situation(self, state):
        # Do not spend more on the same handoff just because a path estimate fluctuated.
        return fingerprint(
            [
                state.get(k)
                for k in (
                    "epoch",
                    "loadEpoch",
                    "area",
                    "position",
                    "conversation",
                    "node",
                    "options",
                    "journal",
                    "paths",
                    "gainedItems",
                    "hour",
                    "minute",
                )
            ]
            + [
                [
                    (o["id"], o.get("goals"), o.get("requires"), o.get("prepares"))
                    for o in state.get("nearby", [])
                ]
            ]
        )

    def wait_for_change(self, state, reason, retry_after=30):
        self.destination = self.travel_goal = ""
        situation = self.situation(state)
        key = (situation, reason)
        if len(self.retry_counts) > 256:
            self.retry_counts.clear()
        self.retry_counts[key] += 1
        delay = min(120, retry_after * 2 ** min(self.retry_counts[key] - 1, 2))
        self.hold = (situation, reason, time.monotonic() + delay)
        self.log("waiting", reason=reason, retry_seconds=delay)
        panel.update(self, reason, False)
        return True

    def waiting_phase(self, state, phase):
        if self.hold and phase in ("调查中", "选答中", "等点击", "收集中", "探索中"):
            if self.hold[0] == self.situation(state) and time.monotonic() < self.hold[2]:
                return self.hold[1]
            if self.hold[0] == self.situation(state) and self.hold[1] == "等跳出":
                self.visits.clear()
            self.hold = None
        return phase

    def fail_route(self, area, target):
        key = (area, target)
        self.failed_routes.add(key)
        self.route_failures[key] = time.monotonic() + 45

    def scout_cell(self, area, position):
        return (area, round(position[0] / 80), round(position[2] / 80))

    def frontiers(self, state):
        area = state.get("area", "")
        now = time.monotonic()
        self.scouted = {key: until for key, until in self.scouted.items() if until > now}
        options = []
        for index, point in enumerate(state.get("waypoints", []), 1):
            pos = point.get("position", [])
            if len(pos) != 3 or self.scout_cell(area, pos) in self.scouted:
                continue
            options.append((index, point))
        return sorted(options, key=lambda item: item[1].get("distance", 0), reverse=True)

    def scout(self, state):
        if not panel.can_investigate(state):
            return False
        options = self.frontiers(state)
        if not options:
            return False
        index, point = options[0]
        area, start = state.get("area", ""), state.get("position")
        if state != self.read() or (self.folder / "action").exists():
            return True
        publish(self.folder, dict(token=state["token"], scout=index))
        cell = self.scout_cell(area, point["position"])
        self.scouted[cell] = time.monotonic() + 60
        self.stats["submitted"] += 1
        self.travel_goal = self.task_title or "探索附近区域，寻找任务线索"
        panel.update(self, "探索中", action="跑向未搜索的位置，重新扫描互动目标", timer=True)
        self.log("submitted", mode="scout", distance=point.get("distance"))
        deadline = time.monotonic() + 120
        moved = False
        while time.monotonic() < deadline:
            time.sleep(0.25)
            after = self.read()
            if (
                after.get("epoch") != state.get("epoch")
                or not after.get("enabled")
                or not after.get("active")
                or after.get("loadingSave")
            ):
                self.log("interrupted", mode="scout")
                return False
            ack = self.folder / "scout-ack"
            accepted = ack.is_file() and json.loads(ack.read_text()) == dict(
                token=state["token"], scout=index
            )
            if not accepted:
                if (
                    after.get("token") != state.get("token")
                    and not (self.folder / "action").exists()
                ):
                    self.log("rejected", mode="scout")
                    return True
                continue
            pos = after.get("position")
            if pos and pos != start:
                moved = True
            if (
                after.get("area") != area
                and after.get("area")
                or (moved and pos and not after.get("moving") and after.get("canInvestigate"))
            ):
                if start:
                    self.scouted[self.scout_cell(area, start)] = time.monotonic() + 90
                self.scouted[cell] = time.monotonic() + 90
                self.stats["confirmed"] += 1
                self.travel_goal = ""
                self.log(
                    "observed", mode="scout", moved=moved, area_changed=after.get("area") != area
                )
                panel.update(self, "运行中", action="已探索新位置，重新检查任务")
                return True
        self.travel_goal = ""
        self.log("unconfirmed", mode="scout", moved=moved)
        return False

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
        if self.wiki_plan and self.wiki_plan_epoch == state.get("loadEpoch"):
            data["wikiPlan"] = self.wiki_plan
            from context import MAX_DATA, compact

            for field in ("earlier", "history", "investigated", "related"):
                while data.get(field) and len(compact(data).encode()) > MAX_DATA:
                    data[field].pop(0)
            if len(compact(data).encode()) > MAX_DATA:
                data.pop("wikiPlan")
        plans = (
            routes.ranked(
                state, self.targets(state), self.task_title if self.task_committed else ""
            )[0]
            if menu.get("speaker") == "任务规划"
            else None
        )
        if plans is not None:
            plans = routes.focused_plans(
                state, plans, self.task_title if self.task_committed else ""
            )

        articles = reference.available(plans) if plans else {}
        if articles:
            data["wikiAvailable"] = list(articles)

        def validate(raw):
            if plans is None:
                return raw
            choice, task = routes.unpack(raw, len(data["choices"]), plans)
            self.proposed_task = task or None
            return choice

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
            return validate(hit)

        def query():
            self.meter.begin()
            kind = "调查目标" if state.get("status") == "idle" else "回答"
            panel.update(
                self,
                "思考中",
                action=f"智谱正在比较 {len(data['choices'])} 个{kind}",
                timer=True,
            )
            self.stats["requests"] += 1

            def usage(tokens):
                row = self.meter.record(tokens)
                self.log("usage", **row)
                panel.update(self, "核对中", action="正在校验智谱的选择")
                self.meter.write(self.stats)

            try:
                return request(self.args, self.key, data, usage)
            finally:
                if len(self.meter.rows) < self.meter.calls:
                    usage({})

        result = query()
        if articles:
            reply = json.loads(result)
            if isinstance(reply, dict) and set(reply) == {"wiki"}:
                if state != self.read():
                    return '{"choice":0}'
                panel.update(self, "查资料", action="核对离线攻略与当前任务")
                lookup = reference.lookup(reply["wiki"], articles)
                self.log("wiki", page=articles[reply["wiki"]][0])
                data.pop("wikiAvailable")
                data["wiki"] = lookup
                from context import MAX_DATA, compact

                if len(compact(data).encode()) > MAX_DATA:
                    data.pop("wiki")
                result = query()
        checked = validate(result)
        if parse_choice(checked, len(data["choices"])):
            self.cache.put(cache_key, result)
        return checked

    def make_wiki_plan(self, state):
        if not state.get("active") or not state.get("inWorld") or state.get("loadingSave"):
            raise ValueError("请先切回游戏并读档")
        if not self.key:
            raise ValueError("请先配置 API 密钥")
        data = wikiplan.prepare(state, self.targets(state), self.task_title)
        self.meter.begin()
        self.stats["requests"] += 1
        panel.update(self, "规划中", action="结合任务进度和离线 Wiki 推理", timer=True)

        def usage(tokens):
            row = self.meter.record(tokens)
            self.log("usage", **row)
            self.meter.write(self.stats)

        try:
            reply = request(self.args, self.key, data, usage)
        finally:
            if len(self.meter.rows) < self.meter.calls:
                usage({})
        plan = wikiplan.parse(reply, data)
        after = self.read()
        if self.situation(state) != self.situation(after) or not after.get("active"):
            raise ValueError("游戏状态已变化，请重新规划")
        self.wiki_plan = plan
        self.wiki_plan_epoch = state.get("loadEpoch")
        self.task_title = plan["task"]
        self.task_committed = True
        self.wiki_plan_text = (
            plan["step"] + "\n任务：" + plan["task"] + "\n依据：" + plan["reason"]
        )
        self.log("wiki_plan", result="ready")
        return plan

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
        rolls, preferred = check_context(state["options"])
        if preferred:
            first = rolls[str(preferred[0])]
            kind = "红" if first["type"] == "red" else "白"
            hint = f"优先评估{kind}检定 · 成功率 {first['pct']}%"
        panel.update(self, "选答中", action=hint)
        time.sleep(1.25)
        if state != self.read():
            return True
        options = state["options"]
        origin = node(state)
        key = (
            origin,
            tuple((o["text"], (o.get("roll") or {}).get("pct")) for o in options),
        )
        if self.visits[key] >= 2:
            self.log("loop", node=origin)
            return self.wait_for_change(state, "等跳出")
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
            return self.wait_for_change(state, "等选择")
        index = next(i for i, o in enumerate(options) if o["id"] == button)
        selected = options[index]
        mode = "continue" if selected["continue"] else "single" if single else "model"
        if not submit(self.folder, state, button):
            self.log("discarded", node=origin)
            return True
        self.used.add(state["token"])
        self.visits[key] += 1
        self.stats["submitted"] += 1
        self.log("submitted", node=origin, mode=mode, choice=index + 1, options=len(options))
        # The engine's candidate order may differ from visual numbering.
        detail = (
            "推进对白，等游戏确认"
            if selected["continue"]
            else f"选择「{text(selected['text'], 48)}」"
        )
        if str(index + 1) in rolls:
            roll = rolls[str(index + 1)]
            kind = {"red": "红检定", "white": "白检定"}.get(roll["type"], "检定")
            chance = f" {roll['pct']}%" if "pct" in roll else ""
            detail = f"{kind}{chance} · {text(selected['text'], 32)}"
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
                    return True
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

    def collect(self, state):
        if state.get("status") != "loot" or state.get("token") in self.used:
            return True
        button = state.get("loot")
        if type(button) is not int or not submit(self.folder, state, button):
            return True
        self.used.add(state["token"])
        self.stats["submitted"] += 1
        self.log("submitted", mode="loot")
        panel.update(self, "收集中", action="收取容器里的物品", timer=True)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            time.sleep(0.25)
            after = self.read()
            if (
                after.get("epoch") != state.get("epoch")
                or not after.get("enabled")
                or not after.get("active")
                or after.get("loadingSave")
            ):
                return False
            if matches_ack(self.folder, state, button) and after.get("status") != "loot":
                self.stats["confirmed"] += 1
                self.log("observed", mode="loot")
                panel.update(self, "运行中", action="物品已收取，继续检查任务")
                return True
        self.log("unconfirmed", mode="loot")
        return False

    def step_identity(self, state, o):
        return (
            state.get("area"),
            o["text"],
            fingerprint([o.get("guide"), state.get("tasks"), state.get("gainedItems")]),
        )

    def targets(self, state):
        area = state.get("area", "")
        if "tasks" in state:
            progress = fingerprint(
                [state.get("tasks"), state.get("journal"), state.get("gainedItems")]
            )
            if self.route_progress is not None and progress != self.route_progress:
                self.traversed.clear()
                self.route_visits.clear()
                self.failed_routes.clear()
                self.route_failures.clear()
            self.route_progress = progress
        now = time.monotonic()
        for key, until in list(self.route_failures.items()):
            if now >= until:
                self.failed_routes.discard(key)
                del self.route_failures[key]
        for key, until in list(self.route_visits.items()):
            if now >= until:
                self.traversed.discard(key)
                del self.route_visits[key]
        available = []
        back = []
        for o in planner.annotate(state, state.get("nearby", [])):
            revisit = self.step_identity(state, o) not in self.visited_steps
            if (area, o["id"]) in self.failed_routes or (
                o.get("kind") != "exit" and o["id"] in self.explored and not revisit
            ):
                continue
            if o.get("kind") == "exit":
                dest = o.get("to", "")
                if not dest or dest == area or (area, dest) in self.traversed:
                    continue
                if (dest, area) in self.traversed:
                    back.append(o)
                    continue
            elif (area, o["text"]) in self.book.targets and not revisit:
                continue
            available.append(o)
        return available or back

    def explore(self, state):
        if not panel.can_investigate(state):
            return False
        candidates = self.targets(state)
        if not candidates:
            return False
        area = state.get("area", "")
        current = self.task_title if self.task_committed else ""
        plans, _ = routes.ranked(state, candidates, current)
        self.travel_goal = "核对当前任务的下一步" if current else "倒推任务，核对前置条件"
        menu = routes.menu(state, candidates, current)
        panel.update(self, "规划中", action=f"{len(plans)} 个任务 · {len(candidates)} 条可达路线")
        time.sleep(1.25)
        if state != self.read():
            self.travel_goal = ""
            return True
        self.proposed_task = None
        # The dream's lone figure is the scene's immediate interaction. Real-world
        # journal tasks do not describe how to leave this self-contained sequence.
        if (
            area.startswith("Dream-")
            and len(candidates) == 1
            and candidates[0].get("kind") == "person"
            and candidates[0].get("text") == "Hanged Tequila"
        ):
            target = candidates[0]["id"]
            self.log("dream_target", mode="explore")
        else:
            target = choose(menu, lambda data: self.ask(state, data))
        if target is None:
            if state != self.read():
                self.travel_goal = ""
                return True
            self.log("replan", mode="explore")
            self.travel_goal = "寻找可行的前置步骤"
            panel.update(
                self,
                "改道中",
                action="检查当前任务的其他线索" if current else "原计划不通，检查其他任务",
            )
            alternative = dict(
                menu,
                line=(
                    "上次没有合适目标。继续寻找长期任务的前置条件、未调查的人物或可达出口。无安全路线仍选0。"
                    if current
                    else "上次没有合适目标。先补能确认的前置条件，再考虑其他任务、未调查的人物或可达出口。无安全路线仍选0。"
                )
                + menu["line"],
            )
            target = choose(alternative, lambda data: self.ask(state, data))
            if target is None:
                if self.frontiers(state):
                    return self.scout(state)
                return self.wait_for_change(state, "等线索")
        item = next(o for o in candidates if o["id"] == target)
        if not submit(self.folder, state, target):
            self.travel_goal = ""
            self.log("discarded", mode="explore")
            return True
        kind = item.get("kind", "object")
        label = routes.label(item)
        self.stats["submitted"] += 1
        self.destination = label
        self.travel_goal = self.task_title or routes.KINDS[kind] + label
        guide = item.get("guide", {}).get(self.task_title)
        if guide and guide[2].startswith("先补"):
            self.travel_goal = "先补前置 · " + self.task_title
        panel.update(
            self,
            "寻路中",
            action=f"前往{label} · 约{item['distance'] / 10:.0f}米",
            timer=True,
        )
        self.log(
            "submitted",
            mode="explore",
            kind=kind,
            distance=item["distance"],
            options=len(menu["options"]),
        )
        started = last_move = time.monotonic()
        deadline = started + max(60, min(900, 45 + item["distance"] / 4))
        last_pos = state.get("position")
        last_distance = None
        running = False
        moved = False
        task_applied = False
        while time.monotonic() < deadline:
            time.sleep(0.25)
            after = self.read()
            if (
                after.get("loadEpoch") != state.get("loadEpoch")
                or after.get("loadingSave")
                or after.get("epoch") != state.get("epoch")
                or not after.get("active")
                or not after.get("enabled")
                or after.get("confirm")
            ):
                self.log("interrupted")
                return False
            now = time.monotonic()
            if not matches_ack(self.folder, state, target):
                if after["token"] != state["token"] and not (self.folder / "action").is_file():
                    self.destination = self.travel_goal = ""
                    self.fail_route(area, target)
                    self.log("rejected", mode="explore")
                    return True
                if now - started > 6:
                    return False
                continue
            if not task_applied:
                task_applied = True
                if not self.task_committed and self.proposed_task in state.get("tasks", []):
                    self.task_title = self.proposed_task
                    self.task_committed = True
            if after.get("position") and after["position"] != last_pos:
                last_pos = after["position"]
                deadline = max(deadline, now + 45)
                last_move = now
                remaining = after.get("remaining")
                if (
                    not moved
                    or running != bool(after.get("sprinting"))
                    or (remaining is not None and remaining != last_distance)
                ):
                    running = bool(after.get("sprinting"))
                    verb = "跑向" if running else "走向"
                    hint = verb + label + (f" · 余约{remaining}米" if remaining else "")
                    panel.update(self, "移动中", action=hint, timer=True)
                    last_distance = remaining
                moved = True
            arrived = (
                kind == "exit"
                and after.get("area") == item.get("to")
                and after.get("area") != area
                and after.get("inWorld")
                and after.get("position")
                and not after.get("loading")
            )
            opened = kind == "door" and target in after.get("openDoors", [])
            loot = kind == "container" and after.get("status") == "loot"
            if node(after) or arrived or opened or loot:
                self.explored.add(target)
                self.visited_steps.add(self.step_identity(state, item))
                self.stats["explore"] += 1
                if arrived:
                    self.traversed.add((area, after["area"]))
                    self.route_visits[(area, after["area"])] = time.monotonic() + 180
                if node(after):
                    self.activity.event("explore", state, item["text"])
                    self.activity.subject = label
                else:
                    self.activity.event(
                        "travel", state, ("到达" if arrived else "已打开") + label
                    )
                self.destination = self.travel_goal = ""
                self.stats["confirmed"] += 1
                self.log(
                    "observed",
                    mode="explore",
                    kind=kind,
                    to=node(after),
                    moved=moved,
                    area_changed=arrived,
                )
                if node(after):
                    self.book.confirm(state, "explore", item["text"], after)
                panel.update(self, "运行中", action="已到达，重新检查任务")
                self.meter.write(self.stats)
                return True
            if now - last_move > 24 and after.get("moving"):
                self.log("route_stalled", kind=kind)
                return False
            if after.get("loading") or (kind == "exit" and after.get("area") != area):
                if self.phase != "换区中":
                    panel.update(self, "换区中", action=f"等待进入{label}", timer=True)
                continue
            if after.get("canInvestigate") is False and not after.get("moving"):
                continue
            if now - last_move > 12 and after.get("canInvestigate") and not after.get("moving"):
                self.fail_route(area, target)
                self.destination = self.travel_goal = ""
                self.log("route_stalled", kind=kind)
                panel.update(self, "改道中", action="原路未能推进，换个目标")
                return True
        self.stats["unconfirmed"] += 1
        self.log("unconfirmed", mode="explore", moved=moved)
        return False

    def train(self, state):
        if not getattr(self.args, "leveling", False) or not panel.can_investigate(state):
            return False
        if not state.get("skillPoints") or state.get("autoSheet"):
            return False
        marker = (state.get("loadEpoch"), state.get("skillPoints"), state.get("epoch"))
        if self.level_attempt == marker:
            return False
        if state != self.read() or (self.folder / "action").exists():
            return True
        self.level_attempt = marker
        panel.update(self, "查技能", action="核对技能上限与白检定", timer=True)
        publish(self.folder, dict(token=state["token"], sheet="open"))
        until = time.monotonic() + 8
        while time.monotonic() < until:
            time.sleep(0.2)
            sheet = self.read()
            if (
                not sheet.get("enabled")
                or not sheet.get("active")
                or sheet.get("epoch") != state.get("epoch")
            ):
                return True
            if sheet.get("autoSheet"):
                time.sleep(1)
                state = self.read()
                if not state.get("autoSheet"):
                    return True
                break
        if not state.get("autoSheet"):
            return True
        skill = planner.upgrade(state)
        if not skill:
            publish(self.folder, dict(token=state["token"], sheet="close"))
            return True
        name = state.get("skillNames", {}).get(skill, planner.SKILLS.get(skill, skill))
        panel.update(self, "加点中", action="提升" + name, timer=True)
        time.sleep(1)
        if state != self.read() or (self.folder / "action").exists():
            return True
        self.level_attempt = marker
        self.stats["submitted"] += 1
        publish(self.folder, dict(token=state["token"], skill=skill))
        ack = self.folder / "level-ack"
        until = time.monotonic() + 6
        while time.monotonic() < until:
            time.sleep(0.2)
            if ack.exists():
                receipt = json.loads(ack.read_bytes())
                if receipt.get("token") == state["token"] and receipt.get("skill") == skill:
                    if not receipt.get("ok"):
                        break
                    self.stats["confirmed"] += 1
                    self.stats["upgrades"] += 1
                    self.log("skill_upgraded", skill=skill)
                    self.activity.event("travel", state, "已提升" + name + " 1 级")
                    panel.update(self, "已加点", action=name + " +1")
                    self.meter.write(self.stats)
                    return True
        self.log("upgrade_unconfirmed", skill=skill)
        return True

    def reset_memory(self):
        self.level_attempt = None
        self.wiki_plan = None
        self.wiki_plan_epoch = None
        self.wiki_plan_text = ""
        self.book = Notebook()
        self.cache = DecisionCache()
        self.used.clear()
        self.advanced.clear()
        self.destination = ""
        self.opening = False
        self.location_goal = False
        self.task_title = ""
        self.task_committed = False
        self.proposed_task = None
        self.visits.clear()
        self.hold = None
        self.retry_counts.clear()
        self.explored.clear()
        self.visited_steps.clear()
        self.traversed.clear()
        self.failed_routes.clear()
        self.route_failures.clear()
        self.route_visits.clear()
        self.route_progress = None
        self.scouted.clear()
        self.travel_goal = ""
        self.activity.event("reset")
