"""Local evidence ledger. No model, embeddings, extra requests or game-save edits."""

import hashlib
import heapq
import json
import math
import re
import sqlite3
import time
import zipfile
import zlib
from collections import Counter, defaultdict
from pathlib import Path


def digest(b):
    return hashlib.sha256(b).hexdigest()


def terms(s):
    result = set()
    for word in re.findall(r"[一-鿿]+|[a-zA-Z0-9]+", s.lower()):
        if word[0].isascii():
            if len(word) > 2 and word not in {
                "the",
                "has",
                "had",
                "you",
                "and",
                "what",
                "was",
                "for",
                "that",
                "this",
                "your",
                "not",
                "are",
            }:
                result.add(word)
        else:
            result.update(word[i : i + 2] for i in range(len(word) - 1))
    return result


class Evidence:
    """Index by actor, conversation, location, branch, topic and task."""

    def __init__(self):
        self.cards = []
        self.index = defaultdict(list)
        self.tried = defaultdict(list)
        self.targets = set()

    def append(self, card):
        i = len(self.cards)
        self.cards.append(card)
        for name in ("who", "area", "conversation", "target"):
            value = card.get(name)
            if value:
                self.index[(name, value)].append(i)
        for word in terms(
            " ".join(
                card.get(k, "")
                for k in ("who", "line", "action", "result", "target", "task", "received")
            )
        ):
            self.index[("word", word)].append(i)
        if card.get("branch") and card.get("action"):
            self.tried[card["branch"]].append(card["action"])
        if card.get("target"):
            self.targets.add((card.get("area", ""), card["target"]))

    def recall(self, state, menu, goal, skip):
        # No full game database, future outcomes or guessed facts. Prefer rare matches.
        scores = Counter()
        end = len(self.cards) - skip
        if end <= 0:
            return []

        def add(key, weight):
            for i in self.index.get(key, ()):
                if i < end:
                    scores[i] += weight

        actor = state.get("speaker")
        if actor and actor not in {"YOU", "You", "你"}:
            add(("who", actor), 12)
        if state.get("area"):
            add(("area", state["area"]), 2)
        if state.get("conversation"):
            add(("conversation", state["conversation"]), 5)
        search = " ".join([goal, menu["line"], *menu["choices"], *state.get("tasks", [])])
        for term in terms(search):
            hits = self.index.get(("word", term))
            if hits:
                add(("word", term), min(4.0, math.log(1 + len(self.cards) / len(hits))))
        # Keep one representative per turn. End with chronological order.
        best = []
        seen = set()
        for i in heapq.nlargest(20, scores, key=lambda i: (scores[i], i)):
            card = self.cards[i]
            sign = (card.get("who"), card.get("line"), card.get("action"))
            if sign in seen or scores[i] < 2:
                continue
            seen.add(sign)
            best.append(i)
            if len(best) >= 4:
                break
        return [
            {
                k: v
                for k, v in self.cards[i].items()
                if k not in ("branch", "conversation") and v != ""
            }
            for i in sorted(best)
        ]


class Store:
    """Immutable 32-event chunks shared by snapshots. An old save owns its own head."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = self.directory / "memory.sqlite3"
        if self.db.is_symlink() or self.directory.is_symlink():
            raise ValueError("不允许使用链接作为记忆目录")
        with self.connect() as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS chunks (id TEXT PRIMARY KEY, data BLOB NOT NULL)"
            )
            c.execute(
                "CREATE TABLE IF NOT EXISTS slots (digest TEXT PRIMARY KEY, chunks TEXT NOT NULL)"
            )

    def connect(self):
        conn = sqlite3.connect(self.db)
        self.db.chmod(0o600)
        return conn

    def put(self, slot, book):
        if slot.is_symlink() or not slot.is_file():
            raise ValueError("存档路径异常")
        key = digest(slot.read_bytes())
        blocks = []
        with self.connect() as c:
            if c.execute("SELECT 1 FROM slots WHERE digest=?", (key,)).fetchone():
                return key
            for i in range(0, len(book.cards), 32):
                raw = json.dumps(
                    book.cards[i : i + 32], ensure_ascii=False, separators=(",", ":")
                ).encode()
                blocks.append(digest(raw))
                c.execute(
                    "INSERT OR IGNORE INTO chunks VALUES(?,?)", (blocks[-1], zlib.compress(raw))
                )
            c.execute("INSERT OR IGNORE INTO slots VALUES(?,?)", (key, json.dumps(blocks)))
        return key

    def read(self, slot):
        from context import Notebook

        if slot.is_symlink():
            return Notebook()
        key = digest(slot.read_bytes())
        book = Notebook()
        with self.connect() as c:
            row = c.execute("SELECT chunks FROM slots WHERE digest=?", (key,)).fetchone()
            if not row:
                return book
            try:
                for token in json.loads(row[0]):
                    packed = c.execute("SELECT data FROM chunks WHERE id=?", (token,)).fetchone()
                    if not packed:
                        return Notebook()
                    raw = zlib.decompress(packed[0])
                    if digest(raw) != token:
                        return Notebook()
                    for card in json.loads(raw):
                        book.add(card)
            except (ValueError, TypeError, KeyError, zlib.error):
                return Notebook()
        return book


SUFFIX = ".ntwtf.zip"


def signature(p):
    stat = p.stat()
    return (stat.st_ino, stat.st_size, stat.st_mtime_ns)


def matching_slots(candidates, state):
    """Require a unique engine identifier. Never assume the newest slot was loaded."""
    name = state.get("loadedName")
    data = state.get("loadedData")
    if not (name or data):
        return []
    matches = []
    for slot in candidates:
        if slot.is_symlink() or not slot.is_file():
            continue
        prefix = slot.name[: -len(SUFFIX)]
        if name and name not in {digest(prefix.encode()), digest(slot.name.encode())}:
            continue
        if data:
            try:
                with zipfile.ZipFile(slot) as z:
                    items = [i for i in z.infolist() if i.filename.endswith(".2nd.ntwtf.json")]
                    if len(items) != 1 or items[0].file_size > 16_777_216:
                        continue
                    raw = z.read(items[0]).decode("utf-8-sig").encode()
                    # The macOS IL2CPP loader can append two closing braces to the in-memory string.
                    if data not in (digest(raw), digest(raw + b"}}")):
                        continue
            except (zipfile.BadZipFile, OSError, UnicodeError, RuntimeError):
                continue
        matches.append(slot)
    return matches


def find_slot(candidates, state):
    matches = matching_slots(candidates, state)
    return matches[0] if len(matches) == 1 else None


def shared_history(candidates, state, store):
    """An ambiguous load is safe only when every complete archive has the same known history."""
    slots = matching_slots(candidates, state)
    if not slots:
        return None
    try:
        book = store.read(slots[0])
        if len(slots) > 1 and (
            not book.cards or any(store.read(p).cards != book.cards for p in slots[1:])
        ):
            return None
        return book
    except (OSError, ValueError):
        return None


class Checkpoints:
    """Tie confirmed history to a stable archive, not the account, time or character."""

    def __init__(self, saves, store):
        self.saves = saves
        self.store = store
        self.baseline = self.scan()
        self.changes = {}
        self.epoch = None
        self.resolved = False
        self.last_scan = 0
        self.pending = False
        self.last_lookup = None
        self.last_data = None
        self.was_running = False

    def scan(self):
        files = {}
        for p in self.saves.glob("*" + SUFFIX):
            try:
                if p.is_file() and not p.is_symlink():
                    files[p] = signature(p)
            except FileNotFoundError:
                continue
        return files

    def finish(self, driver):
        """Catch a single exit autosave before clearing the previous branch.

        Never attach based on the latest filename alone. This last-moment fallback
        requires the exact payload already identified by the running game.
        """
        if not self.was_running or not self.last_data or not driver.book.cards:
            return
        current = self.scan()
        changed = [p for p, sig in current.items() if self.baseline.get(p) != sig]
        if len(changed) != 1 or not changed[0].name.startswith("AutoSave,"):
            return
        slot = changed[0]
        if not find_slot(changed, dict(loadedData=self.last_data)):
            return
        try:
            with zipfile.ZipFile(slot) as archive:
                if (
                    sum(i.file_size for i in archive.infolist()) > 64 * 1024 * 1024
                    or archive.testzip()
                ):
                    return
            if signature(slot) != current[slot]:
                return
            self.store.put(slot, driver.book)
            self.baseline[slot] = current[slot]
            driver.log("exit_checkpoint", records=len(driver.book.cards))
        except (OSError, ValueError, zipfile.BadZipFile, RuntimeError):
            return

    def observe(self, driver, state):
        if state.get("loadUnknown"):
            if self.epoch is not None:
                driver.reset_memory()
            self.epoch = None
            self.was_running = False
            self.last_data = None
            self.resolved = False
            return
        if "loadEpoch" not in state:
            return
        epoch = state["loadEpoch"]
        if (
            self.epoch == epoch
            and not self.resolved
            and (state.get("loadedData") or state.get("loadedName"))
        ):
            self.pending = True
        if self.epoch != epoch:
            if self.epoch is not None:
                if (
                    not state.get("inWorld")
                    and not state.get("loadingSave")
                    and not (state.get("loadedName") or state.get("loadedData"))
                ):
                    self.finish(driver)
                driver.reset_memory()
            self.last_lookup = None
            self.last_data = None
            self.was_running = False
            self.epoch = epoch
            self.baseline = self.scan()
            self.changes.clear()
            self.resolved = False
            self.pending = state.get("loadingSave", False) or bool(
                state.get("loadedName") or state.get("loadedData")
            )
        if state.get("loadingSave"):
            self.was_running = False
            self.pending = True
            return
        if not state.get("inWorld"):
            return
        self.was_running = True
        self.last_data = state.get("loadedData") or self.last_data
        lookup = (epoch, state.get("loadedName"), state.get("loadedData"))
        if not self.resolved and self.pending and lookup != self.last_lookup:
            self.last_lookup = lookup
            book = shared_history(self.baseline, state, self.store)
            if book is not None:
                driver.book = book
                if driver.book.cards:
                    driver.activity.event("resumed")
                driver.log("restored", records=len(driver.book.cards))
                self.resolved = True
            elif driver.book.cards:
                self.resolved = True
        now = time.monotonic()
        if now - self.last_scan < 0.7:
            return
        self.last_scan = now
        current = self.scan()
        for p, sig in current.items():
            if self.baseline.get(p) == sig:
                continue
            if self.changes.get(p) != sig:
                self.changes[p] = sig
                continue
            try:
                with zipfile.ZipFile(p) as z:
                    if not any(n.endswith(".2nd.ntwtf.json") for n in z.namelist()):
                        continue
                if signature(p) != sig:
                    continue
                if driver.book.cards:
                    self.store.put(p, driver.book)
                    driver.activity.event("saved")
                    driver.log("checkpoint", records=len(driver.book.cards))
                self.baseline[p] = sig
                self.changes.pop(p, None)
            except (zipfile.BadZipFile, FileNotFoundError):
                continue
        for p in set(self.baseline) - set(current):
            self.baseline.pop(p, None)
            self.changes.pop(p, None)
