#!/usr/bin/python3 -I
"""Per-game Steam launch entry. No daemon, terminal window or game bundle changes."""

import contextlib
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SUPPORT = ROOT.parent
GAME = Path.home() / (
    "Library/Application Support/Steam/steamapps/common/"
    "Disco Elysium/disco.app/Contents/MacOS/Disco Elysium"
)


def prefer_native():
    """Some Intel Steam clients start universal executables in Rosetta."""
    if os.uname().machine != "x86_64" or os.environ.get("DE_NATIVE_ATTEMPT"):
        return
    arch = "/usr/bin/arch"
    try:
        if subprocess.run([arch, "-arm64", "/usr/bin/true"], capture_output=True).returncode:
            return
        # The /usr/bin/python3 developer-tools shim can reselect the Intel slice.
        # Launch the resolved interpreter and retain Steam's original arguments.
        os.execve(
            arch,
            [arch, "-arm64", sys.executable, "-I", str(Path(__file__).resolve()), *sys.argv[1:]],
            dict(os.environ, DE_NATIVE_ATTEMPT="1"),
        )
    except OSError:
        return


def game_arguments(argv, game):
    """Steam on macOS can provide the bundle path or its inner executable."""
    bundle = game.parents[2]
    # Some clients include literal single quotes, or split a path at spaces.
    for i in range(1, min(len(argv), 24) + 1):
        prefix = " ".join(argv[:i]).strip()
        if len(prefix) >= 2 and prefix[0] == prefix[-1] and prefix[0] in ("'", '"'):
            prefix = prefix[1:-1]
        try:
            p = Path(prefix).resolve()
        except (OSError, ValueError, RuntimeError):
            continue
        if p in (game, bundle):
            return list(argv[i:]), "bundle" if p == bundle else "binary"
    # No arbitrary command, shell evaluation, or argument forwarded to the assistant.
    if not argv or all(a.startswith("-psn_") for a in argv):
        return list(argv), "direct"
    if argv[0].startswith("-"):
        return list(argv), "flags"
    return [], "unrecognized"


def status(stage, isolated, **extra):
    try:
        note = dict(
            time=datetime.now().isoformat(timespec="seconds"),
            stage=stage,
            isolated=isolated,
            **extra,
        )
        with tempfile.NamedTemporaryFile("w", dir=SUPPORT, delete=False) as f:
            json.dump(note, f)
        os.replace(f.name, SUPPORT / "steam-status.json")
    except OSError:
        pass


def main(argv):
    os.umask(0o077)
    # This optional mode is only used for isolated integration tests.
    isolated = os.path.lexists(SUPPORT / "steam-isolated")
    status("starting", isolated)
    args = None
    game = GAME.resolve()
    extra, form = game_arguments(argv, game)
    try:
        if (
            not game.is_file()
            or game.name != "Disco Elysium"
            or game.parents[2].name != "disco.app"
        ):
            raise RuntimeError("missing game")
        lib = ROOT / "bridge.dylib"
        if not lib.is_file() or lib.is_symlink() or lib.stat().st_size < 1000:
            raise RuntimeError("missing bridge")
        sys.path.insert(0, str(ROOT))
        import agent

        reports = SUPPORT / "Usage"
        reports.mkdir(mode=0o700, exist_ok=True)
        file = reports / ("usage-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".json")
        mode = (
            ["--trial-panel", str(SUPPORT / "SteamTestProfile")]
            if isolated
            else ["--play", "--panel"]
        )
        args = agent.parse(mode + ["--game", str(game), "--explore", "10", "--report", str(file)])
        args.game_args = extra
        args.steam_bridge = lib
        key = "" if isolated else os.getenv("ZHIPU_API_KEY", "")
        status("launching", isolated, form=form, architecture=os.uname().machine)
        with (
            tempfile.TemporaryDirectory(prefix="session-", dir=SUPPORT) as td,
            open(os.devnull, "w") as sink,
        ):
            with contextlib.redirect_stdout(sink):
                agent.run(args, key, Path(td))
        code = args.started_game.wait()
        status("closed", isolated, form=form, architecture=os.uname().machine, code=code)
        return code
    except (Exception, SystemExit) as error:
        # Never start a second copy if the controller failed during an existing game.
        running = getattr(args, "started_game", None)
        status(
            "controller_error" if running else "startup_error",
            isolated,
            form=form,
            issue=type(error).__name__,
        )
        if running is not None:
            return running.wait()
        if isolated or not game.is_file():
            return 1
        # Only the known Steam installation can be used as a fallback.
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("DE_", "ZHIPU_"))}
        os.chdir(game.parent)
        os.execve(str(game), [str(game), *extra], clean)


if __name__ == "__main__":
    prefer_native()
    raise SystemExit(main(sys.argv[1:]))
