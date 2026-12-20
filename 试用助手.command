#!/bin/zsh
set -e
cd -- "${0:A:h}"
umask 077
echo "隔离模式。请选择继续游戏，或新建测试角色。正式存档目录不可读写。"
echo "已存智谱密钥会自动填入。点左上角齿轮可设置密钥和调查目标。"
echo "点开启后，默认最多执行 10 次调查或换区。可在齿轮中调整或关闭。"
exec /usr/bin/python3 agent.py --trial-panel ../AI-Trial --explore 10
