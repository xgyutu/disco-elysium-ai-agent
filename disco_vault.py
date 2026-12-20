"""Opaque macOS credential. The native helper signs requests to one fixed endpoint."""

import json
import os
import stat
import subprocess
import tempfile
import urllib.error
from functools import lru_cache
from pathlib import Path

SAVED = object()
SUPPORT = Path.home() / "Library/Application Support/Disco AI"
TOOL = SUPPORT / "Keychain/disco-zhipu-v1"


class KeychainError(Exception):
    pass


def installed():
    try:
        return (
            not TOOL.is_symlink()
            and not TOOL.parent.is_symlink()
            and not SUPPORT.is_symlink()
            and TOOL.is_file()
            and TOOL.stat().st_uid == os.getuid()
            and not stat.S_IMODE(TOOL.stat().st_mode) & 0o022
            and os.access(TOOL, os.X_OK)
        )
    except OSError:
        return False


def install():
    # Keep the same signed executable across ordinary panel upgrades.
    if installed():
        return
    for folder in (SUPPORT, TOOL.parent):
        if folder.is_symlink():
            raise KeychainError("钥匙串目录异常")
        folder.mkdir(mode=0o700, exist_ok=True)
        if folder.stat().st_uid != os.getuid() or stat.S_IMODE(folder.stat().st_mode) & 0o022:
            raise KeychainError("钥匙串组件目录权限异常")
    src = Path(__file__).resolve().with_name("credential.mm")
    if not src.is_file() or TOOL.exists() or TOOL.is_symlink():
        raise KeychainError("需要重新安装钥匙串组件")
    with tempfile.TemporaryDirectory(dir=TOOL.parent) as temp:
        out = Path(temp) / TOOL.name
        subprocess.run(
            [
                "/usr/bin/clang++",
                "-std=c++17",
                "-O2",
                "-fobjc-arc",
                "-arch",
                "arm64",
                "-arch",
                "x86_64",
                "-framework",
                "Foundation",
                "-framework",
                "Security",
                str(src),
                "-o",
                str(out),
            ],
            check=True,
        )
        subprocess.run(
            [
                "/usr/bin/codesign",
                "--force",
                "--sign",
                "-",
                "--identifier",
                "com.xgyutu.disco-elysium-ai-agent.keychain",
                str(out),
            ],
            check=True,
            capture_output=True,
        )
        out.chmod(0o700)
        os.replace(out, TOOL)


@lru_cache(maxsize=1)
def command_prefix():
    if os.uname().machine == "x86_64":
        probe = subprocess.run(["/usr/bin/arch", "-arm64", "/usr/bin/true"], capture_output=True)
        if not probe.returncode:
            return ("/usr/bin/arch", "-arm64")
    return ()


def _call(action, content=b""):
    if not installed():
        raise KeychainError("未安装钥匙串组件")
    try:
        result = subprocess.run(
            [*command_prefix(), str(TOOL), action],
            input=content,
            capture_output=True,
            timeout=62 if action == "request" else 12,
            env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home())},
        )
    except (OSError, subprocess.TimeoutExpired):
        raise KeychainError("钥匙串组件不可用") from None
    if result.returncode == 2 and action == "check":
        return None
    if result.returncode == 6 and action == "request":
        raise urllib.error.URLError("智谱连接失败")
    if result.returncode != 0:
        raise KeychainError("钥匙串未授权或操作失败")
    return result.stdout


def available():
    if not installed():
        return False
    try:
        return _call("check") is not None
    except KeychainError:
        return False


def save(key, *, replace=False):
    if (
        not isinstance(key, str)
        or not 0 < len(key) <= 4096
        or any(not 33 <= ord(c) <= 126 for c in key)
    ):
        raise KeychainError("API Key 格式无效")
    if not installed():
        install()
    _call("save" if replace else "add", key.encode("ascii"))


def forget():
    _call("forget")


def complete(body):
    data = json.loads(_call("request", body))
    if "http_status" in data:
        raise urllib.error.HTTPError(
            "https://open.bigmodel.cn/api/paas/v4/chat/completions",
            int(data["http_status"]),
            "智谱接口错误",
            None,
            None,
        )
    return data
