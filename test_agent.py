import json
import tempfile
import unittest
from pathlib import Path

import agent
import decisions
import driver

state = dict(
    token="A",
    speaker="NPC",
    line="去哪？",
    options=[
        {"id": -42, "text": "港口", "continue": False},
        {"id": 65, "text": "旅馆", "continue": False},
    ],
)


class TestAgent(unittest.TestCase):
    def test_mapping(self):
        def ask(data):
            self.assertEqual(data["choices"], ["港口", "旅馆"])
            self.assertNotIn("token", data)
            return '{"choice":1}'

        self.assertEqual(decisions.choose(state, ask), -42)

    def test_manual(self):
        self.assertIsNone(decisions.choose(state, lambda _: '{"choice":0}'))

    def test_bad_data(self):
        for v in [True, -1, 3, 1.0, "1", None]:
            with self.assertRaises(ValueError):
                decisions.choose(state, lambda _: json.dumps(dict(choice=v)))

    def test_continue_without_network(self):
        self.assertEqual(decisions.choose({"options": [{"id": 10, "continue": True}]}, None), 10)
        self.assertIsNone(decisions.choose({"options": []}, None))

    def test_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "state").write_text(json.dumps(state))
            self.assertFalse(driver.submit(folder, dict(state, token="B"), 65))
            self.assertFalse((folder / "action").exists())
            self.assertTrue(driver.submit(folder, state, 65))
            self.assertEqual(json.loads((folder / "action").read_text()), dict(token="A", id=65))

    def test_url(self):
        decisions.check_url("http://127.0.0.1:11434/v1/chat/completions")
        with self.assertRaises(ValueError):
            decisions.check_url("http://example.com")

    def test_save_protection(self):
        test = agent.launch_command(agent.GAME, False)
        self.assertEqual(test[0], "/usr/bin/sandbox-exec")
        self.assertTrue(any(p.endswith("/SaveGames") for p in test))
        self.assertTrue(any(p.endswith("/Steam/userdata") for p in test))
        self.assertEqual(agent.launch_command(agent.GAME, True)[0], "/usr/bin/env")
