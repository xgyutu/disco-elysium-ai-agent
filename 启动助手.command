#!/bin/zsh
set -e
cd -- "${0:A:h}"
umask 077
echo "本次为正式游玩，使用游戏自己的存档。助手默认暂停。"
echo "点游戏左上角的齿轮，填写智谱密钥并应用，然后点开启。"
exec /usr/bin/python3 agent.py --play --panel
