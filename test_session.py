import hashlib
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import panel
import trial
from context import MAX_DATA, Notebook, compact
from decisions import ZHIPU_MODEL, ZHIPU_URL, count_usage, estimate_yuan, payload
from driver import Driver, submit
from usage import Meter


def options():
    return SimpleNamespace(
        url=ZHIPU_URL,
        model=ZHIPU_MODEL,
        goal="检查房间",
        effort="high",
        panel=True,
        explore=1,
        limit=30,
        max_requests=15,
        ask_single=False,
        budget_usd=0.01,
        cny_per_usd=6.6808,
    )


MENU = dict(speaker="线索", line="调查什么？", choices=["窗边", "桌子"])
STATE = dict(
    MENU,
    conversation=8,
    node=90,
    token="private-id",
    verifiedDirectory="/local/private",
    day=1,
    hour=8,
    money=0,
    endurance=3,
    tasks=["寻找线索"],
)


class UsageTests(unittest.TestCase):
    def test_rate_is_weighted_not_request_mean(self):
        meter = Meter(options(), None)
        for prompt, cached in [(100, 100), (900, 0)]:
            meter.begin()
            meter.record(dict(prompt=prompt, cached=cached, output=10))
        self.assertEqual(meter.summary()["hit_pct"], 10)
        self.assertEqual(panel.recent(meter.rows)["recentPct"], 10)
        self.assertAlmostEqual(
            meter.summary()["usd"], (900 * 0.8 + 100 * 0.23 + 20 * 2.8) / 6680800, 9
        )
        self.assertAlmostEqual(estimate_yuan(234, 358, 0), 0.0011896)

    def test_missing_is_not_zero(self):
        self.assertEqual(count_usage(None), {})
        self.assertNotIn("cached", count_usage({"prompt_tokens": 90, "completion_tokens": 6}))
        self.assertNotIn(
            "cached",
            count_usage(
                dict(
                    prompt_tokens=3,
                    completion_tokens=1,
                    prompt_tokens_details=dict(cached_tokens=5),
                )
            ),
        )
        meter = Meter(options(), None)
        meter.begin()
        meter.record({})
        self.assertIsNone(meter.summary()["hit_pct"])
        self.assertEqual(meter.summary()["unknown_usage"], 1)
        with self.assertRaises(RuntimeError):
            meter.begin()

    def test_window_and_limits(self):
        m = Meter(options(), None)
        for i in range(6):
            m.begin()
            m.record(dict(prompt=100, output=1, cached=100 if i == 0 else 0))
        self.assertEqual(panel.recent(m.rows)["recentPct"], 0)
        self.assertAlmostEqual(m.summary()["hit_pct"], 16.667)
        m.budget = 1e-9
        with self.assertRaises(RuntimeError):
            m.begin()
        self.assertEqual(m.calls, 6)

    def test_api_effort(self):
        args = options()
        self.assertEqual(payload(args, MENU)["reasoning_effort"], "high")
        self.assertEqual(payload(args, MENU)["thinking"]["type"], "enabled")
        args.effort = "medium"
        with self.assertRaises(ValueError):
            payload(args, MENU)


class SessionTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.driver = Driver(options(), "test-only", self.root, 5)
        self.config = self.driver.original

    def packet(self, **updates):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        with left, right:
            right.settimeout(1)
            packet = dict(url=ZHIPU_URL, key="", settings=self.config)
            packet.update(updates)
            right.send(compact(packet).encode())
            panel.receive(self.driver, left)
            return right.recv(80).decode()

    def test_api_key_never_goes_to_disk(self):
        self.assertEqual(self.packet(key="temporary-test-credential"), "ok")
        self.assertEqual(self.driver.key, "temporary-test-credential")
        for p in self.root.iterdir():
            self.assertNotIn("temporary-test-credential", p.read_text())
        self.assertEqual(self.packet(clear=True), "empty")
        self.assertEqual(self.driver.key, "")

    def test_endpoint_rebinding(self):
        url = "https://example.com/v1"
        self.assertEqual(self.packet(url=url), "invalid")
        self.assertEqual(self.driver.args.url, ZHIPU_URL)
        self.assertEqual(self.packet(url=url, key="replacement"), "ok")
        self.assertEqual(self.driver.args.url, url + "/chat/completions")
        self.assertFalse(self.driver.meter.priced)
        self.driver.meter.begin()
        self.assertEqual(self.packet(url=ZHIPU_URL, key="other"), "locked")
        self.assertEqual(self.driver.key, "replacement")
        for bad in [
            "http://example.org",
            "https://a:b@example.com",
            "https://example.org?key=value",
        ]:
            with self.assertRaises(ValueError):
                panel.endpoint(bad)

    def test_change_settings_preserves_cost(self):
        m = self.driver.meter
        m.begin()
        m.record(dict(prompt=90, output=30, cached=9))
        total = m.summary()
        self.assertEqual(
            self.packet(settings=dict(self.config, effort="low", goal="safe", limit=60)), "ok"
        )
        self.assertEqual(self.driver.args.effort, "low")
        self.assertEqual(self.driver.args.limit, 60)
        self.assertEqual(m.summary(), total)
        self.assertEqual(self.packet(settings=dict(self.config, budget=-1)), "invalid")

    def test_activity_throttle(self):
        now = [1]
        a = panel.Activity(lambda: now[0])
        a.event("explore", label="Viscal (Broken Window)")
        self.assertTrue(a.poll())
        self.assertIn("破窗", a.shown)
        for i in range(50):
            a.event("continue", STATE)
            self.assertFalse(a.poll())
        a.event("model", STATE, finished=True)
        now[0] = 30.9
        self.assertFalse(a.poll())
        now[0] = 31
        self.assertTrue(a.poll())
        self.assertIn("结束", a.shown)
        now[0] = 400
        self.assertFalse(a.poll())

    def test_history_bounded_by_exact_save(self):
        b = self.driver.book
        for j in range(100):
            b.confirm(dict(STATE, line=str(j) + "细节" * 300), "model", "检查" * 50)
        content = compact(b.data(STATE, MENU))
        self.assertLessEqual(len(content.encode()), MAX_DATA)
        self.assertNotIn("private-id", content)
        self.assertNotIn("/local/private", content)
        self.assertIn("寻找线索", content)
        self.assertLess(content.index("history"), content.index("choices"))
        slot = self.root / "SaveGames" / "test.zip"
        slot.parent.mkdir()
        slot.write_bytes(b"demo")
        before = hashlib.sha256(slot.read_bytes()).hexdigest()
        b.save(slot)
        self.assertEqual(before, hashlib.sha256(slot.read_bytes()).hexdigest())
        self.assertEqual(Notebook.restore(slot).recent, b.recent)
        slot.write_bytes(b"other")
        self.assertEqual(Notebook.restore(slot).recent, [])

    def test_exact_answer_cache(self):
        def respond(args, key, data, usage):
            usage(dict(prompt=234, output=358, cached=0))
            return '{"choice":2}'

        with (
            patch("driver.request", side_effect=respond) as mock,
            patch.object(self.driver, "log"),
        ):
            self.driver.ask(STATE, MENU)
            self.driver.ask(dict(STATE, token="new"), MENU)
            self.assertEqual(mock.call_count, 1)
            self.assertEqual(self.driver.stats["local_hits"], 1)
            self.driver.ask(dict(STATE, money=10), MENU)
            self.assertEqual(mock.call_count, 2)
            self.driver.ask(STATE, dict(MENU, choices=["桌子", "窗边"]))
            self.assertEqual(mock.call_count, 3)
            self.driver.reset_memory()
            self.driver.ask(STATE, MENU)
            self.assertEqual(mock.call_count, 4)

    def test_pause_discards_inflight(self):
        old = dict(STATE, enabled=True, epoch=0)
        (self.root / "state").write_text(compact(dict(old, enabled=False, epoch=1, token="new")))
        self.assertFalse(submit(self.root, old, 9))
        self.assertFalse((self.root / "action").exists())

    def test_refuse_nontrial_profile(self):
        with self.assertRaises(ValueError):
            trial.profile(self.root)
        profile = trial.profile(self.root / "temp")
        self.assertEqual(trial.slots(profile), [])
        alias = self.root / "alias"
        alias.symlink_to(profile)
        with self.assertRaises(ValueError):
            trial.profile(alias)

    def test_options_not_used_when_inactive(self):
        from driver import playable

        self.assertFalse(playable(dict(STATE, status="dialogue", options=[1], active=False)))
        self.assertFalse(playable(dict(STATE, status="dialogue", options=[1], loadingSave=True)))

    def test_recent_stats_do_not_leak_credentials(self):
        self.driver.meter.begin()
        self.driver.meter.record(dict(prompt=210, output=66, cached=20))
        panel.update(self.driver, "运行中")
        self.assertNotIn("test-only", (self.root / "hud").read_text())
        self.assertNotIn("private-id", (self.root / "hud").read_text())

    def test_live_availability_does_not_change_summary(self):
        s = dict(active=True, enabled=True, status="idle", canMove=False)
        self.assertEqual(panel.phase_for(s, 1), "等移动")
        self.assertEqual(panel.phase_for(dict(s, nearby=[1], canMove=True), 1), "调查中")
        self.assertEqual(panel.phase_for(s, 0), "等对白")
        self.assertEqual(panel.phase_for(dict(s, active=False), 1), "等切回")
        self.assertEqual(panel.phase_for(dict(s, enabled=False), 1), "已暂停")
        self.assertFalse(self.driver.activity.poll())
