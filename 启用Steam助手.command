#!/bin/zsh
set -e
cd -- "${0:A:h}"
umask 077
echo "请先退出 Steam 和游戏。只为《极乐迪斯科》设置启动入口。"
exec /usr/bin/python3 -Es steam_setup.py install
