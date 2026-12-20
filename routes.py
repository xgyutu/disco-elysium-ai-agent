"""Rank visible journal steps against reachable game objects. No model inference here."""

import json
import re

from context import text
from memory import terms

NAMES = {
    "Viscal (Broken Window)": "破窗",
    "Bathroom Mirror": "浴室镜子",
    "Ceiling Fan": "吊扇",
    "Klaasje": "卡拉洁",
    "Kim Kitsuragi": "金·曷城",
    "measurehead": "量颅先生",
    "manana": "马尼亚纳",
    "Kineema": "金的锐影警车",
    "Tommy Lhomme": "司机汤米",
    "Monument": "纪念碑",
    "Electronic Doorbell": "电子门铃",
    "Plaza Tiretracks": "广场轮胎印",
    "gardener": "园丁",
    "Mailbox Prefab": "邮箱",
    "Capeside-apartments-int": "海角公寓楼",
    "Cunos-shack-int": "坤诺的小屋",
    "Pawnshop-int": "当铺",
    "Gaston": "加斯顿",
    "Garte": "加尔特",
    "Whirling-int-f1": "褴褛飞旋一楼",
    "Whirling-int-f2": "褴褛飞旋二楼",
    "Martinaise-ext": "马丁内斯街区",
}
KINDS = {"person": "交谈", "exit": "前往", "object": "调查", "door": "开门", "container": "搜查"}


def label(o):
    room = re.fullmatch(r"courtyard-door-apartments-(\d+)", o["text"])
    if room:
        return room[1] + "号公寓"
    value = o.get("to") or o["text"]
    return NAMES.get(value, text(value, 48))


def journal(state):
    tasks = state.get("tasks", [])
    details = {t["title"]: t for t in state.get("journal", []) if t.get("title") in tasks}
    return [details.get(name, {"title": name}) for name in tasks]


def too_early(state, task):
    start = re.search(r"(\d{1,2}):([0-5]\d)点?(?:以后|之后)", " ".join(task.get("steps", [])))
    return bool(
        start
        and "hour" in state
        and (state["hour"], state.get("minute", 0)) < (int(start[1]), int(start[2]))
    )


def focused_plans(state, plans, current):
    selected = next((task for task in plans if task["title"] == current), None)
    if selected and not too_early(state, selected):
        return [selected]
    return plans[:6]


def ranked(state, targets, current=""):
    # A reachable match outweighs urgency alone. Deadlines break ties between actionable tasks.
    evidence = [terms(" ".join((o["text"], o.get("to", ""), label(o)))) for o in targets]
    plans = []
    for task in journal(state):
        title = task["title"]
        steps = task.get("steps", [])
        step_text = " ".join(steps)
        focus = terms(title + " " + step_text)
        blocked = too_early(state, task)
        hints = terms(task.get("description", ""))
        scores = [min(6, len(focus & keys) * 3 + len(hints & keys)) for keys in evidence]
        for index, target in enumerate(targets):
            if title in target.get("guide", {}):
                scores[index] = target["guide"][title][0]
            elif title in target.get("goals", ()):
                scores[index] = 16
            elif target.get("kind") == "exit":
                # A place named after a person is only an indirect lead.
                scores[index] = min(2, scores[index])
                if re.fullmatch(r"\d+号公寓", label(target)) and re.search(
                    r"(?<!\d)" + label(target), step_text
                ):
                    scores[index] = 19
            if blocked:
                scores[index] = 0
        match = max(scores, default=0)
        priority = (
            bool(current) and title == current,
            match >= 16,
            bool(match),
            bool(task.get("timed")),
            match,
            bool(steps),
        )
        plans.append((priority, task, scores))
    plans.sort(key=lambda row: row[0], reverse=True)
    best = plans[0][2] if plans else [0] * len(targets)

    def order(i):
        o = targets[i]
        kind = o.get("kind", "object")
        distance = o.get("distance", 0)
        return (
            -best[i],
            kind in ("exit", "door"),
            distance > 120,
            kind != "person",
            distance,
            o["id"],
        )

    ordered = [targets[i] for i in sorted(range(len(targets)), key=order)]
    return [p[1] for p in plans], ordered


def menu(state, targets, current):
    plans, ordered = ranked(state, targets, current)
    plans = focused_plans(state, plans, current)
    # Keep room for people and exits when a map has many props.
    picks = ordered[:8]
    for plan in plans[:6]:
        linked = next((o for o in ordered if plan["title"] in o.get("goals", ())), None)
        if linked and linked not in picks and len(picks) < 12:
            picks.append(linked)
    for kind in ("person", "exit", "door", "object", "container"):
        for item in [o for o in ordered if o.get("kind") == kind and o not in picks][:2]:
            if len(picks) < 16:
                picks.append(item)
    lines = [
        "从可达目标中选最能推进当前任务的一项。结合物品与已知线索，先完成可执行的前置条件。换区后更新下一步并避免折返。无安全进展选0。"
    ]
    if current:
        lines.append(
            "长期任务是「" + text(current, 60) + "」。保持这个任务，寻找下一步或前置条件。"
        )
        task = next((t for t in plans if t["title"] == current), None)
        if task and too_early(state, task):
            lines.append("当前任务的明确时间条件尚未满足，可以暂时选择其他可执行任务。")
    for number, task in enumerate(plans[:6], 1):
        parts = [("限时 " if task.get("timed") else "") + text(task["title"], 32)]
        if task.get("steps"):
            parts.append(text("、".join(task["steps"]), 48))
        elif task.get("description"):
            parts.append(text(task["description"], 52))
        lines.append(f"任务{number} " + " · ".join(parts))
    choices = []
    for i, o in enumerate(picks, 1):
        kind = KINDS[o.get("kind", "object")]
        related = [
            str(j) for j, task in enumerate(plans[:6], 1) if task["title"] in o.get("goals", ())
        ]
        details = [
            f"任务{j}" + o["guide"][plan["title"]][2]
            for j, plan in enumerate(plans[:6], 1)
            if plan["title"] in o.get("guide", {})
        ]
        hint = "，对话可能推进任务" + "、".join(related) if related else ""
        if details:
            hint = "，" + "；".join(details[:2])
        choices.append(
            dict(o, text=f"{i}. {kind}{label(o)}（路径约 {o['distance'] / 10:.1f}{hint}）")
        )
    return dict(speaker="任务规划", line="\n".join(lines), options=choices)


def unpack(reply, size, plans):
    data = json.loads(reply)
    if not isinstance(data, dict) or set(data) not in ({"choice"}, {"choice", "task"}):
        raise ValueError("任务选择格式无效")
    i = data.get("task", 0)
    n = data["choice"]
    if (
        type(i) is not int
        or not 0 <= i <= min(len(plans), 6)
        or type(n) is not int
        or not 0 <= n <= size
    ):
        raise ValueError("任务或目的地超出范围")
    return json.dumps({"choice": n}), plans[i - 1]["title"] if i and n else ""
