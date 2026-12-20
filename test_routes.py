import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import panel
import planner
import reference
import routes
from driver import Driver
from test_session import options


class Navigation(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.d = Driver(options(), "", Path(folder.name), None)
        self.person = dict(
            id=1,
            text="Klaasje",
            kind="person",
            distance=1280,
            to="",
            **{"continue": False},
        )
        self.door = dict(
            id=2,
            text="stairs",
            kind="exit",
            to="B",
            distance=1137,
            **{"continue": False},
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
            speaker=m["speaker"],
            line=m["line"],
            choices=[o["text"] for o in m["options"]],
        )
        with patch("driver.request", side_effect=answer), patch.object(self.d, "log"):
            self.d.ask(self.state, payload)
        self.assertEqual(self.d.proposed_task, "询问卡拉洁")
        self.assertEqual(self.d.task_title, "")
        self.assertEqual(self.d.meter.calls, 1)

    def test_free_exploration_keeps_active_long_term_task(self):
        self.d.task_title = "询问卡拉洁"
        menu = routes.menu(self.state, self.state["nearby"], self.d.task_title)
        payload = dict(
            speaker=menu["speaker"],
            line=menu["line"],
            choices=[o["text"] for o in menu["options"]],
        )
        with (
            patch("driver.request", return_value='{"choice":1,"task":0}'),
            patch.object(self.d, "log"),
        ):
            self.d.ask(self.state, payload)
        self.assertEqual(self.d.task_title, "询问卡拉洁")

    def test_return_when_no_other_routes_prevent_ping_pong(self):
        self.d.traversed.add(("B", "A"))
        self.assertEqual(self.d.targets(self.state), [self.person])
        self.d.failed_routes.add(("A", 1))
        self.assertEqual(self.d.targets(self.state), [self.door])
        self.d.traversed.add(("A", "B"))
        self.assertFalse(self.d.targets(self.state))
        self.d.reset_memory()
        self.assertEqual(len(self.d.targets(self.state)), 2)

    def test_failed_route_recovers_after_cooldown(self):
        with patch("driver.time.monotonic", return_value=100):
            self.d.fail_route("A", 1)
            self.assertEqual(self.d.targets(self.state), [self.door])
        with patch("driver.time.monotonic", return_value=146):
            self.assertIn(self.person, self.d.targets(self.state))

    def test_visited_exit_recovers_after_cooldown_and_task_change(self):
        self.d.explored.add(2)
        self.d.traversed.add(("A", "B"))
        self.d.route_visits[("A", "B")] = 280
        with patch("driver.time.monotonic", return_value=100):
            self.assertNotIn(self.door, self.d.targets(self.state))
            changed = dict(self.state, tasks=["新任务"])
            self.assertIn(self.door, self.d.targets(changed))
        self.d.traversed.add(("A", "B"))
        self.d.route_visits[("A", "B")] = 280
        with patch("driver.time.monotonic", return_value=281):
            self.assertIn(self.door, self.d.targets(changed))

    def test_previously_visited_person_is_reconsidered_after_task_progress(self):
        self.d.explored.add(self.person["id"])
        self.d.visited_steps.add(self.d.step_identity(self.state, self.person))
        self.assertNotIn(self.person, self.d.targets(self.state))
        changed = dict(self.state, tasks=["新任务"])
        self.assertIn(self.person, self.d.targets(changed))

    def test_transient_failure_retries_with_backoff(self):
        with (
            patch("driver.time.monotonic", return_value=100),
            patch.object(self.d, "log"),
        ):
            self.d.wait_for_change(self.state, "回复异常")
        with patch("driver.time.monotonic", return_value=129):
            self.assertEqual(self.d.waiting_phase(self.state, "调查中"), "回复异常")
        with (
            patch("driver.time.monotonic", return_value=130),
            patch.object(self.d, "log"),
        ):
            self.assertEqual(self.d.waiting_phase(self.state, "调查中"), "调查中")
            self.d.wait_for_change(self.state, "回复异常")
        with patch("driver.time.monotonic", return_value=189):
            self.assertEqual(self.d.waiting_phase(self.state, "调查中"), "回复异常")
        with patch("driver.time.monotonic", return_value=190):
            self.assertEqual(self.d.waiting_phase(self.state, "调查中"), "调查中")

    def test_bad_model_reply_does_not_consume_dialogue(self):
        state = dict(
            self.state,
            status="dialogue",
            conversation=10,
            node=2,
            options=[
                dict(id=1, text="A", **{"continue": False}),
                dict(id=2, text="B", **{"continue": False}),
            ],
        )
        with (
            patch.object(self.d, "read", return_value=state),
            patch("driver.time.sleep"),
            patch("driver.choose", side_effect=ValueError),
        ):
            with self.assertRaises(ValueError):
                self.d.step(state)
        self.assertNotIn(state["token"], self.d.used)
        self.assertFalse(self.d.visits)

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

    def test_open_container_then_collect(self):
        container = dict(
            id=4, text="cabinet", kind="container", distance=10, to="", **{"continue": False}
        )
        state = dict(self.state, nearby=[container])
        opened = dict(state, status="loot", loot=7, token="loot")
        finished = dict(state, token="done")
        with (
            patch.object(self.d, "read", side_effect=[state, opened, finished]),
            patch("driver.time.sleep"),
            patch("driver.submit", return_value=True),
            patch("driver.matches_ack", return_value=True),
            patch("driver.choose", return_value=4),
            patch.object(self.d, "log"),
        ):
            self.assertTrue(self.d.explore(state))
            self.assertTrue(self.d.collect(opened))
        self.assertEqual(self.d.stats["confirmed"], 2)
        self.assertEqual(panel.phase_for(opened, 1), "收集中")

    def test_scouts_reachable_ground_when_no_target_is_left(self):
        state = dict(
            self.state,
            position=[0, 0, 0],
            nearby=[],
            waypoints=[dict(position=[160, 0, 0], distance=160)],
        )
        arrived = dict(state, position=[160, 0, 0], token="after", moving=False)
        (self.d.folder / "scout-ack").write_text(json.dumps(dict(token="a", scout=1)))
        with (
            patch.object(self.d, "read", side_effect=[state, arrived]),
            patch("driver.time.sleep"),
            patch.object(self.d, "log"),
        ):
            self.assertTrue(self.d.scout(state))
        self.assertEqual(self.d.stats["confirmed"], 1)
        self.assertFalse(self.d.frontiers(state))
        self.assertEqual(panel.phase_for(state, 1, has_target=False, has_frontier=True), "探索中")

    def test_navigation_disabled_and_no_network_if_stale(self):
        with (
            patch.object(self.d, "read", return_value=dict(self.state, enabled=False)),
            patch("driver.request") as mock,
            patch("driver.time.sleep"),
        ):
            self.assertTrue(self.d.explore(self.state))
            mock.assert_not_called()
        self.assertEqual(panel.phase_for(self.state, 0), "等对白")

    def test_single_dream_figure_is_selected_without_network(self):
        target = dict(self.person, text="Hanged Tequila")
        state = dict(self.state, area="Dream-2", nearby=[target])
        after = dict(state, status="dialogue", conversation=100, node=1, token="b")
        with (
            patch.object(self.d, "read", side_effect=[state, after]),
            patch("driver.time.sleep"),
            patch("driver.submit", return_value=True) as submit,
            patch("driver.matches_ack", return_value=True),
            patch("driver.request") as request,
            patch.object(self.d, "log"),
        ):
            self.assertTrue(self.d.explore(state))
        submit.assert_called_once_with(self.d.folder, state, target["id"])
        request.assert_not_called()
        self.assertEqual(self.d.stats["confirmed"], 1)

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

    def test_flag_match_beats_same_name_and_nearer_npc(self):
        target = dict(self.person, id=4, text="someone", goals=["晚上再问"], distance=2000)
        plans, ordered = routes.ranked(self.state, [self.person, target])
        self.assertEqual(plans[0]["title"], "晚上再问")
        self.assertEqual(ordered[0], target)
        self.assertIn("可能推进任务1", routes.menu(self.state, ordered, "")["options"][0]["text"])

    def test_only_active_response_links_are_forwarded(self):
        s = dict(self.state, options=[dict(goals=["隐藏", "询问卡拉洁"]), dict(seen=True)])
        data = self.d.book.data(s, dict(speaker="a", line="?", choices=["yes", "no"]))
        self.assertEqual(data["world"]["progress"], {"1": ["询问卡拉洁"]})
        self.assertEqual(data["world"]["activeSteps"], [["询问卡拉洁", "找卡拉洁"]])
        self.assertNotIn("隐藏", str(data))

    def test_high_odds_include_red_and_reopened_white(self):
        options = [
            dict(check=True, seen=True, roll=dict(type="white", pct=91)),
            dict(check=True, roll=dict(type="red", pct=80), goals=["询问卡拉洁"]),
            dict(check=True, roll=dict(type="white", pct=79)),
            dict(check=True, roll=dict(type="red")),
            dict(check=True, roll=dict(type="red", pct=True)),
        ]
        data = self.d.book.data(
            dict(self.state, options=options),
            dict(speaker="a", line="?", choices=list("abcde")),
        )
        self.assertEqual(data["seen"], [1])
        self.assertEqual(data["world"]["highChance"], [2, 1])
        self.assertNotIn("pct", data["world"]["rolls"]["4"])
        self.assertNotIn("pct", data["world"]["rolls"]["5"])
        self.assertEqual(data["world"]["rolls"]["2"]["type"], "red")

    def test_recursive_planning_and_cycles(self):
        s = dict(
            self.state,
            tasks=["找到证据"],
            paths={
                "1": [[0, [], [], []], [1, [0], ["var", False, "key"], ["找到证据"]]],
                "2": [[0, [], [], []], [1, [0], ["var", False, "pass"], ["@key"]]],
                "3": [[0, [], [], []], [1, [0], [], ["@pass"]]],
            },
        )
        targets = [dict(self.person, id=i, branch=[i]) for i in (1, 2, 3)]
        info = planner.annotate(s, targets)
        self.assertEqual(routes.ranked(s, info)[1][0]["id"], 3)
        self.assertTrue(info[2]["guide"]["找到证据"][2].startswith("先补前置"))
        s["paths"]["3"][1][2] = ["var", False, "key"]
        self.assertFalse(any(o["goals"] for o in planner.annotate(s, targets)))
        s["paths"]["1"][1][2] = ["var", True, "key"]
        self.assertEqual(planner.annotate(s, targets)[0]["goals"], ["找到证据"])

    def test_choice_path_does_not_return_through_current_hub(self):
        s = dict(
            self.state,
            tasks=["A"],
            conversation=9,
            node=5,
            paths={"9": [[8, [5], [], ["A"]], [5, [3], [], []], [3, [], [], []]]},
        )
        opts = [dict(id=1, branch=[9, 3]), dict(id=2, branch=[9, 8])]
        result = planner.annotate(s, opts)
        self.assertNotIn("guide", result[0])
        self.assertEqual(result[1]["goals"], ["A"])

    def test_unlimited_and_leveling(self):
        conf = dict(
            self.d.original,
            limit="unlimited",
            requests="unlimited",
            explore="unlimited",
            budget="unlimited",
            leveling=True,
        )
        panel.apply(self.d, conf)
        self.assertTrue(self.d.args.leveling)
        self.assertEqual(self.d.args.explore, float("inf"))
        self.assertEqual(self.d.meter.limit, float("inf"))
        self.assertIsNone(self.d.meter.budget)
        self.assertEqual(self.d.args.limit, float("inf"))
        s = dict(
            skillPoints=1,
            skills={"logic": 3, "volition": 1},
            upgrades={"logic": 0, "volition": 0},
        )
        self.assertEqual(planner.upgrade(s), "volition")
        self.assertEqual(planner.upgrade(dict(s, failedWhite=["logic"])), "logic")
        self.assertIsNone(planner.upgrade(dict(s, skillPoints=0)))

    def test_replan_only_once_until_situation_changes(self):
        with (
            patch.object(self.d, "read", return_value=self.state),
            patch("driver.time.sleep"),
            patch("driver.choose", return_value=None) as ask,
            patch.object(self.d, "log"),
        ):
            self.assertTrue(self.d.explore(self.state))
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(
            self.d.waiting_phase(dict(self.state, token="changed"), "调查中"), "等线索"
        )
        self.assertEqual(
            self.d.waiting_phase(dict(self.state, position=[1, 2, 3]), "调查中"),
            "调查中",
        )

    def test_offline_tool_is_scoped(self):
        for invalid in [True, 0, -1, 2, "1", "https://example.org"]:
            with self.assertRaises(ValueError):
                reference.lookup(invalid, {1: (1, "item")})

    def test_lookup_once_then_validate_model_choice(self):
        m = routes.menu(self.state, self.state["nearby"], "")
        payload = dict(
            speaker=m["speaker"],
            line=m["line"],
            choices=[o["text"] for o in m["options"]],
        )
        with (
            patch("driver.request", side_effect=['{"wiki":1}', '{"task":1,"choice":1}']),
            patch.object(self.d, "read", return_value=self.state),
            patch.object(self.d, "log"),
            patch("reference.available", return_value={1: (234, "task")}),
            patch("reference.lookup", return_value={"notes": "investigate"}) as lookup,
        ):
            self.d.meter.budget = None
            self.d.ask(self.state, payload)
        lookup.assert_called_once()
        self.assertEqual(self.d.meter.calls, 2)
