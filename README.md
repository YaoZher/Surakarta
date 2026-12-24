# 苏拉卡尔塔棋 · Surakarta

**Windows 双击 `run_game.bat`，点击「开始」即可下棋。** 默认人执黑先行，本地 AI 执红。支持同机双人、AI 自对弈、局域网和在线房间。

本地 AI 默认使用 **NNUE 四代强化版**，基础深度 12 层，每手预算 10 秒，启用动态搜索、残局自动加深、开局库和四子残局库。模型随游戏提供，可离线对局。右侧实时显示黑胜、和棋、红胜概率。

四代强化版用实战败局微调 64 维估值网络，原生引擎另用走法预测网络安排搜索顺序。在[与三代的 384 局换色对战](engine/README.md)中，四代强化版 171 胜、60 和、153 负，得分率 52.34%。95% 区间为 49.87% 至 54.95%，仍包含均势的 50%。

## 启动

需要 Python 3.10 或以上，推荐 3.12。Windows 启动脚本优先使用项目的 `.venv`。若缺少依赖，确认后脚本会在项目内创建虚拟环境并安装 [requirements.txt](requirements.txt)。

<details>
<summary>从源码安装，适用于 Windows、Linux 和 macOS</summary>

```sh
git clone -b feature/enhanced-engine --single-branch https://github.com/YaoZher/Surakarta.git
cd Surakarta
python -m venv .venv
```

Windows PowerShell

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\run_game.bat
```

Linux 和 macOS

```sh
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -B main.py
```

请从项目根目录启动，以便加载棋盘字体。手动运行 `python -B main.py` 和启动脚本使用同一套四代强化版设置。

</details>

## 对局

| 操作 | 用法 |
| --- | --- |
| 选择双方 | 开局前分别选择人类或本地 AI。两边均选本地 AI 可自动对弈 |
| 设置棋力 | 默认基础 12 层，每手上限 10 秒，每方总钟 15 分钟。实际用时会根据对局阶段和总钟余额缩短，时间不足时可能未搜满 12 层 |
| 查看胜率 | 每次落子后刷新。按 **F3** 切换显示。估计值来自本地自对弈，遇到一步胜、可判定的残局或终局会标明来源。联网时关闭 |
| 导出棋谱 | **Ctrl+S** 导出 TXT 和 JSON。程序也会将每手备份到 `棋谱/<对局ID>/` |
| 切换语言 | **F2** 在中文和 العربية 之间切换。也可用环境变量 `SURAKARTA_LANGUAGE=ar` 指定启动语言 |

已有的个人设置会保留。要采用新版配置，开局前选择「设置 → 恢复默认 → 应用」。也可用「测试本机」查看本机在当前预算下能完成的深度。

双方各 12 子。平移走到相邻空点，吃子必须沿无阻挡的路径经过弧线。棋子耗尽或无合法着法的一方判负。含行棋方的完整局面第三次出现，或连续 80 手未吃子，判和。先判胜负，再判和棋。

<details>
<summary>联网、比赛和棋谱</summary>

- 局域网中选择「联网对战 → 局域网建房」。对手输入房主地址、端口和房间码加入。默认 TCP 8765，双方准备后开局，房主应保持程序运行。
- 在线房间需要双方连接同一台[独立房间服务器](server/README.md)。服务器负责走法校验和裁定，断线后默认保留 60 秒供重连。详见[通信协议](server/NETWORK_CONTRACT.md)。
- 比赛前填写[比赛信息](比赛信息.json)并确认执色。对手通过共享屏幕走棋时，将对手一方设为人类并手动录入。AI 总钟只统计搜索用时，正式限时和结果以裁判确认为准。
- 设置在点击「应用」后保存到本机的 `output/ui_settings.json`。个人设置、语言偏好和实战棋谱均不进入版本库。

</details>

<details>
<summary>可选的 DeepSeek 对战</summary>

在安装好依赖的终端运行 `python -B tools/deepseek_game.py`，选择模型、思考模式和本次估算预算，按提示输入密钥。也可通过当前进程的 `DEEPSEEK_API_KEY` 在游戏内选择 DeepSeek。

**选用 DeepSeek 并开始对局后会产生 API 费用。** 每次只发送规则、棋盘、行棋方、合法着法及判和信息，模型返回走法编号。请求失败时暂停对局，手动继续可重试。取消已经发出的请求仍可能计费。

同一进程中的双方共享估算预算，重来不会清零。重启进程后重新计数，实际费用以平台账单为准。请勿在源码、配置文件或棋谱中保存密钥。

</details>

## C++ 搜索加速

Python 可直接运行四代强化版的估值模型。走法预测和快棋换招需要原生库。**从旧版升级后，须重新编译原生库才能使用 C++ 加速。** 关闭游戏，在项目根目录用项目的 Python 执行下列命令，然后照常启动游戏。

```sh
python -B tools/build_native.py
```

Windows x64 需要 Visual Studio 的 C++ 桌面开发工具和 Windows SDK，也可通过 `SURAKARTA_MINGW_CXX` 指定 MinGW-w64 的 `g++.exe`。Linux 需要 C++17 编译器。macOS 编译流程尚未实机验证。

「设置 → 测试本机」可查看当前后端。原生库缺失或与源码不匹配时自动使用 Python，开局库、残局库和胜率显示仍可用。

[引擎原理与实测](engine/README.md) · [版本与默认配置](VERSION.json) · [回归测试](tests/)
