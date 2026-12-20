"""Build a bounded, read-only wiki planning request from the live game state."""

import json

import reference
import routes
from context import MAX_DATA, compact, text


def prepare(state, candidates, current_task="", history=None):
    plans, ordered = routes.ranked(state, candidates, current_task)
    plans = plans[:6]
    articles = reference.available(plans)
    sources = {i: reference.lookup(i, articles) for i in articles}
    sources = {
        i: entry
        for i, entry in sources.items()
        if entry.get("notes") and entry["notes"] != "资料不可用"
    }
    articles = {i: articles[i] for i in sources}
    if not articles:
        raise ValueError("当前任务没有匹配的离线 Wiki 资料")
    tasks = []
    for i, task in enumerate(plans, 1):
        info = {"number": i, "title": task["title"]}
        if task.get("steps"):
            info["activeSteps"] = [text(s, 130) for s in task["steps"][:5]]
        if task.get("description"):
            info["description"] = text(task["description"], 180)
        if task.get("timed"):
            info["timed"] = True
        if i in articles:
            info["wiki"] = sources[i]
        tasks.append(info)
    data = {
        "speaker": "Wiki主动规划",
        "currentTask": text(current_task, 80),
        "tasks": tasks,
        "wikiAvailable": list(articles),
        "world": {
            key: state[key]
            for key in (
                "area",
                "day",
                "hour",
                "minute",
                "endurance",
                "volition",
                "money",
                "level",
                "skillPoints",
            )
            if key in state
        },
        "nearby": [
            {
                "name": text(routes.label(o), 65),
                "kind": o.get("kind", "object"),
                "distance": o.get("distance"),
                "goals": o.get("goals", [])[:3],
                "guide": {k: v[2] for k, v in list(o.get("guide", {}).items())[:2]},
            }
            for o in ordered[:12]
        ],
    }
    for key, count in (
        ("completed", 8),
        ("gainedItems", 16),
        ("equippedItems", 8),
        ("fixedThoughts", 4),
        ("cookingThoughts", 3),
    ):
        if state.get(key):
            data["world"][key] = [text(v, 60) for v in state[key][:count]]
    if state.get("skills"):
        data["world"]["skills"] = state["skills"]
    if state.get("status") == "dialogue":
        data["dialogue"] = {
            "speaker": text(state.get("speaker", ""), 60),
            "line": text(state.get("line", ""), 300),
            "options": [text(o.get("text", ""), 120) for o in state.get("options", [])[:8]],
        }
    if history:
        data["history"] = history[-5:]
    while len(compact(data).encode()) > MAX_DATA:
        if data.get("history"):
            data["history"].pop(0)
        elif data["nearby"]:
            data["nearby"].pop()
        else:
            longest = max(
                (t for t in tasks if t.get("wiki", {}).get("notes")),
                key=lambda t: len(t["wiki"]["notes"]),
                default=None,
            )
            if longest and len(longest["wiki"]["notes"]) > 200:
                longest["wiki"]["notes"] = longest["wiki"]["notes"][:200]
                continue
            task = next((t for t in tasks if t.get("description") or t.get("activeSteps")), None)
            if task:
                if task.get("description"):
                    del task["description"]
                else:
                    task["activeSteps"].pop()
                continue
            raise ValueError("规划资料超过长度限制")
    return data


def parse(reply, data):
    result = json.loads(reply)
    if not isinstance(result, dict) or set(result) != {"task", "step", "reason"}:
        raise ValueError("规划回复格式错误")
    number = result["task"]
    if type(number) is not int or number not in data["wikiAvailable"]:
        raise ValueError("规划任务没有对应的 Wiki 资料")
    if any(
        not isinstance(result[k], str) or not result[k].strip() or len(result[k]) > 240
        for k in ("step", "reason")
    ):
        raise ValueError("规划内容无效")
    title = next(t["title"] for t in data["tasks"] if t["number"] == number)
    return {
        "task": title,
        "step": text(result["step"], 140),
        "reason": text(result["reason"], 140),
    }
