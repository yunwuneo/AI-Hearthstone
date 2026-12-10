# AGENTS.md

本文件定义 **AI-Hearthstone** 项目的协同开发规范、子代理模型路由、标准开发工作流（SOP）以及与本项目技术栈相匹配的执行与验收约束。

---

## 0. 项目概况与技术栈

- **运行环境**：Python 3.10+（本地虚拟环境 `.venv`），面向 Windows 平台（Win32/Win64 `ctypes` 接口）。
- **核心依赖**：`hearthstone`、`hslog`、`openai`、`python-dotenv`（保持轻量，非必要不引入重型 GUI / CV 第三方依赖）。
- **桌面界面**：纯标准库 `tkinter` + Win64 分层透明鼠标穿透悬浮窗（`ai_hearthstone/overlay.py`），以及 Windows UTF-8 彩色终端输出（`ai_hearthstone/console.py`）。
- **模块分层与边界**（详见 [README.md](README.md)）：
  - **协议与状态解析层**：`card_db.py`、`parser.py`、`protocol.py`、`deck.py`、`watcher.py`
  - **推理、精算与决策层**：`tracker.py`、`solver.py`、`strategy.py`、`formatter.py`、`playbook.py`、`llm.py`
  - **自动打牌与系统交互层**：`geometry.py`、`vision.py`、`human_input.py`、`autoplay.py`
  - **界面、配置与工具入口层**：`overlay.py`、`console.py`、`config.py`、`benchmark.py`、`cli.py`、`main.py`
- **测试与验证命令**：
  - 单元与集成测试：`pytest -v`（或 `.\.venv\Scripts\python.exe -m pytest -v`）
  - 离线样本分析：`python main.py --analyze samples/sample_power.log`
  - 历史对局回放审计：`python main.py --benchmark samples/sample_power.log`（或 `python main.py --benchmark`）

---

## 1. 角色分工与模型路由表

| 角色 | 适用任务范围 | 指定 Provider / Model / 参数 | 降级策略 |
|---|---|---|---|
| **指挥官（Coordinator）** | 需求对齐、任务拆解、进度统筹、汇总验收、最终决策 | 主会话模型 | — |
| **代码审查 / 架构评审子代理** | 架构方案评审、关键技术选型把关、阶段代码 Review、安全性与边界检查（含协议同步、斩杀算法与安全护盾检查） | **Google Antigravity** / `gemini-4-neon` (`thought_level: "extra"`) | 当 Gemini 4 Neon 不可用时，降级至 **Codex** / `gpt-6.2-sol` (`thought_level: "high"`) |
| **UI/UX 设计子代理** | `tkinter` 透明战术悬浮窗（`overlay.py`）与终端展示的视觉设计、布局规范、动态指示动效、组件设计与界面走查 | **Google Antigravity** / `claude-opus-5-5` (`thought_level: "high"`) | 当 Claude Opus 5.5 不可用时，降级至 **Google Antigravity** / `gemini-4-neon` (`thought_level: "xhigh"`) |
| **测试与排错子代理** | `pytest` 单元/集成测试编写与执行、`--benchmark` 回放回归验证、运行时 Bug 定位与修复验证 | **Codex** / `gpt-6.2-sol` (`reasoningEffort: "high"`) | 若目标环境无 `gpt-6.2-sol`，须先向用户确认替代模型后再派发，不得静默切换 |
| **简单检索与总结子代理** | 文档/依赖/API 资料检索、目录巡检、日志样本整理与信息摘要 | **Google Antigravity** / `gemini-4-hydrogen` (`thought_level: "high"`) | — |
| **实现子代理（Implementation）** | Python 核心模块开发（日志解析、协议同步、斩杀精算、策略推理、几何/视觉/拟人输入、自动打牌编排、`tkinter` 悬浮窗与 CLI 实现） | **Codex** / `gpt-6.2-sol` (`reasoningEffort: "xhigh"`) | — |

### 1.1 运行时参数映射与能力探测

指挥官在**每个新会话首次派发子代理前**，必须先调用 `orchestrator_capabilities` 核实当前可用 Provider 实例与参数枚举：

- **Google Antigravity**（`driverKind: "antigravity"`，通常 `providerInstanceId: "antigravity"`）：
  - `gemini-4-neon`：`thought_level` 实际支持枚举为 `low | medium | high | xhigh`；规则表中的 `thought_level: "extra"` 映射到最高档 **`thought_level: "xhigh"`**。
  - `claude-opus-5-5`：`thought_level: "high"`。
  - `gemini-4-hydrogen`：`thought_level: "high"`。
- **Codex**（`driverKind: "codex"`，以 `orchestrator_capabilities` 中启用的实例为准，例如本机当前为 `codex_cliproxyapi`）：
  - `gpt-6.2-sol`：参数键名为 **`reasoningEffort`**（枚举 `low | medium | high | xhigh | max | ultra`）。规则表第 2 行降级策略中的 `thought_level: "high"` 在调用 Codex 时映射为 **`reasoningEffort: "high"`**。

### 1.2 降级与模型不可用处理原则

1. 仅在明确定义降级策略的角色上，允许按表执行对应降级，并在向用户汇报进度时注明已触发降级及原因。
2. **严禁静默切换**：
   - 测试与排错子代理在目标环境缺少 `gpt-6.2-sol` 时，必须暂停派发并向用户确认替代模型。
   - 其余未配置降级策略的角色（简单检索与总结、实现子代理）若指定 Provider/模型不可用，同样不得擅自替换，须立即向用户说明并等待确认。

---

## 2. 指挥官（Coordinator）职责与调度规则

1. **只做统筹与把关，不越俎代庖**：
   - 需求澄清、架构决策、任务拆解、子代理调度、结果验收由指挥官主导。
   - 具体的代码实现、UI/UX 设计、大范围调研、测试排错必须派发给对应子代理执行。
   - **例外**：代码审查后的极小规模返工（如几行显而易见的笔误、格式或小边界修复）以及快速单文件确认，指挥官可直接完成，避免无谓的派发往返。
2. **自包含任务书（Task Brief）**：
   - 通过 `delegate_task` 派发的子代理不继承父会话上下文，指挥官必须在 `task` 中完整交代：任务目标、涉及文件路径、架构/风格约束、明确验收标准及要求返回的信息结构。
3. **并行与工作区隔离**：
   - 互不冲突的只读调研、设计、审查任务可并行派发（`isolation: "shared"`）。
   - 多路并行编码若可能触及重叠文件，使用 `isolation: "worktree"` 隔离；单路顺序实现使用 `isolation: "shared"`。
   - 等待异步子代理完成时禁止轮询，遵循系统唤醒通知。
4. **独立复查**：
   - 每一轮新的代码审查或复查必须发起新的 `delegate_task`（附带改动摘要与关注点），不复用旧的审查会话继续追问。

---

## 3. 标准开发工作流（SOP）

1. **需求对齐与前置调研**
   - 指挥官与用户明确需求、范围与验收标准。
   - 需查阅依赖文档、代码结构、日志样本或 API 资料时，派发 **简单检索与总结子代理**。
2. **方案与设计先行**
   - 涉及核心架构、跨模块边界、`Power.log` 协议与动画同步、斩杀/生存精算算法，或涉及 Win32 输入控制与安全护盾（`human_input.py` / `autoplay.py`）变更时，先派发 **代码审查 / 架构评审子代理** 评审技术方案。
   - 涉及透明战术悬浮窗（`overlay.py`）布局、视觉规范、动态指示动效或交互体验设计时，先派发 **UI/UX 设计子代理** 输出设计方案。
3. **编码实现**
   - 指挥官拆分任务后派发 **实现子代理** 进行 Python 核心模块、`tkinter` 悬浮窗与 CLI 编码。
4. **测试与排错**
   - 派发 **测试与排错子代理** 编写/运行 `pytest` 单元与集成测试；涉及日志解析、协议同步或精算/策略改动时，同步执行 `python main.py --benchmark` 回放审计并定位、验证修复运行时问题。
5. **审查与走查**
   - 关键里程碑或较大改动完成后，派发 **代码审查 / 架构评审子代理** 进行代码 Review、安全性与边界检查。
   - 悬浮窗 UI 改动完成后，由 **UI/UX 设计子代理** 进行界面走查。
6. **汇总验收**
   - 指挥官汇总各方结论，确认 `pytest -v` 与相关验证通过后向用户交付结果。

---

## 4. 子代理执行规范

所有被派发的子代理必须遵守以下约束：

- **禁止二次派发**：子代理独立完成自身职责，除非任务书明确授权，否则不得自行再启动子代理。
- **遵循项目架构边界与工程红线**：
  - 严格遵守第 0 节与 [README.md](README.md) 中的模块分层，不随意跨层耦合。
  - 严守服务端合法动作校验约束（`protocol.py` / `strategy.py`）及自动打牌四重物理安全护盾（`F12`/`Pause` 急停、前台窗口严苛校验、人工鼠标接管离合器、拖拽急停先右键取消再松左键）。
  - 保持零重型 GUI/CV 依赖原则，兼容 Windows 平台与 UTF-8 编码，严禁在日志、代码或回报中泄露 `.env` 中的密钥与敏感配置。
- **结构化回报**：完成任务后须清晰报告：
  1. 结论 / 改动文件清单；
  2. 关键实现或分析依据；
  3. 已运行的验证命令与结果（或明确说明未运行的验证及原因）；
  4. 风险、边界问题或需指挥官决策的事项。


---

## 5. README 撰写与维护

`README.md` 的编写与改版遵循上游 `readme-polish` 写作指南。 [上游指南](https://raw.githubusercontent.com/yunwuneo/skills/refs/heads/main/dev/readme/SKILLS.md)

1. **先核实事实**。从 `pyproject.toml`、CLI、实现和发布流程核对版本、平台、命令、功能与发布产物。说明受日志或实现覆盖范围约束的能力。量化结论应注明可复现的样本和测量方式。
2. **按用户上手顺序组织**。首屏放一句定位、3–5 枚已核实的 `flat-square` 徽章、章节导航和真实界面预览。用紧凑表格说明核心能力与运行模式，优先提供可直接运行的最短路径。没有可验证的发布产物时给出源码安装步骤，开发、测试和进阶参数放入 `<details>`。
3. **保留已有声明**。保持法律声明、商标说明、许可证和顶部 `> [!WARNING]` 的原文与位置。首屏介绍、徽章、导航和截图排在已有顶部声明之后。
4. **使用真实、脱敏的截图**。以当前实现和公开样本捕获实际界面，统一主题、布局和数据。若支持深浅主题且两套截图均可核验，用 `<picture>` 适配 GitHub 主题。截图放在 `docs/screenshots/` 并配替代文本，避免暴露密钥、私有地址、个人路径或玩家身份。采集后清理临时文件。
5. **按 GitHub Flavored Markdown 验收**。核对 HTML 标签、表格列数、章节锚点、相对链接和截图引用。`<details>` 内在摘要后、代码块前后与结束标签前保留空行。运行可离线复现的示例，检查截图可读性和敏感信息，最后核对文档及所引用资源的改动范围。
