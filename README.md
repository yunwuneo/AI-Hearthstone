# AI-Hearthstone

一个炉石传说（Hearthstone）**世界冠军级实时 AI 教练、确定性斩杀精算器、桌面透明战术悬浮窗与拟人化自动打牌引擎**：实时解析本地 `Power.log` / `Decks.log` / `LoadingScreen.log`，通过服务端精确合法动作校验、74 张全职业奥秘零误排推理、对手手牌逐槽追踪与 `<1ms` 过墙斩杀精算，既可作为顶级辅助教练，也可开启 `--autoplay` 像真人一样自然打牌。

## 核心能力全景

- **Phase 1 — 全量局面与 2026 新机制解析**
  - 支持多局自动切片、真实 BattleTag 识别、多语言卡牌数据库本地二进制缓存（热启动 `<0.15s`）。
  - 完整覆盖现代机制：奇利亚斯豪华版 3000 型与伊莉斯定制地标模块化描述、奥丁 `TTN_811e` 护甲转攻光环、泰坦三技能可用状态、星舰待发射与发射费、星灵/人类/异虫阵营、灌注层数、地标跨回合冷却、任务/任务线/目标进度、残骸、疲劳、锻造/可交易/临时牌。
- **Phase 2 — 服务端合法协议与零漂移同步**
  - 直接解析 `GameState.DebugPrintOptions()` 与 `DebugPrintEntityChoices()`（发现 / 探底 / 牛头人备牌 / 抉择 / 星舰发射 / 双目标战吼），自动消歧可交易与锻造双 `POWER` 选项，**确保每一步操作 100% 符合服务端合法规则**。
  - 通过 `GameState` 与 `PowerTaskList` 状态操作码零漂移计数及 `ChoiceCardMgr ... BEGIN` 信号精准同步动画结算，杜绝在动画未结束时提前误点。
- **Phase 3 — 确定性斩杀精算、奥秘推理与套牌长期沉淀**
  - **亚毫秒级斩杀与生存精算器**（实测平均 `0.43ms`）：精准处理嘲讽过墙、圣盾、复生、剧毒、突袭禁打脸、魔免、风怒/超级风怒、1 耐久风怒武器陷阱、埃辛诺斯壁垒垫刀、奥丁叠甲爆发、星灵巨像/阿塔尼斯、莱妮莎双倍低费法术、英雄解嘲讽反伤与亡语嘲讽防护；同步估算敌方下回合叫杀威胁（`DEAD_ON_BOARD` / `LETHAL_IF_TAUNT_SILENCED` / `WITHIN_META_BURST` / `SAFE`）。
  - **74 张全职业奥秘零误排追踪 & 对手手牌追踪**：自动识别标准/狂野奥秘池，结合空位/满手/反制级联保护精准排除不可能奥秘并给出最佳测秘顺序；逐槽追踪对手每张手牌的抽取回合、起手保留、衍生来源、幸运币与锻造状态。
  - **套牌本地长期沉淀（`data/decks/*.md`）**：自动读取 `Decks.log` 解码 30/40 张主牌与牛头人/奇利亚斯备牌，开局确立 `【本局核心思路】` 贯穿全场，战后自动复盘迭代更新本地档案。
- **Phase 4 — 拟人化自动打牌与多模态安全护盾**
  - **4:3 Hor+ 跨分辨率棋盘映射**：统一适配 16:9（1080p/1440p）、16:10、21:9 带鱼屏与任意窗口尺寸，并针对手牌 Z 轴右遮左重叠实现防误触左露出带精确定位与随从插空站位偏移校正。
  - **拟人鼠标准动力学**：WindMouse + 三次贝塞尔弧线 + 最小加加速度钟形速度曲线 + 2D 高斯安全热区采样 + 菲茨定律时间缩放；按操作类型自动选择拖拽（随从/锻造/交易）或点选（指向法术防中途卡顿误炸自己）。
  - **回合内闭环重规划 + 连贯动作队列**：执行过牌/发现/探底/锻造/触发奥秘后自动重新观察新局面；确定性多步序列自动缓存队列执行，避免重复请求大模型导致读绳；读绳 `<17s` 自动切回毫秒级本地大师启发式兜底。
  - **四重物理安全护盾**：`F12` / `Pause` 急停热键、前台窗口严苛校验（切屏绝不误点其他程序）、人工晃动鼠标即时接管离合器、拖拽中途急停先原地右键取消回手再松开左键。
- **Phase 5 — 桌面透明战术悬浮窗 HUD & 真实对局回放基准台**
  - 纯标准库 `tkinter` + Win64 分层鼠标穿透窗口（不抢焦点、不进 `Alt+Tab`、`F9` 一键显隐、顶栏悬停自动可点击交互），支持棋盘动态贝塞尔指向箭头、斩杀/叫杀高亮横幅、流式思路输出、对手手牌徽章与奥秘推理卡片。
  - `--benchmark` 一键回放本地全部历史 `Power.log` / `Power_old.log` 对局，逐决策点审计解析稳定性、服务端动作合法率与精算耗时。

## 项目结构

```text
AI-Hearthstone/
├── ai_hearthstone/
│   ├── card_db.py        # 卡牌数据库加载（多语言 + 本地二进制高速缓存 + 奥秘索引）
│   ├── protocol.py       # 2026 Power.log / LoadingScreen.log 合法选项、弹窗与动画同步协议
│   ├── tracker.py        # 对手手牌逐槽追踪、74 奥秘零误排推理与对手形态分类
│   ├── parser.py         # Power.log 多局切片、实体树与现代机制状态提取
│   ├── solver.py         # 亚毫秒级确定性过墙斩杀、反斩杀叫杀与牌序精算引擎
│   ├── strategy.py       # 结构化动作规划、服务端合法落地校验与大师级本地启发式大脑
│   ├── geometry.py       # 4:3 Hor+ 跨分辨率棋盘/手牌 Z 轴防遮挡/插空坐标映射引擎
│   ├── vision.py         # 零依赖 Win32 GDI 客户端截图、纯 Python PNG 编码与画面静止检测
│   ├── human_input.py    # Win64 SendInput、WindMouse+贝塞尔拟人轨迹与四重安全急停守卫
│   ├── overlay.py        # 桌面透明置顶战术悬浮窗 HUD（穿透控制、动态箭头与流式输出）
│   ├── autoplay.py       # 闭环回合内决策、队列连贯执行、读绳兜底与拟人代打编排器
│   ├── watcher.py        # 实时日志流监听（行缓冲防截断）、回合/弹窗驱动与防卡死看门狗
│   ├── benchmark.py      # 历史对局多场回放、服务端合法率与精算耗时审计基准台
│   ├── deck.py           # 卡组代码解码、Decks.log 识别与剩余牌库追踪
│   ├── playbook.py       # 本地 Markdown 套牌档案与战后经验沉淀
│   ├── formatter.py      # 局面快照、战术报告、合法动作列表与 Prompt 组装
│   ├── llm.py            # OpenAI 兼容大模型客户端（流式、结构化 JSON、多模态视觉与复盘）
│   ├── config.py         # 配置加载与 Power.log 自动发现
│   ├── console.py        # Windows UTF-8 彩色终端输出
│   └── cli.py            # 命令行总入口
├── samples/              # 示例对局日志
├── tests/                # 完整单元测试与真实日志集成测试套件
├── main.py               # 启动入口
├── config.json           # 默认配置
├── pyproject.toml        # 项目与 pytest 配置
└── requirements.txt      # Python 依赖
```

## 快速开始

### 1. 安装依赖

推荐使用 Python 3.10+ 虚拟环境：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. 配置 `.env`

复制 `.env.example` 为 `.env` 并填写：

```env
POWER_LOG_PATH=C:/Program Files (x86)/Hearthstone/Logs
OPENAI_API_KEY=sk-xxxxx
# 可选：留空自动识别己方玩家
# MY_PLAYER_ID=
```

### 3. 常用运行模式

**实时大师教练 + 桌面战术悬浮窗（默认不接管鼠标）：**

```powershell
python main.py --overlay
```

**拟人化全自动打牌模式（含悬浮窗，按 `F12` 或晃动鼠标随时紧急接管暂停）：**

```powershell
python main.py --autoplay --overlay
# 开启对局结束后自动结算并排队下一局：
python main.py --autoplay --overlay --auto-queue
# 纯本地零延迟启发式+斩杀精算自动打牌（无需消耗 API）：
python main.py --autoplay --heuristic-only --overlay
# 拟人轨迹模拟演练（不移动真实鼠标）：
python main.py --autoplay --simulate-input
```

**离线分析、历史对局基准回放与套牌管理：**

```powershell
# 离线分析单个 Power.log（含确定性斩杀与威胁精算）：
python main.py --analyze samples/sample_power.log
python main.py --analyze samples/sample_power.log --ask

# 回放审计本机全部历史炉石对局（验证 0 崩溃与 100% 服务端合法率）：
python main.py --benchmark
python main.py --benchmark samples/sample_power.log --benchmark-json report.json

# 查看/同步 Decks.log 中的全部本地套牌档案：
python main.py --decks
python main.py --sync-all-decks
python main.py --import-deck "自定义 战士3"
python main.py --add-note "战士3" "对阵快攻起手必留小斧子与清理污染"
```

### 4. CLI 完整参数速查

- **实时教练**：`--dry-run`、`--deck DECK`、`--no-reflect`、`--player-id ID`、`--locale zhCN|enUS`、`--with-card-text` / `--no-card-text`、`--config PATH`、`--debug`
- **拟人自动打牌**：`--autoplay`、`--heuristic-only`、`--simulate-input`、`--auto-queue`、`--speed FLOAT`（倍率越高越快，默认 `1.0`）
- **战术悬浮窗**：`--overlay`（`F9` 显隐切换，`F12` 急停暂停）
- **离线分析与基准回放**：`--analyze LOG_PATH`、`--ask`、`--benchmark [LOGS_PATH]`、`--benchmark-json OUT_JSON`
- **套牌档案管理**：`--decks`、`--sync-all-decks`、`--import-deck DECK`、`--reanalyze`、`--add-note DECK NOTE`

## 运行测试

```powershell
pytest -v
```

## 许可证

MIT License
