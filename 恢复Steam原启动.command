#!/bin/zsh
set -e
cd -- "${0:A:h}"
umask 077
echo "请先退出 Steam 和游戏。只移除这款游戏的助手启动选项，保留本地记忆和用量。"
exec /usr/bin/python3 -Es steam_setup.py remove
