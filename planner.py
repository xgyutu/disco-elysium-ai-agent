"""Backward search on local, read-only dialogue edges. No script evaluation."""

import heapq
from collections import defaultdict


def annotate(state, options):
    paths = state.get("paths")
    if not paths or not options:
        return options
    starts = defaultdict(list)
    for o in options:
        branch = o.get("branch")
        if branch and not o.get("continue"):
            starts[str(branch[0]), branch[1] if len(branch) > 1 else 0].append(o["id"])
    ends = defaultdict(list)
    nodes = {}
    for cid, rows in paths.items():
        for n, parents, guard, goals in rows:
            nodes[cid, n] = (parents, guard)
            for title in goals:
                ends[title].append((cid, n))
    # Penalize missing conditions first, then unknown conditions, then length.
    cache = {}

    def routes(goal):
        if goal in cache:
            return cache[goal]
        found = {}
        visited = set()
        queue = [(0, 0, 0, cid, n, (), ()) for cid, n in ends[goal]]
        heapq.heapify(queue)
        while queue:
            blocked, uncertain, steps, cid, n, missing, verified = heapq.heappop(queue)
            key = cid, n
            if key in visited or key not in nodes:
                continue
            visited.add(key)
            if str(state.get("conversation")) == cid and n == state.get("node"):
                continue
            parents, guard = nodes[key]
            if guard:
                if len(guard) != 3:
                    uncertain += 1
                elif not guard[1]:
                    blocked += 1
                    missing = ((guard[0], guard[2]),) + missing
                else:
                    verified = (guard[0],) + verified
            for ident in starts.get(key, []):
                found[ident] = (steps, missing, uncertain, verified)
            for parent in parents:
                if (cid, parent) not in visited:
                    heapq.heappush(
                        queue, (blocked, uncertain, steps + 1, cid, parent, missing, verified)
                    )
        cache[goal] = found
        return found

    hints = defaultdict(dict)
    for title in state.get("tasks", []):
        if title not in ends:
            continue
        pending = [(title, 0)]
        traced = set()
        for goal, depth in pending:
            if goal in traced:
                continue
            traced.add(goal)
            for ident, (steps, missing, unknown, verified) in routes(goal).items():
                if missing:
                    kind, key = missing[0]
                    if key and "@" + key in ends:
                        pending.append(("@" + key, depth + 1))
                    score = 0
                    note = {"kim": "需金在场", "task": "需激活前置任务"}.get(kind, "有未满足条件")
                else:
                    score = (18 if depth else 20) if not unknown else (10 if depth else 12)
                    note = ("先补前置" if depth else "可推进") + f"·{steps}段"
                    if unknown:
                        note += "·条件待核实"
                    if "kim" in verified:
                        note += "·金在场"
                old = hints[ident].get(title)
                if not old or (score, -steps) > (old[0], -old[1]):
                    hints[ident][title] = (score, steps, note)
    result = []
    for o in options:
        facts = hints.get(o["id"], {})
        if not facts:
            result.append(o)
            continue
        linked = [t for t in o.get("goals", []) if t not in facts]
        linked.extend(t for t, info in facts.items() if info[0])
        result.append(dict(o, goals=linked, guide=facts))
    return result


# Baseline coverage for investigation, conversation and survivability.
SKILLS = {
    "perception": "五感发达",
    "logic": "逻辑思维",
    "visualCalculus": "视觉微积分",
    "volition": "意志力",
    "endurance": "坚忍不拔",
    "empathy": "通情达理",
    "authority": "争强好胜",
    "interfacing": "鬼鬼祟祟",
    "rhetoric": "能说会道",
    "drama": "戏剧表演",
    "encyclopedia": "百科全书",
    "conceptualization": "标新立异",
    "inlandEmpire": "内陆帝国",
    "suggestion": "暗示",
    "espritDeCorps": "同舟共济",
    "physicalInstrument": "强身健体",
    "electrochemistry": "食髓知味",
    "halfLight": "疑神疑鬼",
    "painThreshold": "钢筋铁骨",
    "shivers": "天人感应",
    "handEyeCoordination": "眼手协调",
    "reaction": "反应速度",
    "savoirFaire": "身手矫健",
    "composure": "泰然自若",
}


def upgrade(state):
    if not state.get("skillPoints", 0) > 0:
        return None
    skills = state.get("skills", {})
    allowed = [name for name in SKILLS if name in state.get("upgrades", {}) and name in skills]

    def weight(name):
        score = 0
        if name in state.get("failedWhite", []):
            score += 90
        if name in ("endurance", "volition") and skills[name] <= 2:
            score += 60
        if name in ("logic", "perception", "visualCalculus", "empathy", "interfacing"):
            score += 14
        return score - 3 * skills[name] - state["upgrades"][name]

    return max(allowed, key=weight, default=None)
