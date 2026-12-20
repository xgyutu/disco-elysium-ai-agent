import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from steam_entry import game_arguments
from steam_setup import change, option, quote, region, rewrite

VDF = """"UserLocalConfigStore"
{
    "Software"
    {
        "Valve"
        {
            "Steam"
            {
                "apps"
                {
                    "632470"
                    {
                        "LastPlayed"        "123"
                        "cloud"
                        {
                            "state"        "synchronized"
                        }
                    }
                    "999"
                    {
                        "LaunchOptions"        "-keep"
                    }
                }
            }
        }
    }
}
"""


class SteamTests(unittest.TestCase):
    def test_forward_steam_bundle_and_executable(self):
        game = Path("/Games/Disco Elysium/disco.app/Contents/MacOS/Disco Elysium").resolve()
        bundle = str(game.parents[2])
        for cmd, kind in (
            ([bundle], "bundle"),
            (["'" + bundle + "'"], "bundle"),
            (str(game).split(" "), "binary"),
            ([str(game)], "binary"),
        ):
            self.assertEqual(
                game_arguments(cmd + ["-windowed", "-foo bar"], game),
                (["-windowed", "-foo bar"], kind),
            )
        self.assertEqual(game_arguments(["/bin/sh", "-c", "other"], game), ([], "unrecognized"))
        self.assertEqual(game_arguments([], game), ([], "direct"))

    def test_edit_only_our_game_and_roundtrip(self):
        cmd = option(Path("/Application Support/Disco AI"))
        for original in (VDF, VDF.replace("\n", "\r\n"), VDF.replace("Valve", "vAlVe")):
            after = rewrite(original, cmd)
            self.assertEqual(rewrite(after, cmd), after)
            self.assertIn('"LaunchOptions"        "-keep"', after)
            self.assertEqual(rewrite(after, cmd, True), original)
            _, (_, start, end) = region(after)
            self.assertEqual(after[start:end], quote(cmd))

    def test_existing_flags_preserved(self):
        original = VDF.replace('"LastPlayed"        "123"', '"LaunchOptions"        "-windowed"')
        for removing in (True, False):
            with self.assertRaises(ValueError):
                rewrite(original, option(), removing)

    def test_no_ambiguous_target(self):
        for modified in (
            VDF.replace("632470", "20"),
            VDF.replace("999", "632470"),
            VDF[:-2],
            VDF.replace('"apps"', '"unrelated"'),
        ):
            with self.assertRaises(ValueError):
                region(modified)

    def test_existing_empty_field_restores_exactly(self):
        original = VDF.replace('"LastPlayed"        "123"', '"LaunchOptions"        ""')
        self.assertEqual(rewrite(rewrite(original, option()), option(), True, True), original)

    @patch("steam_setup.require_closed")
    def test_on_disk_private_fixture(self, check):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            support = base / "Disco AI"
            (support / "Steam").mkdir(parents=True)
            (support / "Steam/launch").touch()
            cfg = base / "userdata/1234/config/localconfig.vdf"
            cfg.parent.mkdir(parents=True)
            original = b"\xef\xbb\xbf" + VDF.encode()
            cfg.write_bytes(original)
            cfg.chmod(0o600)
            change(False, base, support)
            self.assertEqual(cfg.stat().st_mode & 0o777, 0o600)
            self.assertTrue(cfg.read_bytes().startswith(b"\xef\xbb\xbf"))
            self.assertEqual(
                json.loads((support / "previous-option.json").read_bytes()), {"empty": False}
            )
            change(True, base, support)
            self.assertEqual(cfg.read_bytes(), original)
            self.assertGreaterEqual(check.call_count, 4)

    @patch("steam_setup.require_closed", side_effect=RuntimeError)
    def test_never_writes_if_steam_is_running(self, check):
        with self.assertRaises(RuntimeError):
            change(False, Path("/no-such-profile"), Path("/no-such-install"))
        check.assert_called_once()

    def test_translated_steam_uses_native_python_once(self):
        import sys
        from types import SimpleNamespace

        import steam_entry
        from disco_vault import command_prefix

        command_prefix.cache_clear()
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("os.uname", return_value=SimpleNamespace(machine="x86_64")),
            patch("subprocess.run", return_value=SimpleNamespace(returncode=0)),
            patch("os.execve") as launch,
        ):
            with patch.object(sys, "argv", ["launch", "/Game/disco.app", "-fullscreen"]):
                steam_entry.prefer_native()
            exe, command, env = launch.call_args.args
            self.assertEqual(exe, "/usr/bin/arch")
            self.assertEqual(command[1:4], ["-arm64", sys.executable, "-I"])
            self.assertEqual(command[-2:], ["/Game/disco.app", "-fullscreen"])
            self.assertEqual(command_prefix(), ("/usr/bin/arch", "-arm64"))
            with patch.dict("os.environ", env):
                steam_entry.prefer_native()
            launch.assert_called_once()
        command_prefix.cache_clear()

    def test_intel_mac_does_not_attempt_translation(self):
        from types import SimpleNamespace

        import steam_entry

        with (
            patch("os.uname", return_value=SimpleNamespace(machine="x86_64")),
            patch("subprocess.run", return_value=SimpleNamespace(returncode=1)),
            patch("os.execve") as launch,
        ):
            steam_entry.prefer_native()
            launch.assert_not_called()
