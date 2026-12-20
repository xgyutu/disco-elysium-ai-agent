#!/bin/zsh
set -e
cd -- "${0:A:h}"
umask 077
echo "本次为正式游玩，使用游戏自己的存档。助手默认暂停。"
echo "已存智谱密钥会自动填入。首次配置请点齿轮，填入密钥并应用。"
echo "点开启后，默认最多自动调查 1 个附近物件。可在齿轮中调整或关闭。"
exec /usr/bin/python3 agent.py --play --panel --explore 1
