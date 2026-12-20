"""Create an isolated macOS game profile, with no local or Steam saves inherited."""

import json
import os
import subprocess
from pathlib import Path

DATA = Path("Library/Application Support/ZAUM Studio/Disco Elysium")
STEAM = Path("Library/Application Support/Steam/userdata")
MARKER = ".disco-agent-trial-v1"
POLICY = """(version 1)
(allow default)
(deny file-read* file-write* (subpath (param "ORIGINAL")) (subpath (param "STEAM")))
(deny file-write* (subpath (param "GAME")) (literal (param "PREFS")))
(deny network-outbound (remote ip "*:*"))"""


def profile(directory):
    """Only initialize a brand new directory, or reuse a previously marked test."""
    directory = Path(directory).absolute()
    real = Path.home().resolve()
    if any(
        directory.resolve() == p or p in directory.resolve().parents
        for p in (real / DATA, real / STEAM)
    ):
        raise ValueError("拒绝将正式游戏目录用作测试目录")
    if not directory.exists():
        directory.mkdir(mode=0o700, parents=True)
        (directory / MARKER).write_text("test only\n")
    root = directory.resolve(strict=True)
    if (
        not (root / MARKER).is_file()
        or directory.is_symlink()
        or root == real
        or root.stat().st_uid != os.getuid()
        or root.stat().st_mode & 0o077
    ):
        raise ValueError("请指定一个全新的私有测试目录")
    for f in [
        root / DATA / "SaveGames",
        root / DATA / "Settings",
        root / "Library/Preferences",
        root / "Library/Logs",
        root / "tmp",
    ]:
        if f.resolve() != f:
            raise ValueError("测试目录不允许符号链接")
        f.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def launch(
    root,
    game,
    library,
    session,
    auto,
    background=False,
    explore=False,
    panel_fd=None,
    *,
    start_enabled=False,
):
    root = profile(root)
    real = Path.home().resolve()
    saves = root / DATA / "SaveGames"
    original = (real / DATA / "SaveGames").resolve()
    steam = (real / STEAM).resolve()
    bundle = game.resolve(strict=True).parents[2]
    if bundle.name != "disco.app" or game.name != "Disco Elysium":
        raise ValueError("需要 macOS Steam 版 disco.app")
    for d in (original, steam, bundle):
        if d == root or d in root.parents or root in d.parents:
            raise ValueError("测试目录与受保护路径重叠")
    env = {
        k: os.environ[k]
        for k in ("LANG", "USER", "LOGNAME", "__CF_USER_TEXT_ENCODING")
        if k in os.environ
    }
    env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
    params = dict(
        ORIGINAL=original,
        STEAM=steam,
        GAME=bundle,
        PREFS=real / "Library/Preferences/com.zaumstudio.discoelysium.plist",
    )
    command = ["/usr/bin/sandbox-exec"]
    for k, v in params.items():
        command += ["-D", f"{k}={v}"]
    command += [
        "-p",
        POLICY,
        "/usr/bin/env",
        f"HOME={root}",
        f"CFFIXED_USER_HOME={root}",
        f"TMPDIR={root}/tmp/",
        "SteamAppId=632470",
        f"DE_SESSION={session}",
        f"DE_TRIAL_SAVES={saves}",
        f"DE_ORIGINAL={original}",
        f"DE_STEAM={steam}",
        f"DYLD_INSERT_LIBRARIES={library}",
    ]
    if panel_fd is not None:
        if not start_enabled:
            command.append("DE_PAUSED=1")
        command += [f"DE_PANEL_FD={panel_fd}", "DE_EXPLORE=1"]
    if explore:
        command += ["DE_EXPLORE=1"]
    if background:
        command += ["DE_TRIAL_BACKGROUND=1"]
    if auto:
        command += ["DE_AUTO=1"]
    command += [
        str(game),
        "-screen-fullscreen",
        "0",
        "-screen-width",
        "1152",
        "-screen-height",
        "720",
        "-noaudio",
        "-logFile",
        str(session / "Player.log"),
    ]
    with (session / "launcher.log").open("wb") as log:
        return subprocess.Popen(
            command,
            env=env,
            cwd=game.parent,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            pass_fds=() if panel_fd is None else (panel_fd,),
        )


def slots(root):
    return list((root / DATA / "SaveGames").glob("*.ntwtf.zip"))


def check_slot(path):
    import zipfile

    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise ValueError("测试存档 CRC 校验失败")
        names = archive.namelist()
        for ext in (
            ".ntwtf.lua",
            ".states.lua",
            ".1st.ntwtf.json",
            ".2nd.ntwtf.json",
            ".FOW.json",
        ):
            if sum(n.endswith(ext) for n in names) != 1:
                raise ValueError("测试存档结构不完整")

        def read(ext):
            return json.loads(archive.read(next(n for n in names if n.endswith(ext))))

        return read(".1st.ntwtf.json")["areaId"], read(".2nd.ntwtf.json")[
            "sunshineClockTimeHolder"
        ]["time"]


def control(driver, state, name):
    from driver import publish

    if driver.saves is None or driver.read() != state or (driver.folder / "action").exists():
        return False
    if name not in ("new", "select", "start", "tutorial", "intro", "save", "resume", "quit"):
        raise ValueError("未知测试指令")
    publish(driver.folder, dict(control=name, token=state["token"]))
    driver.log("trial", action=name)
    return True


def wait_state(driver, game, condition, timeout=150, stable=1.5):
    import time

    until = time.monotonic() + timeout
    last = None
    since = None
    while game.poll() is None:
        if time.monotonic() > until:
            raise TimeoutError("等待游戏状态超时，已停止自动操作")
        time.sleep(0.25)
        if not (driver.folder / "state").is_file():
            continue
        state = driver.read()
        if state["status"] == "submitted" or state.get("loading") or not state.get("active"):
            since = None
            continue
        if state.get("confirm"):
            raise RuntimeError("游戏需要玩家处理确认窗口")
        if state != last:
            last, since = state, None
        if condition(state):
            if since is None:
                since = time.monotonic()
            if time.monotonic() - since >= stable:
                return state
    raise RuntimeError(f"游戏进程已退出，退出码 {game.returncode}")


def bootstrap(driver, game, resume):
    def run(state, action):
        if not control(driver, state, action):
            raise RuntimeError("游戏状态已变化，取消测试指令")

    menu = wait_state(
        driver,
        game,
        lambda s: s.get("menu") and s.get("view") == "MainMenuView" and not s.get("running"),
    )
    if resume:
        run(menu, "resume")
        wait_state(driver, game, ready, timeout=220, stable=0.8)
        driver.log("resumed")
        return
    run(menu, "new")

    def selector(s):
        return s.get("archetypes") and s.get("view") == "ArchetypeSelectionView"

    state = wait_state(driver, game, selector)
    if not state["selected"]:
        run(state, "select")
        state = wait_state(driver, game, lambda s: selector(s) and s["selected"])
    run(state, "start")
    first = wait_state(
        driver,
        game,
        lambda s: s.get("running") or s.get("tutorial") or s["status"] == "dialogue",
        stable=0.25,
    )
    if first.get("tutorial"):
        run(first, "tutorial")


def ready(state):
    return (
        state.get("running")
        and state.get("view") == "ClearView"
        and state.get("canInvestigate", state.get("canMove"))
        and not state.get("moving")
        and state.get("canSave")
        and not state.get("confirm")
    )


def save(driver, game):
    import time

    state = wait_state(driver, game, ready, stable=2.5)
    if list(driver.saves.glob("AI-Trial*.ntwtf.zip")):
        raise RuntimeError("已有测试档，拒绝重复保存")
    next_token = state["token"]
    if not control(driver, state, "save"):
        raise RuntimeError("无法提交测试存档指令")
    until = time.monotonic() + 35
    while game.poll() is None and time.monotonic() < until:
        time.sleep(0.5)
        state = driver.read()
        files = list(driver.saves.glob("AI-Trial*.ntwtf.zip"))
        if len(files) == 1 and state.get("canSave") and state["token"] != next_token:
            area, clock = check_slot(files[0])
            driver.log("saved", area=area, day=clock["dayCounter"], minutes=clock["dayMinutes"])
            return files[0]
    raise TimeoutError("未能验证存档写入")


def close(driver, game):
    # Only the exact child process started by this launcher, never a pre-existing game.
    try:
        state = driver.read()
        if state.get("pid") == game.pid:
            control(driver, state, "quit")
        game.wait(timeout=30)
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired):
        if game.poll() is None:
            game.terminate()
            game.wait(timeout=15)
