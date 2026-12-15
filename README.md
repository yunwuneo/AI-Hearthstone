# AI-Hearthstone

> [!NOTE]
> **项目仍在积极开发中，当前功能极可能不稳定**
>
> 本项目目前处于早期开发阶段，日志解析、战术求解、悬浮窗展示以及自动操作等功能均在持续迭代与重构中，实际使用中可能会遇到兼容性问题、计算偏差或运行异常，**暂不建议将其视为稳定可用的成品工具**。
>
> 我们非常渴望并恳切期待更多朋友加入进来一起开发！无论你是擅长 Python 工程、`Power.log` 协议分析、博弈/斩杀算法、Windows GUI 交互，还是愿意帮忙测试、提供对局日志样本、改进文档或提出建议，都热烈欢迎通过提交 [Issue](https://github.com/yunwuneo/AI-Hearthstone/issues) 或 [Pull Request](https://github.com/yunwuneo/AI-Hearthstone/pulls) 与我们共同完善这个项目。

<div align="center">
  <p>从本地《炉石传说》日志计算斩杀和生存威胁，在 Windows 悬浮窗中查看回合建议与对手手牌线索。</p>
  <p>
    <img alt="项目版本 0.4.0" src="https://img.shields.io/badge/version-0.4.0-2563eb?style=flat-square">
    <img alt="Windows" src="https://img.shields.io/badge/platform-Windows-0078d4?style=flat-square">
    <img alt="Python 3.10 或更新版本" src="https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square">
  </p>
  <p><a href="#快速开始">快速开始</a> · <a href="#实时教练">实时教练</a> · <a href="#运行模式">运行模式</a> · <a href="#开发与验证">开发与验证</a></p>
  <img src="./docs/screenshots/tactical-overlay.png" alt="战术悬浮窗显示第 10 回合的推荐操作、对手形态和手牌追踪" width="420">
  <p><sub>原生战术悬浮窗使用仓库示例日志渲染，显示本地策略生成的操作建议。</sub></p>
</div>

## 核心功能

<table>
  <tr>
    <td width="50%" valign="top"><strong>实时教练</strong><br>从 <code>Power.log</code> 重建局面，结合套牌档案给出起手和回合建议，支持终端与透明悬浮窗。</td>
    <td width="50%" valign="top"><strong>战术计算</strong><br>用本地求解器搜索可计算的斩杀路线，并估算对手下一回合的伤害威胁。</td>
  </tr>
  <tr>
    <td width="50%" valign="top"><strong>对手信息追踪</strong><br>按手牌槽位记录抽取回合和已知来源，并根据场上事件缩小奥秘候选范围。</td>
    <td width="50%" valign="top"><strong>离线回放与套牌档案</strong><br>回放历史决策点以审计解析与动作校验结果，并将套牌笔记和复盘写入本地 Markdown。</td>
  </tr>
</table>

## 快速开始

在 Windows 上安装 Python 3.10+，然后在 PowerShell 中运行仓库的示例。离线分析只需要仓库内的日志和 Python 依赖。

```powershell
git clone https://github.com/yunwuneo/AI-Hearthstone.git
cd AI-Hearthstone
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py --analyze samples/sample_power.log
```

终端会显示日志最后一个可解析的局面，包含场面、手牌及该阶段适用的战术计算。

## 实时教练

1. 启动炉石客户端，确认客户端会写入 `Power.log`。
2. 在项目根目录从 [`.env.example`](./.env.example) 创建 `.env`，将 `POWER_LOG_PATH` 设为炉石的 `Logs` 目录或 `Power.log` 的完整路径。使用 `Logs` 目录可让程序在客户端创建新日志时重新定位。已有 `.env` 时直接编辑。
3. 使用 AI 建议时，填写 `OPENAI_API_KEY`、`OPENAI_BASE_URL` 和 `OPENAI_MODEL`，对应你的 OpenAI 兼容服务。模型请求会向配置的服务发送用于生成建议的局面信息。

```powershell
.\.venv\Scripts\python.exe main.py --overlay
```

按 `F9` 切换战术面板的显示。悬浮窗可在炉石窗口上绘制操作箭头。以默认配置启动时为教练模式，由玩家自己操作。

## 运行模式

以下参数均加在 `.\.venv\Scripts\python.exe main.py` 后。

| 用途 | 参数 | 行为 |
| --- | --- | --- |
| 实时本地分析 | `--dry-run --overlay` | 监听日志，使用本地求解与策略，跳过模型请求。 |
| 离线 AI 建议 | `--analyze samples/sample_power.log --ask` | 分析样本末尾局面，并请求模型给出建议。 |
| 历史回放 | `--benchmark samples/sample_power.log` | 抽样回放历史决策点，统计解析错误、动作校验结果和求解耗时。可用 `--benchmark-json report.json` 导出报告。 |
| 自动操作演练 | `--autoplay --heuristic-only --simulate-input --overlay` | 用本地策略模拟操作，鼠标保持由玩家控制。 |
| 自动操作 | `--autoplay --overlay` | 根据日志中的选项校验计划，通过 Windows 鼠标输入执行。`--heuristic-only` 使用本地策略，`--auto-queue` 在对局结束后尝试排入下一场排位。 |

自动操作支持 `F12`、`Pause` 和移动鼠标中断，执行时会检查炉石是否在前台。动作校验依赖客户端日志记录的选项。奥秘候选和伤害计算受日志可见信息与求解器覆盖范围约束。

<details>
<summary>套牌档案与更多参数</summary>

套牌档案默认保存在 `data/decks/`。`--decks` 列出本地档案和 `Decks.log` 中的套牌，`--sync-all-decks` 批量同步，`--import-deck` 可按套牌名或套牌代码导入。`--add-note` 支持记录手动笔记，`--no-reflect` 可关闭自动复盘。

```powershell
.\.venv\Scripts\python.exe main.py --decks
.\.venv\Scripts\python.exe main.py --sync-all-decks
.\.venv\Scripts\python.exe main.py --help
```

</details>

## 开发与验证

<details>
<summary>测试与模块分工</summary>

在完成快速开始的依赖安装后运行。

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -v
.\.venv\Scripts\python.exe main.py --benchmark samples/sample_power.log
```

| 模块 | 职责 |
| --- | --- |
| [解析](./ai_hearthstone/parser.py)、[协议](./ai_hearthstone/protocol.py)、[监听](./ai_hearthstone/watcher.py) | 从客户端日志提取对局状态、可选动作和动画同步信息。 |
| [战术求解](./ai_hearthstone/solver.py)、[对手追踪](./ai_hearthstone/tracker.py)、[决策](./ai_hearthstone/strategy.py)、[模型客户端](./ai_hearthstone/llm.py) | 计算斩杀与生存威胁，追踪对手线索，并生成和校验操作计划。 |
| [自动操作](./ai_hearthstone/autoplay.py)、[窗口坐标](./ai_hearthstone/geometry.py)、[画面采集](./ai_hearthstone/vision.py)、[鼠标输入](./ai_hearthstone/human_input.py) | 将校验后的计划应用到 Windows 客户端。 |
| [悬浮窗](./ai_hearthstone/overlay.py)、[命令行](./ai_hearthstone/cli.py)、[回放](./ai_hearthstone/benchmark.py) | 展示战术信息、提供运行入口和历史回放统计。 |

</details>

## 许可证

MIT License
