import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from context import MAX_DATA, Notebook, compact
from memory import Checkpoints, Store, digest, find_slot


def turn(i, who="值班员", line="在车站询问钥匙。", area="station"):
    return dict(
        speaker=who,
        line=line,
        conversation=i,
        node=i + 1,
        area=area,
        day=1,
        hour=8,
        status="dialogue",
        money=4,
        endurance=2,
        volition=1,
        options=[
            dict(text="看看钥匙", seen=True, check=False),
            dict(text="去找朋友", seen=False, check=True),
        ],
    )


class RecallTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.saves = self.path / "SaveGames"
        self.saves.mkdir()
        self.store = Store(self.path / "journal")
        self.book = Notebook()

    def slot(self, name, content=b"{}"):
        path = self.saves / (name + ".ntwtf.zip")
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(name + ".2nd.ntwtf.json", content)
        return path

    def test_long_range_recall(self):
        original = turn(11)
        self.book.confirm(
            original, "model", "询问储物柜编号", turn(12, "值班员", "编号是蓝色的17号。")
        )
        for i in range(1000):
            self.book.confirm(
                turn(100 + i, "路人", f"远处的灯亮了 {i}", "road"), "continue", "继续"
            )
        query = dict(speaker="值班员", line="再问一个问题？", choices=["查看储物柜", "离开"])
        data = self.book.data(original, query, "寻找储物柜")
        self.assertIn("蓝色的17号", compact(data["related"]))
        self.assertIn("询问储物柜编号", data["tried"])
        self.assertLessEqual(len(compact(data).encode()), MAX_DATA)
        self.assertEqual(data["seen"], [1])
        self.assertEqual(data["checks"], [2])
        self.assertEqual(len(self.book.cards), 1001)

    def test_rollback_never_leaks_future(self):
        old = self.slot("A")
        self.book.confirm(turn(1), "model", "先去车站")
        self.store.put(old, self.book)
        self.book.confirm(turn(2), "model", "后来的线索")
        self.store.put(self.slot("B", b'{"later":true}'), self.book)
        after = self.store.read(old)
        self.assertEqual(len(after.cards), 1)
        self.assertNotIn("后来的线索", compact(after.cards))
        self.assertEqual(self.store.read(self.slot("A", b'{"other":true}')).cards, [])

    def test_unknown_or_ambiguous_load(self):
        a = self.slot("A")
        b = self.slot("B")
        self.assertIsNone(find_slot([a, b], {}))
        self.assertIsNone(find_slot([a, b], dict(loadedData=digest(b"{}"))))
        self.assertEqual(
            find_slot([a, b], dict(loadedData=digest(b"{}"), loadedName=digest(b"A"))), a
        )
        self.assertIsNone(
            find_slot([a], dict(loadedName=digest(b"A"), loadedData=digest(b"bad")))
        )
        self.assertEqual(find_slot([a], dict(loadedData=digest(b"{}}}"))), a)
        self.assertIsNone(find_slot([a], dict(loadedData=digest(b"{}}}}"))))

    def test_checkpoints_read_only(self):
        driver = SimpleNamespace(book=self.book, activity=Mock(), log=Mock())
        driver.reset_memory = lambda: setattr(driver, "book", Notebook())
        tracker = Checkpoints(self.saves, self.store)
        state = dict(loadEpoch=0, inWorld=True)
        with patch("memory.time.monotonic", side_effect=[1, 2, 3, 4, 5, 6]):
            tracker.observe(driver, state)
            driver.book.confirm(turn(1), "model", "寻找包裹")
            slot = self.slot("test")
            original = slot.read_bytes()
            tracker.observe(driver, state)
            tracker.observe(driver, state)
            driver.book.confirm(turn(2), "model", "另一个结局")
            tracker.observe(driver, dict(loadEpoch=1, inWorld=False, loadingSave=True))
            tracker.observe(driver, dict(loadEpoch=1, inWorld=True, loadedName=digest(b"test")))
            self.assertEqual(len(driver.book.cards), 1)
            self.assertEqual(slot.read_bytes(), original)
            tracker.observe(driver, dict(loadEpoch=2, inWorld=True))
            self.assertFalse(driver.book.cards)

    def test_payload_includes_only_approved_facts(self):
        sample = turn(1)
        sample.update(
            gainedItems=["门卡"],
            equippedItems=["风衣"],
            tasks=["找回包裹"],
            skills={"logic": 4, "psyche": 2},
            hidden="spoiler",
            loadedData="local-only",
        )
        context = self.book.data(sample, dict(speaker="A", line="你好", choices=["是", "否"]))
        self.assertIn("门卡", compact(context))
        self.assertEqual(context["world"]["skills"]["logic"], 4)
        self.assertNotIn("spoiler", compact(context))
        self.assertNotIn("local-only", compact(context))

    def test_important_item_and_task_changes(self):
        before = turn(12)
        after = turn(13)
        before.update(tasks=[], gainedItems=[])
        after.update(tasks=["归还书本"], gainedItems=["蓝色书签"])
        self.book.confirm(before, "model", "检查柜子", after)
        self.assertEqual(self.book.cards[-1]["task"], "归还书本")
        self.assertEqual(self.book.cards[-1]["received"], "蓝色书签")

    def test_restore_from_short_load_signal(self):
        slot = self.slot("a", b'{"game":1}')
        self.book.confirm(turn(9), "model", "问路")
        self.store.put(slot, self.book)
        tracker = Checkpoints(self.saves, self.store)
        driver = SimpleNamespace(book=Notebook(), activity=Mock(), log=Mock())
        driver.reset_memory = lambda: setattr(driver, "book", Notebook())
        tracker.observe(driver, dict(loadEpoch=0, inWorld=False))
        tracker.observe(
            driver, dict(loadEpoch=1, inWorld=False, loadedData=digest(b'{"game":1}}}'))
        )
        tracker.observe(
            driver, dict(loadEpoch=1, inWorld=True, loadedData=digest(b'{"game":1}}}'))
        )
        self.assertEqual(len(driver.book.cards), 1)
        tracker.observe(driver, dict(loadUnknown=True))
        self.assertEqual(len(driver.book.cards), 0)

    def test_current_prompt_outweighs_historical_text(self):
        self.book.confirm(turn(1), "model", "上次选择")
        data = self.book.data(
            turn(2), dict(line="当前对白", speaker="A", choices=["新选项", "离开"])
        )
        self.assertEqual(data["choices"], ["新选项", "离开"])
        with self.assertRaises(ValueError):
            self.book.data(turn(2), dict(line="", speaker="A", choices=["A" * 7000]))

    def test_exit_autosave_uses_known_payload_before_reset(self):
        original = self.slot("A")
        self.book.confirm(turn(1), "model", "检查包裹")
        self.store.put(original, self.book)
        tracker = Checkpoints(self.saves, self.store)
        driver = SimpleNamespace(book=Notebook(), activity=Mock(), log=Mock())
        driver.reset_memory = lambda: setattr(driver, "book", Notebook())
        tracker.observe(driver, dict(loadEpoch=1, inWorld=True, loadedData=digest(b"{}")))
        self.assertEqual(len(driver.book.cards), 1)
        auto = self.slot("AutoSave, here")
        before = auto.read_bytes()
        tracker.observe(driver, dict(loadEpoch=2, inWorld=False))
        self.assertFalse(driver.book.cards)
        self.assertEqual(self.store.read(auto).cards, self.book.cards)
        self.assertEqual(before, auto.read_bytes())
        tracker.observe(driver, dict(loadEpoch=3, inWorld=True, loadedData=digest(b"{}")))
        self.assertEqual(driver.book.cards, self.book.cards)

    def test_disagreeing_histories_and_unknown_exit_are_not_linked(self):
        from memory import shared_history

        a = self.slot("A")
        b = self.slot("B")
        self.book.confirm(turn(1), "model", "旧任务")
        self.store.put(a, self.book)
        known = dict(loadedData=digest(b"{}"))
        self.assertIsNone(shared_history([a, b], known, self.store))
        self.book.confirm(turn(2), "model", "新任务")
        self.store.put(b, self.book)
        self.assertIsNone(shared_history([a, b], known, self.store))
        driver = SimpleNamespace(book=Notebook(), activity=Mock(), log=Mock())
        tracker = Checkpoints(self.saves, self.store)
        tracker.observe(driver, dict(loadEpoch=1, inWorld=True, loadedName=digest(b"A"), **known))
        auto = self.slot("AutoSave, elsewhere", b'{"other":1}')
        tracker.finish(driver)
        self.assertFalse(self.store.read(auto).cards)
