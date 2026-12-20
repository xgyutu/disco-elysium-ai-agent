import hashlib
import json
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import panel
import trial
from context import MAX_DATA, Notebook, compact
from decisions import (
    ZHIPU_MODEL,
    ZHIPU_URL,
    ReplyTruncated,
    count_usage,
    estimate_yuan,
    payload,
    request,
)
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
        self.assertEqual(payload(args, MENU)["max_tokens"], 2048)
        args.effort = "medium"
        with self.assertRaises(ValueError):
            payload(args, MENU)

    def test_truncated_answer_is_billed_but_never_used(self):
        data = dict(
            usage=dict(prompt_tokens=200, completion_tokens=2048),
            choices=[dict(finish_reason="length", message=dict(content='{"choice":1}'))],
        )
        samples = []
        with patch("decisions.urllib.request.build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.read.return_value = json.dumps(data).encode()
            with self.assertRaises(ReplyTruncated):
                request(options(), "", MENU, samples.append)
        self.assertEqual(samples, [dict(prompt=200, output=2048)])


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
            self.packet(settings=dict(self.config, effort="low", goal="safe", limit=60)),
            "ok",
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

    def test_timed_status_preserves_the_last_milestone_and_lock(self):
        def hud():
            return json.loads((self.root / "hud").read_text())

        self.driver.activity.event("resumed")
        with patch("panel.time.time", return_value=100):
            panel.update(self.driver, "思考中", action="智谱正在比较 3 个回答", timer=True)
        waiting = hud()
        self.assertEqual(waiting["since"], 100)
        self.assertIn("3 个回答", waiting["current"])
        self.assertIn("恢复", waiting["summary"])
        with patch("panel.time.time", return_value=110):
            panel.update(self.driver, self.driver.phase)
            self.assertEqual(hud(), waiting)
            panel.update(self.driver, "移动中", action="正在走向破窗", timer=True)
        self.assertEqual(hud()["since"], 110)
        self.assertEqual(hud()["summary"], waiting["summary"])
        panel.update(self.driver, "回复截断", True)
        panel.update(self.driver, self.driver.phase)
        self.assertEqual(hud()["since"], 0)
        self.assertTrue(hud()["lock"])
        self.assertIn("超限", hud()["current"])
        self.assertEqual(self.driver.meter.calls, 0)

    def test_request_exposes_only_the_progress_label_and_count(self):
        def respond(args, key, data, usage):
            report = (self.root / "hud").read_text()
            self.assertNotIn(self.driver.key, report)
            self.assertNotIn("窗边", report)
            self.assertIn("比较 2 个调查目标", report)
            self.assertGreater(json.loads(report)["since"], 0)
            usage(dict(prompt=63, output=33, cached=0))
            return '{"choice":1}'

        with (
            patch("driver.request", side_effect=respond),
            patch.object(self.driver, "log"),
        ):
            self.driver.ask(dict(STATE, status="idle"), MENU)
        self.assertEqual(self.driver.meter.calls, 1)
        info = json.loads((self.root / "hud").read_text())
        self.assertEqual(info["phase"], "核对中")
        self.assertEqual(info["since"], 0)

    def test_phase_explains_blockers_and_finished_exploration(self):
        base = dict(
            active=True,
            enabled=True,
            status="idle",
            canInvestigate=True,
            nearby=[dict(text="Ceiling Fan", id=2)],
        )
        for changes, expected in [
            (dict(status="initializing"), "初始化"),
            (dict(view="LobbyView", loadedData="x", inWorld=False), "读档中"),
            (dict(view="PauseView"), "等场景"),
            (dict(status="waiting"), "等选项"),
            (dict(confirm="yes"), "等确认"),
            (dict(worldLocked=True), "等操作"),
            (dict(blockedByOrb=True), "等提示"),
        ]:
            self.assertEqual(panel.phase_for(dict(base, **changes), 1), expected)
        self.assertEqual(panel.phase_for(base, 0, explored=1), "调查完成")
        self.driver.explored.add(2)
        self.driver.visited_steps.add(self.driver.step_identity(base, base["nearby"][0]))
        self.assertEqual(self.driver.targets(base), [])
        self.assertEqual(panel.phase_for(base, 1, has_target=False), "等新目标")

    def test_disconnected_panel_ends_without_acting(self):
        import agent

        game = SimpleNamespace(poll=lambda: None)
        with (
            patch("panel.receive", side_effect=ConnectionResetError),
            patch.object(self.driver, "log") as log,
        ):
            agent.panel_loop(self.driver, game, None)
        log.assert_called_once_with("panel_closed")
        self.assertFalse((self.root / "action").exists())

    def test_entity_route_is_independent_of_ground_hover(self):
        s = dict(
            active=True,
            enabled=True,
            status="idle",
            canMove=False,
            canInvestigate=True,
            nearby=[dict(text="Viscal (Broken Window)", id=1)],
            inWorld=True,
        )
        self.assertTrue(panel.can_investigate(s))
        self.assertEqual(panel.phase_for(s, 1), "调查中")
        for field in (
            "worldLocked",
            "blockedByOrb",
            "moving",
            "inMenu",
            "loading",
            "loadingSave",
            "loadUnknown",
            "confirm",
        ):
            self.assertFalse(panel.can_investigate(dict(s, **{field: True})), field)
        self.assertFalse(panel.can_investigate(dict(s, canInvestigate=False, canMove=True)))
        self.assertFalse(panel.can_investigate(dict(s, active=False)))
        self.assertFalse(panel.can_investigate(dict(s, enabled=False)))
        self.assertFalse(panel.can_investigate(dict(s, status="dialogue")))

    def test_progress_and_model_use_same_goal(self):
        self.driver.destination = "破窗"
        panel.update(self.driver, "移动中", action="正在走向破窗", timer=True)
        start = json.loads((self.root / "hud").read_text())
        self.assertIn("破窗", start["objective"])
        self.driver.activity.event("explore", label="Viscal (Broken Window)")
        self.driver.destination = ""

        def respond(args, key, data, usage):
            live = json.loads((self.root / "hud").read_text())
            self.assertEqual(live["objective"], start["objective"])
            self.assertEqual(data["objective"], live["objective"])
            self.assertNotEqual(live["current"], start["current"])
            usage(dict(prompt=200, output=10, cached=0))
            return '{"choice":1}'

        with (
            patch("driver.request", side_effect=respond),
            patch.object(self.driver, "log"),
        ):
            self.driver.ask(STATE, MENU)
        self.driver.activity.event("model", STATE, finished=True)
        self.assertNotEqual(panel.objective(self.driver), start["objective"])
        self.assertEqual(self.driver.meter.calls, 1)

    def waiting(self, **changes):
        state = dict(
            STATE,
            status="dialogue",
            advance="subtitle",
            options=[],
            active=True,
            enabled=True,
            loadEpoch=1,
            epoch=1,
        )
        state.update(changes)
        return state

    def test_never_nudge_a_choice_or_a_background_game(self):
        self.assertIsNotNone(self.driver.advance_key(self.waiting()))
        for bad in (
            dict(options=[dict(id=1, check=True, **{"continue": False})]),
            dict(options=[dict(id=1, **{"continue": False})]),
            dict(loadingSave=True),
            dict(loadUnknown=True),
            dict(confirm="confirm"),
            dict(active=False),
            dict(enabled=False),
            dict(advance="intro"),
            dict(advance=None),
            dict(inMenu=True),
            dict(loading=True),
        ):
            self.assertIsNone(self.driver.advance_key(self.waiting(**bad)), bad)
        self.assertEqual(self.packet(settings=dict(self.config, advance=False)), "ok")
        self.assertIsNone(self.driver.advance_key(self.waiting()))
        self.assertFalse((self.root / "action").exists())

    def test_one_nudge_only_after_a_stable_wait(self):
        s = self.waiting()
        self.assertEqual(panel.phase_for(s, 1), "等点击")
        with (
            patch.object(self.driver, "log"),
            patch("driver.time.sleep"),
            patch.object(self.driver, "read", return_value=dict(s, token="changed")),
        ):
            self.assertTrue(self.driver.advance(s))
        self.assertFalse((self.root / "action").exists())
        with (
            patch.object(self.driver, "log"),
            patch.object(self.driver, "read", return_value=s),
        ):
            self.assertTrue(self.driver.submit_advance(s))
            action = self.root / "action"
            self.assertEqual(
                json.loads(action.read_text()),
                dict(token=s["token"], advance="subtitle"),
            )
            action.unlink()
            self.assertFalse(self.driver.submit_advance(s))
            self.assertFalse(self.driver.submit_advance(dict(s, token="different")))
        self.assertEqual(self.driver.stats["submitted"], 1)
        self.assertEqual(self.driver.stats["confirmed"], 0)
        self.assertEqual(self.driver.meter.calls, 0)

    def test_intro_requires_a_receipt_and_state_change(self):
        s = self.waiting(status="idle", advance="intro")
        after = dict(s, token="new", advance=None)
        panel.observe_task(self.driver, s)
        self.assertIn("清醒", panel.objective(self.driver))
        panel.write(self.root, "advance-ack", dict(token=s["token"], advance="intro"))
        with (
            patch.object(self.driver, "log"),
            patch("driver.time.sleep"),
            patch.object(self.driver, "read", side_effect=[s, s, s, after]),
        ):
            self.assertTrue(self.driver.advance(s))
        self.assertEqual(self.driver.stats["confirmed"], 1)
        self.assertEqual(self.driver.stats["advance"], 1)
        self.assertFalse(self.driver.book.cards)
        self.assertEqual(self.driver.meter.calls, 0)

    def test_last_actions_are_bounded_and_reset_with_the_branch(self):
        a = self.driver.activity
        a.event("explore", label="Ceiling Fan")
        a.poll()
        for n in range(6):
            a.event("model", STATE, label=f"回答{n}")
        panel.update(self.driver, "选答中")
        live = json.loads((self.root / "hud").read_text())
        self.assertEqual(len(live["lastActions"]), 5)
        self.assertIn("回答5", live["lastActions"][-1])
        self.assertIn("吊扇", live["objective"])
        self.driver.reset_memory()
        panel.update(self.driver, "已暂停")
        live = json.loads((self.root / "hud").read_text())
        self.assertEqual(live["lastActions"], [])
        for key in ("detail", "summary", "objective"):
            self.assertNotIn("吊扇", live[key])

    def test_visible_task_is_stable_until_finished(self):
        current = dict(active=True, status="idle", tasks=["找到房间钥匙", "调查窗户"])
        panel.observe_task(self.driver, current)
        self.assertIn("房间钥匙", panel.objective(self.driver))
        panel.observe_task(self.driver, dict(current, tasks=list(reversed(current["tasks"]))))
        self.assertIn("房间钥匙", panel.objective(self.driver))
        panel.observe_task(self.driver, dict(current, tasks=["调查窗户"]))
        self.assertIn("调查窗户", panel.objective(self.driver))
        self.driver.reset_memory()
        self.assertNotIn("调查窗户", panel.objective(self.driver))

    def test_saved_key_is_only_available_on_the_official_panel(self):
        import agent
        import disco_vault

        args = options()
        with patch("disco_vault.available", return_value=True) as found:
            self.assertIs(agent.panel_key(args, ""), disco_vault.SAVED)
            self.assertEqual(agent.panel_key(args, "explicit"), "explicit")
            args.url = "https://example.org/glm"
            self.assertFalse(agent.panel_key(args, ""))
            args.url = ZHIPU_URL
            args.model = "something-else"
            self.assertFalse(agent.panel_key(args, ""))
            args.model = ZHIPU_MODEL
            args.panel = False
            self.assertFalse(agent.panel_key(args, ""))
            self.assertEqual(found.call_count, 1)

    def test_keychain_is_never_forwarded_to_custom_endpoints(self):
        import disco_vault

        args = options()
        with (
            patch("disco_vault.complete") as native,
            patch("decisions.urllib.request.build_opener") as opener,
        ):
            args.url = "https://example.org/glm"
            with self.assertRaises(ValueError):
                request(args, disco_vault.SAVED, MENU)
            native.assert_not_called()
            opener.assert_not_called()
        with patch("disco_vault.save") as save:
            self.assertEqual(
                self.packet(key="dummy", remember=True, url="https://example.org/v1"),
                "invalid",
            )
            save.assert_not_called()

    def test_keychain_save_reuse_and_clear(self):
        import disco_vault

        with patch("disco_vault.save") as save, patch("disco_vault.forget") as forget:
            self.assertEqual(self.packet(key="temporary-fixture-only", remember=True), "ok")
            self.assertIs(self.driver.key, disco_vault.SAVED)
            save.assert_called_once_with("temporary-fixture-only", replace=True)
            self.assertEqual(self.packet(remember=True), "ok")
            self.assertIs(self.driver.key, disco_vault.SAVED)
            settings = json.loads((self.root / "config").read_text())
            self.assertTrue(settings["stored"])
            self.assertTrue(settings["hasKey"])
            self.assertNotIn("temporary-fixture-only", (self.root / "config").read_text())
            self.assertEqual(self.packet(url="https://some.other.service/v1"), "invalid")
            self.assertIs(self.driver.key, disco_vault.SAVED)
            self.assertEqual(self.packet(clear=True), "empty")
            forget.assert_called_once()
            self.assertFalse(self.driver.key)
            self.assertFalse(json.loads((self.root / "config").read_text())["stored"])

    def test_keychain_failure_preserves_active_credential(self):
        import disco_vault

        with patch("disco_vault.save", side_effect=disco_vault.KeychainError):
            self.assertEqual(self.packet(key="dummy", remember=True), "keychain")
        self.assertEqual(self.driver.key, "test-only")
        self.assertFalse((self.root / "config").exists())

    def test_stored_transport_preserves_billing_and_choice_validation(self):
        import disco_vault

        reply = dict(
            choices=[dict(finish_reason="stop", message=dict(content='{"choice":1}'))],
            usage=dict(
                prompt_tokens=100,
                completion_tokens=12,
                prompt_tokens_details=dict(cached_tokens=30),
            ),
        )
        samples = []
        with patch("disco_vault.complete", return_value=reply) as native:
            result = request(options(), disco_vault.SAVED, MENU, samples.append)
            self.assertEqual(result, '{"choice":1}')
            body = json.loads(native.call_args.args[0])
            self.assertEqual(body["model"], ZHIPU_MODEL)
            self.assertNotIn("Authorization", body)
            self.assertEqual(samples, [dict(prompt=100, output=12, cached=30)])
