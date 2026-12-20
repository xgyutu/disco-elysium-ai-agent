import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import decisions
import wikiplan
from driver import Driver
from test_session import options


class WikiPlanTests(unittest.TestCase):
    def setUp(self):
        self.state = {
            "tasks": ["案件", "另一任务"],
            "journal": [
                {"title": "案件", "steps": ["寻找线索"], "timed": True},
                {"title": "另一任务", "steps": ["问话"]},
            ],
            "area": "Martinaise",
            "day": 1,
            "hour": 9,
            "gainedItems": ["证据"],
            "skills": {"logic": 3},
        }
        self.targets = [dict(id=1, text="Kineema", kind="object", distance=10, to="")]

    def test_plan_contains_live_facts_and_only_matched_wiki(self):
        with (
            patch("reference.available", return_value={1: (42, "The case")}),
            patch("reference.lookup", return_value={"task": 1, "notes": "wiki step"}),
        ):
            data = wikiplan.prepare(self.state, self.targets, "案件")
        self.assertEqual(data["world"]["gainedItems"], ["证据"])
        self.assertEqual(data["tasks"][0]["activeSteps"], ["寻找线索"])
        self.assertEqual(data["wikiAvailable"], [1])
        result = wikiplan.parse(json.dumps(dict(task=1, step="调查警车", reason="有线索")), data)
        self.assertEqual(result["task"], data["tasks"][0]["title"])
        with self.assertRaises(ValueError):
            wikiplan.parse(json.dumps(dict(task=2, step="问话", reason="线索")), data)
        prompt = decisions.payload(options(), data)["messages"][0]["content"]
        self.assertIn("Wiki", prompt)
        self.assertNotIn('只输出 {"wiki"', prompt)

    def test_missing_wiki_never_fakes_a_plan(self):
        with patch("reference.available", return_value={}):
            with self.assertRaisesRegex(ValueError, "没有匹配"):
                wikiplan.prepare(self.state, self.targets)

    def test_reply_must_be_validated(self):
        data = {"wikiAvailable": [1], "tasks": [{"number": 1, "title": "案件"}]}
        for value in [True, 0, 2, "1"]:
            with self.assertRaises(ValueError):
                wikiplan.parse(json.dumps(dict(task=value, step="调查", reason="线索")), data)
        with self.assertRaises(ValueError):
            wikiplan.parse('{"task":1,"step":"","reason":"x"}', data)

    def test_paused_plan_is_billed_and_stale_result_is_rejected(self):
        state = dict(
            self.state,
            status="idle",
            active=True,
            inWorld=True,
            enabled=False,
            loadEpoch=2,
            epoch=1,
            position=[1, 2, 3],
            nearby=[],
        )
        data = {"wikiAvailable": [1], "tasks": [{"number": 1, "title": "案件"}]}
        with tempfile.TemporaryDirectory() as td:
            driver = Driver(options(), "key", Path(td), None)
            driver.meter.budget = None
            with (
                patch("wikiplan.prepare", return_value=data),
                patch("driver.request", return_value='{"task":1,"step":"调查","reason":"线索"}'),
                patch.object(driver, "read", return_value=state),
                patch.object(driver, "log"),
            ):
                self.assertEqual(driver.make_wiki_plan(state)["step"], "调查")
            self.assertEqual(driver.meter.calls, 1)
            self.assertEqual(driver.wiki_plan["task"], "案件")
            self.assertFalse(state["enabled"])
            with (
                patch("wikiplan.prepare", return_value=data),
                patch("driver.request", return_value='{"task":1,"step":"调查","reason":"线索"}'),
                patch.object(driver, "read", return_value=dict(state, loadEpoch=3)),
                patch.object(driver, "log"),
            ):
                with self.assertRaisesRegex(ValueError, "状态已变化"):
                    driver.make_wiki_plan(state)
