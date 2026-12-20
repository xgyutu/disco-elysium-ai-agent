"""Install a private Steam launch entry and edit only Disco Elysium's LaunchOptions."""

import argparse
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

import agent
import disco_vault

SUPPORT = Path.home() / "Library/Application Support/Disco AI"
STEAM = Path.home() / "Library/Application Support/Steam"
APP = ("userlocalconfigstore", "software", "valve", "steam", "apps", "632470")
FILES = (
    "agent.py",
    "panel.py",
    "context.py",
    "decisions.py",
    "usage.py",
    "driver.py",
    "routes.py",
    "planner.py",
    "reference.py",
    "wikiplan.py",
    "memory.py",
    "trial.py",
    "steam_entry.py",
    "disco_vault.py",
)
TOKEN = re.compile(r'\s+|//[^\n]*|"(?:[^"\\]|\\.)*"|[{}]')


def region(data):
    """Find the exact app and value spans without reserializing other VDF content."""
    path = []
    pending = None
    at = 0
    found = []
    while at < len(data):
        m = TOKEN.match(data, at)
        if not m:
            raise ValueError("无法识别 Steam 配置格式")
        token = m[0]
        at = m.end()
        if token.isspace() or token.startswith("//"):
            continue
        if token == "{":
            if not pending:
                raise ValueError("Steam 配置缺少字段")
            path.append(pending[0])
            pending = None
            if tuple(path) == APP:
                found.append([at, None])
        elif token == "}":
            if pending or not path:
                raise ValueError("Steam 配置层级不完整")
            path.pop()
        elif pending is None:
            pending = (token[1:-1].lower(), m.start())
        else:
            if tuple(path) == APP and pending[0] == "launchoptions":
                if found[-1][1] is not None:
                    raise ValueError("同一游戏有多个启动选项，未修改")
                found[-1][1] = (pending[1], m.start(), at)
            pending = None
    if pending or path or len(found) != 1:
        raise ValueError("未能唯一识别本机的极乐迪斯科配置")
    return found[0]


def quote(value):
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def option(support=SUPPORT):
    p = str(support / "Steam" / "launch")
    if any(c in p for c in ('"', "%", "\r", "\n")):
        raise ValueError("不支持的安装路径")
    return '"' + p + '" %command%'


def rewrite(text, cmd, remove=False, keep_empty=False):
    start, area = region(text)
    if area:
        key, value, end = area
        raw = text[value:end]
        if raw not in (quote(""), quote(cmd)):
            raise ValueError("游戏已有其他启动设置，已保留原值")
        if not remove:
            return text[:value] + quote(cmd) + text[end:]
        if raw == quote(""):
            return text
        if keep_empty:
            return text[:value] + quote("") + text[end:]
        a = text.rfind("\n", 0, key) + 1
        z = text.find("\n", end)
        if z < 0 or text[a:key].strip() or text[end:z].strip():
            raise ValueError("启动项所在行格式未知")
        return text[:a] + text[z + 1 :]
    if remove:
        return text
    prefix = text[text.rfind("\n", 0, start) + 1 : start - 1]
    if prefix.strip():
        raise ValueError("Steam 配置缩进未知")
    nl = "\r\n" if text[start:].startswith("\r\n") else "\n"
    return text[:start] + nl + prefix + '\t"LaunchOptions"\t\t' + quote(cmd) + text[start:]


def entry(steam=STEAM):
    candidates = []
    for fp in steam.glob("userdata/*/config/localconfig.vdf"):
        if not fp.is_file() or fp.is_symlink() or not fp.parent.parent.name.isdigit():
            continue
        data = fp.read_bytes()
        if b'"632470"' not in data:
            continue
        area = region(data.decode("utf-8-sig"))
        candidates.append((fp, data, area))
    if len(candidates) != 1:
        raise ValueError("需要恰好一个已玩过极乐迪斯科的 Steam 用户配置")
    return candidates[0]


def atomic(path, data, mode=0o600, original=None):
    if path.is_symlink():
        raise ValueError("拒绝修改链接文件")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            tmp = Path(out.name)
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
        if original is not None and path.read_bytes() != original:
            raise RuntimeError("Steam 配置已变化，取消写入")
        os.replace(tmp, path)
    finally:
        if tmp and tmp.exists():
            tmp.unlink()


def install_files(support=SUPPORT):
    if not agent.GAME.is_file():
        raise ValueError("没有找到默认 Steam 目录中的 macOS 游戏")
    folder = support / "Steam"
    for part in (support, folder):
        if part.is_symlink():
            raise ValueError("安装目录不能是链接")
        part.mkdir(mode=0o700, exist_ok=True)
        if part.stat().st_uid != os.getuid() or stat.S_IMODE(part.stat().st_mode) & 0o022:
            raise ValueError("安装目录权限不安全")
    disco_vault.install()
    with tempfile.TemporaryDirectory(prefix="compile-", dir=folder) as td:
        lib = Path(td) / "bridge.dylib"
        agent.build_bridge(lib, universal=True)
        for fn in FILES:
            src = agent.ROOT / fn
            target = folder / ("launch" if fn == "steam_entry.py" else fn)
            atomic(target, src.read_bytes(), 0o700 if fn == "steam_entry.py" else 0o600)
        atomic(folder / "bridge.dylib", lib.read_bytes(), 0o700)


def require_closed():
    for name in ("steam_osx", "Disco Elysium"):
        code = subprocess.run(["/usr/bin/pgrep", "-x", name], capture_output=True).returncode
        if code != 1:
            raise RuntimeError("请先从菜单退出 Steam 和游戏，防止配置被覆盖")


def change(remove=False, steam=STEAM, support=SUPPORT):
    require_closed()
    fp, data, (_, span) = entry(steam)
    text = data.decode("utf-8-sig")
    previous = support / "previous-option.json"
    cmd = option(support)
    empty = False
    if previous.exists():
        empty = json.loads(previous.read_bytes())["empty"]
    updated = rewrite(text, cmd, remove, empty)
    if updated == text:
        return
    if not remove:
        if not (support / "Steam/launch").is_file():
            raise RuntimeError("助手组件尚未安装")
        # Existing non-empty options were refused above. Keep no account data.
        empty = span is not None
        atomic(previous, json.dumps(dict(empty=empty)).encode())
        if rewrite(updated, cmd, True, empty) != text:
            raise ValueError("配置还原检查失败")
    encoded = (b"\xef\xbb\xbf" if data.startswith(b"\xef\xbb\xbf") else b"") + updated.encode()
    require_closed()
    atomic(fp, encoded, stat.S_IMODE(fp.stat().st_mode), data)
    if fp.read_bytes() != encoded:
        raise RuntimeError("Steam 配置写入后校验失败")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "remove", "status", "prepare", "enable"))
    action = parser.parse_args().action
    if action == "status":
        _, data, (_, span) = entry()
        text = data.decode("utf-8-sig")
        current = text[span[1] : span[2]] if span else '""'
        print(
            "已连接"
            if current == quote(option())
            else ("未连接" if current == '""' else "已有其他启动选项")
        )
        return
    if action in ("prepare", "install"):
        if action == "install":
            require_closed()
        install_files()
        if action == "prepare":
            print("启动组件已安装")
            return
    change(action == "remove")
    print(
        "已恢复 Steam 原启动方式" if action == "remove" else "已启用从 Steam 打开助手，启动时暂停"
    )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc)) from None
