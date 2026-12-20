import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import panel
import routes
from driver import Driver
from test_session import options


class Navigation(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.d = Driver(options(), "", Path(folder.name), None)
        self.person = dict(
            id=1, text="Klaasje", kind="person", distance=1280, to="", **{"continue": False}
        )
        self.door = dict(
            id=2, text="stairs", kind="exit", to="B", distance=1137, **{"continue": False}
        )
        self.state = dict(
            enabled=True,
            active=True,
            inWorld=True,
            status="idle",
            token="a",
            canInvestigate=True,
            area="A",
            nearby=[self.person, self.door],
            tasks=["晚上再问", "询问卡拉洁"],
            journal=[
                dict(title="晚上再问", timed=True),
                dict(title="询问卡拉洁", steps=["找卡拉洁"]),
            ],
        )

    def test_reachable_task_beats_unrelated_deadline(self):
        plans, choices = routes.ranked(self.state, [self.door, self.person])
        self.assertEqual(plans[0]["title"], "询问卡拉洁")
        self.assertEqual(choices[0], self.person)
        self.state["journal"][0]["steps"] = ["联系卡拉洁"]
        self.assertTrue(routes.ranked(self.state, choices)[0][0]["timed"])

    def test_stale_or_hidden_tasks_excluded(self):
        self.state["tasks"] = ["晚上再问"]
        self.assertEqual(len(routes.journal(self.state)), 1)
        self.assertNotIn("卡拉洁", routes.menu(self.state, [self.door], "")["line"])

    def test_task_choice_is_validated(self):
        plans = routes.journal(self.state)
        for bad in [
            dict(choice=True),
            dict(choice=2, task=3),
            dict(choice=1, task=-1),
            dict(choice=1, cmd="go"),
        ]:
            with self.assertRaises(ValueError):
                routes.unpack(json.dumps(bad), 2, plans)
        self.assertEqual(routes.unpack('{"choice":1,"task":2}', 2, plans)[1], "询问卡拉洁")

    def test_model_links_goal_and_route_in_one_call(self):
        def answer(args, key, data, usage):
            self.assertIn("任务1", data["line"])
            usage(dict(prompt=120, output=20, cached=0))
            return '{"choice":1,"task":1}'

        m = routes.menu(self.state, self.state["nearby"], "")
        payload = dict(
            speaker=m["speaker"], line=m["line"], choices=[o["text"] for o in m["options"]]
        )
        with patch("driver.request", side_effect=answer), patch.object(self.d, "log"):
            self.d.ask(self.state, payload)
        self.assertEqual(self.d.task_title, "询问卡拉洁")
        self.assertEqual(self.d.meter.calls, 1)

    def test_return_when_no_other_routes_prevent_ping_pong(self):
        self.d.traversed.add(("B", "A"))
        self.assertEqual(self.d.targets(self.state), [self.person])
        self.d.failed_routes.add(("A", 1))
        self.assertEqual(self.d.targets(self.state), [self.door])
        self.d.traversed.add(("A", "B"))
        self.assertFalse(self.d.targets(self.state))
        self.d.reset_memory()
        self.assertEqual(len(self.d.targets(self.state)), 2)

    def test_arrival_does_not_require_immediate_next_move(self):
        s = self.state
        after = dict(s, area="B", canInvestigate=False, position=[1, 2, 3], token="b")
        with (
            patch.object(self.d, "read", side_effect=[s, after]),
            patch("driver.time.sleep"),
            patch("driver.submit", return_value=True),
            patch("driver.matches_ack", return_value=True),
            patch("driver.choose", return_value=2),
            patch.object(self.d, "log"),
        ):
            self.assertTrue(self.d.explore(s))
        self.assertIn(("A", "B"), self.d.traversed)
        self.assertEqual(self.d.stats["confirmed"], 1)

    def test_navigation_disabled_and_no_network_if_stale(self):
        with (
            patch.object(self.d, "read", return_value=dict(self.state, enabled=False)),
            patch("driver.request") as mock,
            patch("driver.time.sleep"),
        ):
            self.assertTrue(self.d.explore(self.state))
            mock.assert_not_called()
        self.assertEqual(panel.phase_for(self.state, 0), "等对白")

    def test_rejected_destination_does_not_leave_a_false_moving_status(self):
        s = self.state
        with (
            patch.object(self.d, "read", side_effect=[s, dict(s, token="b")]),
            patch("driver.time.sleep"),
            patch("driver.submit", return_value=True),
            patch("driver.matches_ack", return_value=False),
            patch("driver.choose", return_value=2),
            patch.object(self.d, "log"),
        ):
            self.assertTrue(self.d.explore(s))
        self.assertFalse(self.d.travel_goal or self.d.destination)
        self.assertEqual(self.d.targets(s), [self.person])
        self.assertEqual(self.d.stats["confirmed"], 0)
