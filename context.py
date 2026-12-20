"""Compact, confirmed game history. Pure Python bookkeeping, no local inference."""

import hashlib
import json
import re
import time
from collections import OrderedDict

from memory import Evidence, Store

TAG = re.compile(r"</?(?:color|b|i|u|size|sprite|font|style|link|alpha|br)\b[^>]{0,100}>", re.I)
WORLD_KEYS = (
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
MAX_DATA = 6500


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def text(value, limit):
    value = " ".join(TAG.sub("", str(value)).split())
    if len(value) > limit:
        return value[: limit - 16] + "…" + value[-15:]
    return value


def fingerprint(value):
    return hashlib.sha256(compact(value).encode()).hexdigest()


class Notebook(Evidence):
    """Recent dialogue plus targeted retrieval from the full confirmed branch."""

    def __init__(self):
        super().__init__()
        self.past = []
        self.recent = []
        self.locations = []

    def confirm(self, state, mode, label, after=None):
        is_target = mode == "explore"
        card = dict(
            who="调查" if is_target else text(state.get("speaker", ""), 36),
            line="" if is_target else text(state.get("line", ""), 185),
            action="" if mode == "continue" else text(label, 100),
            branch=self.branch_key(state),
            conversation=state.get("conversation"),
            area=text(state.get("area", ""), 50),
            day=state.get("day"),
            hour=state.get("hour"),
        )
        if is_target:
            card["target"] = text(label, 70)
        if after and after.get("status") == "dialogue" and mode != "continue":
            card["result"] = text(after.get("line", ""), 100)
            card["nextSpeaker"] = text(after.get("speaker", ""), 36)
        if after and "tasks" in after and "tasks" in state:
            gained = [t for t in after["tasks"] if t not in state["tasks"]]
            if gained:
                card["task"] = text(gained[0], 75)
        if after and "gainedItems" in after and "gainedItems" in state:
            new = [t for t in after["gainedItems"] if t not in state["gainedItems"]]
            if new:
                card["received"] = text(new[0], 64)
        self.add({k: v for k, v in card.items() if v is not None})

    def add(self, card):
        self.append(card)
        if card.get("target"):
            self.locations = (self.locations + [card["target"]])[-8:]
        entry = [card["who"], text(card["line"], 100)]
        if card.get("action"):
            entry.append(text(card["action"], 70))
        # Evict a block, not one message per step. Most requests share an append-only prefix.
        self.recent.append(entry)
        if len(self.recent) > 10:
            keep = [[e[0], e[2]] for e in self.recent[:5] if len(e) == 3]
            self.past = (self.past + keep)[-8:]
            self.recent = self.recent[5:]

    @staticmethod
    def branch_key(state):
        return fingerprint([state.get("conversation"), state.get("node"), state.get("line")])

    def data(self, state, menu, goal="", objective=""):
        # Never truncate a current choice, because a missing qualifier can change its meaning.
        choices = [" ".join(TAG.sub("", o).split()) for o in menu["choices"]]
        if not choices or not all(choices) or len(choices) > 32:
            raise ValueError("候选项为空或过多")
        if len(set(choices)) != len(choices):
            raise ValueError("候选项文字重复，需手动处理")
        world = {k: state[k] for k in WORLD_KEYS if k in state}
        if "area" in world:
            world["area"] = text(world["area"], 48)
        for k, limit in [
            ("tasks", 5),
            ("completed", 3),
            ("gainedItems", 12),
            ("equippedItems", 8),
            ("fixedThoughts", 4),
            ("cookingThoughts", 3),
        ]:
            if state.get(k):
                world[k] = [text(v, 45) for v in state[k][:limit]]
        # Send detailed skills for checks, four base abilities otherwise.
        checks = [i + 1 for i, o in enumerate(state.get("options", [])) if o.get("check")]
        seen = [i + 1 for i, o in enumerate(state.get("options", [])) if o.get("seen")]
        if state.get("skills"):
            world["skills"] = {
                k: v
                for k, v in state["skills"].items()
                if checks or k in ("intellect", "psyche", "fysique", "motorics")
            }
        recalled = self.recall(state, menu, goal, len(self.recent))
        result = dict(
            objective=text(objective, 64),
            earlier=self.past[:],
            history=self.recent[:],
            related=recalled,
            investigated=self.locations[:],
            world=world,
            seen=seen,
            checks=checks,
            tried=self.tried.get(self.branch_key(state), [])[-5:],
            speaker=text(menu["speaker"], 50),
            line=text(menu["line"], 700),
            choices=choices,
        )
        result = {k: v for k, v in result.items() if v or k in ("line", "choices")}
        # Bound bytes before network I/O. Preserve goal, state, current text and every answer.
        for field in ("earlier", "history", "investigated", "related"):
            while result.get(field) and len(compact(result).encode()) > MAX_DATA:
                result[field].pop(0)
        if len(compact(result).encode()) > MAX_DATA:
            raise ValueError("本轮输入超过安全上限，改由玩家选择")
        return result

    def save(self, slot):
        return Store(slot.parent.parent / "AssistantMemory").put(slot, self)

    @classmethod
    def restore(cls, slot):
        return Store(slot.parent.parent / "AssistantMemory").read(slot)


class DecisionCache:
    """Short-lived, in-memory exact matches only. A fresh token still gates each click."""

    def __init__(self):
        self.items = OrderedDict()

    def get(self, key):
        item = self.items.get(key)
        if item and item[0] > time.monotonic():
            return item[1]
        return None

    def put(self, key, answer):
        self.items[key] = (time.monotonic() + 90, answer)
        self.items.move_to_end(key)
        if len(self.items) > 32:
            self.items.popitem(last=False)
