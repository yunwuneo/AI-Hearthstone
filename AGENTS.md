# AGENTS.md

本文件定义 **AI-Hearthstone** 项目的专属技术栈、模块边界、工程安全红线，以及按需加载的在线协作规范与可选运维文档查询方式。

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

## 1. 工程红线与项目专属约定

以下项目专属约束在所有开发、协作与验收流程中均须严格遵守：

- **模块边界**：严格遵守第 0 节与 [README.md](README.md) 的模块分层，不随意跨层耦合。
- **服务端合法动作与物理安全护盾**：
  - 严守服务端合法动作校验约束（`protocol.py` / `strategy.py`）。
  - 严守自动打牌四重物理安全护盾（`F12`/`Pause` 急停、前台窗口严苛校验、人工鼠标接管离合器、拖拽急停先右键取消再松左键）。
- **平台与依赖约束**：保持零重型 GUI/CV 依赖原则，兼容 Windows 平台与 UTF-8 编码，严禁在日志、代码或回报中泄露 `.env` 中的密钥与敏感配置。
- **高风险变更前置评审与回归**：
  - 涉及核心架构、跨模块边界、`Power.log` 协议与动画同步、斩杀/生存精算算法，或 Win32 输入控制与安全护盾（`human_input.py` / `autoplay.py`）变更时，应先完成技术方案与安全性评审。
  - 涉及透明战术悬浮窗（`overlay.py`）布局、视觉规范、动态指示动效或交互体验设计时，应先输出设计方案并在改动后进行界面走查。
  - 涉及日志解析、协议同步或精算/策略改动时，除 `pytest -v` 外须同步执行 `python main.py --benchmark` 回放审计验证。

---

## 2. 公开开发与协作规范（Online Skills，按需加载）

本项目遵循公开 `skills` 仓库的通用开发规范。**不要将全文抄录进本文件**，而是在触发对应场景时通过 HTTP 客户端直接拉取原文（Linux/macOS 使用 `curl -fsSL`，Windows PowerShell 必须使用 `curl.exe -fsSL`；**禁止用网页搜索摘要代替原文**）：

- **多代理协作与模型路由规范**：`https://raw.githubusercontent.com/yunwuneo/skills/refs/heads/main/dev/sub-agents/SKILLS.md`
  - *触发时机*：主会话在首次派发子代理或规划多代理协作前，拉取一次原文并按其角色路由与验收规范执行；若子代理运行在无网络沙箱中，由主会话在任务书中传递所需规则片段。
- **README 撰写与截图验收规范**：`https://raw.githubusercontent.com/yunwuneo/skills/refs/heads/main/dev/readme/SKILLS.md`
  - *触发时机*：仅在编写、重构或审查 `README.md` 及截图时拉取原文。

**优先级与容错**：本文件第 0、1 节保留的专属技术栈、目录边界、构建命令与安全约定优先级高于通用 Skill；若因网络原因拉取失败，应明确向用户说明，禁止凭记忆臆造路由规则或规范细节。

---

## 3. 跨服务器运维文档查询（Server Docs API，可选能力）

仅当当前环境配置了 `SERVER_DOCS_API_URL` 与 `SERVER_DOCS_API_TOKEN`（来自系统环境变量或被 `.gitignore` 忽略的本地 `.env`）时，才在开发、部署、联调或排障需要核实服务器架构、端口占用、反代域名、FRP/Tailscale 拓扑或已有服务路径时按需查询运维文档中心，**禁止猜测未核实的服务器配置**。

- **缺省静默跳过（强制）**：
  - 若环境变量与本地 `.env` 中均未同时配置 `SERVER_DOCS_API_URL` 与 `SERVER_DOCS_API_TOKEN`，**直接忽略并静默跳过本能力**，仅基于仓库本地文件工作，不要向协作者或外部用户索要凭据。
  - 仅当用户明确要求针对私有服务器执行部署/运维/发布操作且缺少凭据时，才提示用户补充配置。
- **鉴权与安全红线（强制）**：
  - **严禁**使用文件读取工具（如 `read_file` / `cat`）查看 `.env` 内容并将其输出到上下文或命令行中；
  - 应通过单条命令在进程内部静默加载 `.env` 并传递 `Authorization: Bearer` 请求头（例如使用 `curl.exe` 的临时配置 / stdin `-K -` 或脚本内存变量），**严禁**将 Token 硬编码、写入受版本控制的文件、打印到日志或回复内容中。
  - **只读原则**：该 API 仅用于 `GET` 只读查询（不含任何密钥/凭据），仅获取架构与配置基线。
- **按需检索方式（避免全量拉取，对参数做 URL 编码）**：
  - Windows PowerShell 注意使用 `curl.exe`（不要用 PowerShell 的 `curl` 别名），且不要使用 bash 风格的行尾 `\` 续行。
  1. **定位文件列表**（可选 `prefix` 过滤，如 `servers/`、`docs/`）：
     `GET <SERVER_DOCS_API_URL>/files?prefix=servers/`
  2. **关键词检索**（查询端口、域名、服务名等，支持 `prefix` 与 `limit`）：
     `GET <SERVER_DOCS_API_URL>/search?q=<keyword>`
  3. **读取指定文档**（加 `raw=true` 直接获取 Markdown 原文）：
     `GET <SERVER_DOCS_API_URL>/file?path=docs/topology.md&raw=true`
- **常用入口索引**：
  - `README.md`：全量服务器资产总表与导航
  - `docs/topology.md`：跨主机网络与流量拓扑（Tailscale/Headscale、FRP、反代）
  - `docs/conventions.md`：目录规范、端口规划与安全约定
  - `servers/<host>/`：单机基线、服务端口清单（`services.md`）与入口路由（`ingress.md`）
