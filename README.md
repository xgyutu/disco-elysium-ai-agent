# 极乐迪斯科 AI 对话助手

macOS Steam 版的实验性 Mod，针对 Unity 2020.3.12f1 和 IL2CPP 开发。仅依赖 Python 3.9+ 和 Xcode Command Line Tools。无需截图、OCR 或辅助功能权限。没有附带游戏资产、存档或模型密钥。

## 从这里开始

退出正在运行的游戏，打开 Steam，在项目目录执行以下命令。

```sh
python3 -m unittest -v
python3 agent.py
```

第一条运行离线测试。第二条编译原生模块并启动游戏，默认仅在终端显示状态，无 AI 请求。游戏进入前台并开始对话后，检查是否显示 speaker、line 和 options。按 Ctrl+C 停止助手，游戏继续运行。重新从 Steam 正常启动即可脱离 Mod。

**开发测试**默认通过 macOS sandbox-exec 限制此次游戏进程写入 SaveGames 和 Steam/userdata。保存可能报错，退出后进度可能丢失。保护不覆盖独立运行的 Steam 云同步或 Steam 重启出的进程。开发优先用离线测试，实机测试请用隔离账户和测试档。若系统不支持沙箱，启动器不会自动降级为普通模式。

**正式游玩**显式加上 `--play`，游戏可以正常存档。自动选择会改变剧情，也可能触发自动存档。建议先另存一份。以下示例会启动正式游玩，替换为自己选用的 Chat Completions 兼容接口和模型。

```sh
python3 agent.py --play --auto --limit 15 \
  --url 'https://your-provider.example/v1/chat/completions' \
  --model 'your-model' --goal '调查案件，先收集信息，谨慎应对风险'
```

密钥由终端隐藏输入，也可使用 DE_API_KEY。支持 DE_API_URL 和 DE_MODEL。仅本机回环地址可使用 HTTP。自动模式会将说话人、对白、可用选项和最近六次操作记录发给所选服务，可能产生费用。继续按钮在本地处理。模型返回 0 时等你接管。切到其他应用暂停操作，切回可恢复。次数上限统计操作请求，包含继续。

## 运行机制与验证范围

- bridge.mm 只随本次启动加载。主线程轮询 DialogueManager，读取当前字幕和 Sunshine 按钮组件，经 Unity Button.Press 调用可交互的选项。无修改游戏包或直接编辑存档的逻辑。
- agent.py 使用会话临时目录交换 JSON。状态变化会更换令牌，旧回复作废。模型只能选择数组序号。接口异常时停止，状态不变时不会重复点击。
- 已验证原生编译、只读加载返回 idle 和离线控制器测试。加入开发沙箱后仅用临时目录验证写保护。未在真实剧情验证组件绑定、自动选答及模型服务。版本不匹配时可能无选项或报错。暂不支持地图寻路、背包和战斗策略。
