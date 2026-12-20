import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import panel
import routes
from driver import Driver
from test_session import options


class GoalPersistence(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.driver = Driver(options(), "key", Path(folder.name), None)
        self.target = dict(
            id=1, text="alpha clue", kind="object", distance=10, to="", **{"continue": False}
        )
        self.state = dict(
            status="idle",
            active=True,
            enabled=True,
            inWorld=True,
            canInvestigate=True,
            token="a",
            area="A",
            loadEpoch=1,
            tasks=["alpha", "beta"],
            journal=[
                dict(title="alpha", steps=["alpha clue"]),
                dict(title="beta", steps=["beta clue"]),
            ],
            nearby=[self.target],
        )
        self.driver.task_title = "alpha"
        self.driver.task_committed = True

    def ask_with(self, state, answer, current=None):
        menu = routes.menu(state, state["nearby"], self.driver.task_title)
        payload = dict(
            speaker=menu["speaker"],
            line=menu["line"],
            choices=[o["text"] for o in menu["options"]],
        )
        with (
            patch("reference.available", return_value={}),
            patch("driver.request", return_value=answer),
            patch.object(self.driver, "read", return_value=current or state),
            patch.object(self.driver, "log"),
        ):
            return self.driver.ask(state, payload)

    def test_other_model_task_does_not_replace_active_long_term_goal(self):
        with self.assertRaises(ValueError):
            self.ask_with(self.state, '{"choice":1,"task":2}')
        self.assertEqual(self.driver.task_title, "alpha")

    def test_stale_reply_cannot_switch_goal(self):
        stale = dict(self.state, token="b", area="B", tasks=["beta"])
        self.ask_with(self.state, '{"choice":1,"task":1}', stale)
        self.assertEqual(self.driver.task_title, "alpha")

    def test_rejected_action_does_not_commit_new_goal(self):
        state = dict(self.state, tasks=["beta"], journal=[dict(title="beta")])
        with (
            patch("reference.available", return_value={}),
            patch("driver.request", return_value='{"choice":1,"task":1}'),
            patch.object(self.driver, "read", return_value=state),
            patch("driver.submit", return_value=False),
            patch("driver.time.sleep"),
            patch.object(self.driver, "log"),
        ):
            self.assertTrue(self.driver.explore(state))
        self.assertEqual(self.driver.task_title, "alpha")

    def test_new_goal_committed_only_after_action_submission(self):
        finished = dict(
            self.state, tasks=["beta"], journal=[dict(title="beta", steps=["beta clue"])]
        )
        panel.observe_task(self.driver, finished)
        self.assertFalse(self.driver.task_committed)
        panel.observe_task(self.driver, finished)
        changed = dict(finished, status="dialogue", conversation=1, node=2, token="b")
        submitted = [False]

        def read():
            return changed if submitted[0] else finished

        def submit(*args):
            submitted[0] = True
            return True

        with (
            patch("reference.available", return_value={}),
            patch("driver.request", return_value='{"choice":1,"task":1}'),
            patch.object(self.driver, "read", side_effect=read),
            patch("driver.submit", side_effect=submit),
            patch("driver.matches_ack", return_value=True),
            patch("driver.time.sleep"),
            patch.object(self.driver, "log"),
        ):
            self.assertTrue(self.driver.explore(finished))
        self.assertEqual(self.driver.task_title, "beta")
        self.assertTrue(self.driver.task_committed)

    def test_long_term_goal_display_does_not_flicker_during_travel(self):
        self.driver.travel_goal = "倒推任务，核对前置条件"
        self.assertIn("alpha", panel.objective(self.driver))

    def test_area_and_unrelated_item_change_keep_committed_goal(self):
        state = dict(self.state, area="B", gainedItems=["new unrelated item"])
        panel.observe_task(self.driver, state)
        self.driver.targets(state)
        self.assertEqual(self.driver.task_title, "alpha")
        self.assertIn("alpha", panel.objective(self.driver))

    def test_current_task_stays_in_first_six_despite_new_local_matches(self):
        tasks = ["task" + str(i) for i in range(8)] + ["alpha"]
        state = dict(self.state, tasks=tasks, journal=[dict(title=t) for t in tasks])
        targets = [dict(self.target, goals=["task0"], guide={"task0": [99, 1, "可推进"]})]
        plans, _ = routes.ranked(state, targets, "alpha")
        self.assertEqual(plans[0]["title"], "alpha")
        self.assertIn("长期任务是「alpha」", routes.menu(state, targets, "alpha")["line"])

    def test_time_block_keeps_long_term_goal_visible(self):
        state = dict(
            self.state,
            hour=9,
            minute=0,
            journal=[dict(title="alpha", steps=["21:00以后再来"]), dict(title="beta")],
        )
        menu = routes.menu(state, [self.target], "alpha")
        self.assertIn("时间条件尚未满足", menu["line"])
        panel.observe_task(self.driver, state)
        self.assertEqual(self.driver.task_title, "alpha")


if __name__ == "__main__":
    unittest.main()
