"""macOS Disco Elysium mod. Isolated trials and ordinary play are separate modes."""

import argparse
import getpass
import json
import math
import os
import socket
import subprocess
import tempfile
import time
import urllib.error
from datetime import datetime
from pathlib import Path

import disco_vault
import panel
import trial
from context import Notebook
from decisions import ZHIPU_MODEL, ZHIPU_URL, ReplyTruncated, check_url
from driver import Driver, playable
from memory import Checkpoints, Store
from usage import CNY_PER_USD

ROOT = Path(__file__).resolve().parent
GAME = Path.home() / (
    "Library/Application Support/Steam/steamapps/common/"
    "Disco Elysium/disco.app/Contents/MacOS/Disco Elysium"
)


def launch_command(game, play, library=None):
    command = [
        "/usr/bin/env",
        "DYLD_INSERT_LIBRARIES=" + str(library or ROOT / "bridge.dylib"),
        str(game),
    ]
    if play:
        return command
    saves = (Path.home() / trial.DATA / "SaveGames").resolve()
    steam = (Path.home() / trial.STEAM).resolve()
    profile = (
        "(version 1)(allow default)"
        '(deny file-write* (subpath (param "SAVES")) (subpath (param "STEAM")))'
    )
    return [
        "/usr/bin/sandbox-exec",
        "-D",
        f"SAVES={saves}",
        "-D",
        f"STEAM={steam}",
        "-p",
        profile,
    ] + command


def build_bridge(lib, *, universal=False):
    subprocess.run(
        [
            "/usr/bin/clang++",
            *(["-arch", "arm64", "-arch", "x86_64"] if universal else []),
            "-std=c++17",
            "-fobjc-arc",
            "-dynamiclib",
            "-framework",
            "AppKit",
            "bridge.mm",
            "-o",
            str(lib),
        ],
        cwd=ROOT,
        check=True,
    )


def launch(args, folder, panel_fd=None):
    lib = getattr(args, "steam_bridge", None)
    if lib is None:
        lib = folder / "bridge.dylib"
        build_bridge(lib)
    if args.profile:
        return trial.launch(
            args.profile,
            args.game,
            lib,
            folder,
            True,
            args.background,
            args.explore,
            panel_fd,
        )
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DE_", "ZHIPU_"))}
    if panel_fd is not None:
        env["DE_PANEL_FD"] = str(panel_fd)
        env["DE_PAUSED"] = "1"
        env["DE_EXPLORE"] = "1"
    if args.auto:
        env["DE_AUTO"] = "1"
    if args.explore:
        env["DE_EXPLORE"] = "1"
    env.update(DE_SESSION=str(folder), SteamAppId="632470")
    return subprocess.Popen(
        launch_command(args.game, args.play, lib) + getattr(args, "game_args", []),
        env=env,
        cwd=args.game.parent,
        start_new_session=not hasattr(args, "steam_bridge"),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        pass_fds=() if panel_fd is None else (panel_fd,),
    )


def pilot(args, driver, game):
    saved = None
    if args.profile:
        trial.bootstrap(driver, game, args.resume_trial is not None)
        if args.resume_trial:
            driver.book = Notebook.restore(args.slot)
            driver.log("memory", restored_entries=len(driver.book.cards))
            if not args.explore:
                return
    deadline = time.monotonic() + 180
    previous = None
    while game.poll() is None:
        time.sleep(0.25)
        if not (driver.folder / "state").is_file():
            if time.monotonic() > deadline:
                raise TimeoutError("没有收到游戏状态")
            continue
        state = driver.read()
        if not args.auto:
            if state != previous:
                print(json.dumps(state, ensure_ascii=False), flush=True)
                previous = state
            continue
        if args.profile and time.monotonic() > deadline:
            raise TimeoutError("测试实例长时间没有确认进展")
        panel.observe_task(driver, state)
        if state.get("advance") and not state.get("options"):
            if not driver.advance(state):
                raise RuntimeError("未能确认继续，请手动接管")
            continue
        if args.new_trial and not saved and trial.ready(state) and driver.stats["confirmed"]:
            saved = trial.save(driver, game)
            driver.book.save(saved)
            print("已验证测试档", saved, flush=True)
            continue
        if (
            args.profile
            and (args.resume_trial or saved)
            and driver.stats["explore"] >= args.explore
            and trial.ready(state)
        ):
            driver.log("trial_complete")
            return
        if driver.stats["submitted"] >= args.limit:
            driver.log("limit")
            if args.profile:
                raise RuntimeError("测试已达操作上限")
            return
        if not state.get("active", True):
            continue
        if state.get("resetMemory") and previous != "reset":
            driver.reset_memory()
            previous = "reset"
        if not state.get("resetMemory"):
            previous = None
        if playable(state) and state["token"] not in driver.used:
            if not driver.step(state):
                if args.profile:
                    raise RuntimeError("未确认本轮进展或需要玩家接管，测试已停止")
                return
            deadline = time.monotonic() + 150
        elif (
            state.get("nearby")
            and len(driver.explored) < args.explore
            and (not args.new_trial or saved)
        ):
            if not driver.explore(state):
                if args.profile:
                    raise RuntimeError("未能确认调查进度，测试已停止")
                return
            deadline = time.monotonic() + 150
    if args.profile:
        raise RuntimeError("测试实例意外退出")


def panel_loop(driver, game, sock):
    """Stay resident when paused or out of quota. The game gates clicks synchronously."""
    args = driver.args
    last_reset = False
    blocked = None
    changed = None
    while game.poll() is None:
        time.sleep(0.2)
        try:
            panel.receive(driver, sock)
        except (ConnectionResetError, BrokenPipeError, ConnectionRefusedError):
            # The game can close its end of the panel socket just before process exit.
            driver.log("panel_closed")
            return
        if driver.activity.poll():
            panel.update(driver, driver.phase)
        if not (driver.folder / "state").exists():
            continue
        state = driver.read()
        previous_objective = panel.objective(driver)
        previous_book = driver.book
        if driver.checkpoints:
            driver.checkpoints.observe(driver, state)
        if state.get("resetMemory") and not last_reset and not driver.checkpoints:
            driver.reset_memory()
        last_reset = bool(state.get("resetMemory"))
        panel.observe_task(driver, state)
        if driver.wiki_plan and (
            driver.wiki_plan_epoch != state.get("loadEpoch")
            or ("tasks" in state and driver.wiki_plan["task"] not in state["tasks"])
        ):
            driver.wiki_plan = None
            driver.wiki_plan_text = "任务状态已变化，请重新规划"
            panel.update(driver, driver.phase)
        if driver.wiki_plan_requested:
            driver.wiki_plan_requested = False
            driver.wiki_plan = None
            driver.wiki_plan_text = "正在结合任务和 Wiki 规划"
            panel.update(driver, "规划中", action="读取任务状态和离线资料", timer=True)
            try:
                driver.make_wiki_plan(state)
            except (ValueError, KeyError, TypeError, IndexError) as err:
                driver.wiki_plan_text = str(err)[:100] or "规划回复无效，请重试"
            except urllib.error.HTTPError as err:
                driver.wiki_plan_text = f"接口 {err.code}，规划未完成"
            except (TimeoutError, urllib.error.URLError, disco_vault.KeychainError):
                driver.wiki_plan_text = "连接或密钥不可用，规划未完成"
            except RuntimeError:
                driver.wiki_plan_text = "已达请求或费用上限"
            panel.update(driver, "待命", action=driver.wiki_plan_text)
            continue
        epoch = state.get("epoch", 0)
        phase = panel.phase_for(
            state,
            args.explore - driver.stats["explore"],
            explored=driver.stats["explore"] if args.explore else 0,
            has_target=bool(driver.targets(state)),
            has_frontier=bool(driver.frontiers(state)),
        )
        phase = driver.waiting_phase(state, phase)
        if not state.get("enabled") and blocked is not None and epoch == blocked + 1:
            continue
        if blocked != epoch and (
            epoch != changed
            or phase != driver.phase
            or driver.book is not previous_book
            or panel.objective(driver) != previous_objective
        ):
            changed = epoch
            panel.update(
                driver,
                phase,
                False,
                timer=phase
                in (
                    "初始化",
                    "等点击",
                    "等移动",
                    "读档中",
                    "等选项",
                    "移动中",
                    "等操作",
                ),
            )
        if (
            not state.get("active")
            or not state.get("enabled")
            or blocked == epoch
            or state.get("loadingSave")
            or state.get("confirm")
            or state.get("loadUnknown")
        ):
            continue

        def suspend(label):
            nonlocal blocked
            blocked = epoch
            driver.destination = driver.travel_goal = ""
            driver.log("suspend", reason=label)
            panel.update(driver, label, True)

        if not driver.key:
            suspend("待配置")
            continue
        if driver.stats["submitted"] >= args.limit:
            suspend("操作上限")
            continue
        try:
            if driver.train(state):
                continue
            if phase == "收集中":
                if not driver.collect(state):
                    driver.wait_for_change(state, "等物品变化")
            elif phase == "等点击":
                if not driver.advance(state):
                    driver.wait_for_change(state, "等点击确认")
            elif phase == "选答中" and playable(state) and state["token"] not in driver.used:
                if not driver.step(state):
                    driver.wait_for_change(state, "等对白变化")
            elif phase == "调查中":
                if not driver.explore(state):
                    driver.wait_for_change(state, "等路线变化")
            elif phase == "探索中":
                if not driver.scout(state):
                    driver.wait_for_change(state, "等探索路线")
        except disco_vault.KeychainError:
            suspend("钥匙串")
        except urllib.error.HTTPError as err:
            if err.code in (408, 409, 425, 429) or 500 <= err.code < 600:
                driver.wait_for_change(state, f"接口 {err.code}")
            else:
                suspend(f"接口 {err.code}")
        except ReplyTruncated:
            driver.wait_for_change(state, "回复截断", retry_after=5)
        except (ValueError, KeyError, TypeError, IndexError) as err:
            driver.log("invalid_reply", kind=type(err).__name__)
            driver.wait_for_change(state, "回复异常", retry_after=5)
        except (TimeoutError, urllib.error.URLError):
            driver.wait_for_change(state, "连接失败")
        except RuntimeError as err:
            if "上限" in str(err) or "停止线" in str(err):
                suspend("已达上限")
            else:
                raise


def panel_key(args, key):
    if (
        not key
        and args.panel
        and args.url == ZHIPU_URL
        and args.model == ZHIPU_MODEL
        and disco_vault.available()
    ):
        return disco_vault.SAVED
    return key


def run(args, key, folder):
    key = panel_key(args, key)
    saves = args.profile / trial.DATA / "SaveGames" if args.profile else None
    driver = Driver(args, key, folder, None, saves)
    if args.panel:
        if args.profile or args.play:
            target = saves or Path.home() / trial.DATA / "SaveGames"
            location = (
                target.parent / "AssistantMemory"
                if args.profile
                else Path.home() / "Library/Application Support/Disco AI/AssistantMemory"
            )
            driver.checkpoints = Checkpoints(target, Store(location))
        if args.play and hasattr(args, "steam_bridge"):
            driver.preferences = args.steam_bridge.parent.parent / "preferences.json"
            try:
                config = json.loads(driver.preferences.read_bytes())
                if isinstance(config, dict):
                    config.setdefault("leveling", False)
                if panel.valid(config, driver.original):
                    panel.apply(driver, config)
                    driver.original = config
            except (OSError, ValueError):
                pass
        panel.write(
            folder,
            "config",
            dict(
                settings=driver.original,
                url=args.url,
                hasKey=bool(key),
                stored=key is disco_vault.SAVED,
            ),
        )
        panel.update(driver, "已暂停")
        sock, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        sock.setblocking(False)
        with child:
            game = launch(args, folder, child.fileno())
    else:
        game = launch(args, folder)
    driver.pid = game.pid
    args.started_game = game
    try:
        if args.panel:
            with sock:
                panel_loop(driver, game, sock)
            if driver.checkpoints:
                driver.checkpoints.finish(driver)
            return
        print(
            "测试模式 · Ctrl+C 停止本次测试" if args.profile else "Ctrl+C 停止助手，游戏保持运行",
            flush=True,
        )
        pilot(args, driver, game)
    finally:
        if args.profile and not args.panel and game.poll() is None:
            trial.close(driver, game)
        if args.auto:
            driver.meter.write(driver.stats)
            driver.log("summary", **driver.meter.summary(), steps=dict(driver.stats))


def parse(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--play", action="store_true", help="正常游玩，允许游戏读写正式存档")
    mode.add_argument("--trial-panel", type=Path, metavar="DIR", help="用独立存档打开手动面板")
    mode.add_argument("--new-trial", type=Path, metavar="DIR", help="新建独立测试档")
    mode.add_argument("--resume-trial", type=Path, metavar="DIR", help="读取单个独立测试档")
    parser.add_argument("--background", action="store_true", help="仅限隔离测试，允许后台操作")
    parser.add_argument("--auto", action="store_true")
    parser.add_argument(
        "--panel", action="store_true", help="游戏内面板，启动后暂停，配置智谱 API"
    )
    parser.add_argument("--ask-single", action="store_true", help="唯一普通选项也询问模型")
    parser.add_argument("--zhipu", action="store_true", help="使用智谱 glm-5.3-flash")
    parser.add_argument("--url", default=os.getenv("DE_API_URL"))
    parser.add_argument("--model", default=os.getenv("DE_MODEL"))
    parser.add_argument(
        "--goal",
        default="结合当前可见任务和已知线索推进案件。若仍在开场则先醒来。调查完及时结束对话，避免伤害和重复。",
    )
    parser.add_argument("--game", type=Path, default=GAME)
    parser.add_argument("--limit", type=int, default=30, help="总操作上限，包括继续")
    parser.add_argument(
        "--explore", type=int, default=0, metavar="N", help="最多执行 N 次调查或换区"
    )
    parser.add_argument("--effort", choices=("low", "high", "max"), default="high")
    parser.add_argument("--max-requests", type=int, default=15)
    parser.add_argument(
        "--budget-usd", type=float, help="每次请求前检查累计估算费用，智谱默认 0.01"
    )
    parser.add_argument("--cny-per-usd", type=float, default=CNY_PER_USD)
    parser.add_argument("--report", type=Path, help="新建本地用量 JSON 文件")
    args = parser.parse_args(argv)
    args.profile = args.new_trial or args.resume_trial or args.trial_panel
    if args.trial_panel:
        args.panel = True
    if args.panel:
        if args.profile and not args.trial_panel:
            parser.error("测试面板请使用 --trial-panel")
        if args.background:
            parser.error("手动面板不支持后台操作")
        args.zhipu = True
    if args.zhipu:
        args.url, args.model, args.auto = ZHIPU_URL, ZHIPU_MODEL, True
        if args.budget_usd is None:
            args.budget_usd = 0.01
    if not args.game.is_file() or args.game.name != "Disco Elysium":
        parser.error("未找到游戏，请用 --game 指定可执行文件")
    args.game = args.game.resolve()
    if args.background and not args.profile:
        parser.error("后台操作仅允许在独立测试档执行")
    if args.explore < 0 or args.limit < 1 or args.max_requests < 1:
        parser.error("操作次数设置无效")
    if not args.auto and (args.new_trial or args.explore):
        parser.error("自动执行需要 --zhipu 或 --auto")
    if args.panel and (
        args.limit > 300 or args.max_requests > 100 or args.explore > 10 or args.budget_usd > 2
    ):
        parser.error("面板支持 300 步、100 次、10 个目标和 2 美元以内")
    if args.auto:
        if not args.url or not args.model:
            parser.error("请提供 --url 和 --model，或选择 --zhipu")
        check_url(args.url)
        if not args.report:
            args.report = Path("usage-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".json")
        if (
            args.report.exists()
            or args.report.suffix != ".json"
            or not args.report.parent.is_dir()
        ):
            parser.error("请指定全新的 JSON 用量报告路径")
        if not math.isfinite(args.cny_per_usd) or args.cny_per_usd <= 0:
            parser.error("汇率无效")
    if args.profile:
        if args.new_trial and args.profile.exists():
            parser.error("新测试必须使用尚不存在的目录")
        if args.resume_trial and not args.profile.is_dir():
            parser.error("待恢复的测试目录不存在")
        args.profile = trial.profile(args.profile)
        if args.resume_trial:
            files = trial.slots(args.profile)
            if (
                len(files) != 1
                or files[0].is_symlink()
                or not files[0].name.startswith("AI-Trial(")
            ):
                parser.error("仅接受恰好含一个 AI-Trial 存档的独立目录")
            args.slot = files[0]
            trial.check_slot(args.slot)
    return args


def main():
    args = parse()
    if args.play:
        print("正式游玩，游戏可以覆盖存档")
    elif args.profile:
        print("隔离测试目录", args.profile)
    else:
        print("开发模式，限制游戏进程写入存档")
    key = ""
    if args.auto:
        print("本地用量报告", args.report)
        if args.panel:
            key = os.getenv("ZHIPU_API_KEY", "")
        elif args.zhipu:
            key = os.getenv("ZHIPU_API_KEY") or getpass.getpass("Zhipu API key: ")
            if not key:
                raise SystemExit("缺少智谱 API Key")
        else:
            key = os.getenv("DE_API_KEY") or getpass.getpass("API key: ")
    with tempfile.TemporaryDirectory(prefix="disco-agent-") as folder:
        run(args, key, Path(folder))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("助手已停止")
    except urllib.error.HTTPError as error:
        raise SystemExit(f"模型服务返回 HTTP {error.code}，停止操作") from None
    except (RuntimeError, TimeoutError) as error:
        raise SystemExit(str(error)) from None
    except Exception as error:
        raise SystemExit(f"助手已停止，检查配置和返回值 ({type(error).__name__})") from None
