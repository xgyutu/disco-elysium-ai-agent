#!/bin/zsh
set -e
cd -- "${0:A:h}"
umask 077
echo "隔离模式。请选择继续游戏，或新建测试角色。正式存档目录不可读写。"
echo "点游戏窗口左上角的齿轮配置密钥和调查目标。"
exec /usr/bin/python3 agent.py --trial-panel ../AI-Trial --explore 1
