import json
import socket
import tempfile
import unittest
from pathlib import Path

import panel
from driver import Driver
from test_session import options


class WikiPanelTest(unittest.TestCase):
    def test_plan_command_and_display(self):
        with tempfile.TemporaryDirectory() as td:
            driver = Driver(options(), "test-key", Path(td), None)
            left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
            with left, right:
                right.send(b'{"command":"wiki_plan"}')
                panel.receive(driver, left)
                self.assertEqual(right.recv(80), b"plan")
            self.assertTrue(driver.wiki_plan_requested)
            driver.wiki_plan_text = "先找相关人物"
            panel.update(driver, "已暂停")
            self.assertEqual(
                json.loads((Path(td) / "hud").read_text())["wikiPlan"], "先找相关人物"
            )


if __name__ == "__main__":
    unittest.main()
