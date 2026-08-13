

# AI-Hearthstone 🎮🤖

一个智能炉石传说 AI 教练工具，实时监听游戏日志，通过 OpenAI 大语言模型为玩家提供最优决策建议。

## 📋 项目概述

AI-Hearthstone 是一个三阶段开发的项目：
- **Phase 1**: 游戏日志解析与游戏状态提取
- **Phase 2**: 实时游戏监听与 AI 决策建议（当前阶段）
- **Phase 3**: 扩展功能与优化

该项目监听 Hearthstone 的 Power.log 日志文件，实时解析游戏状态，并在玩家回合时调用 OpenAI API 获取专业级别的游戏策略建议。

## 🎯 核心功能

1. **Power.log 实时监听**：监听 Hearthstone 日志文件的变化
2. **游戏状态解析**：将二进制日志转换为结构化的游戏状态信息
3. **智能决策建议**：基于当前局面，AI 分析对方卡组并推荐最优前三步行动
4. **多语言支持**：使用中文与玩家交互
5. **会话管理**：自动检测新游戏开始，动态切换日志文件

## 🛠️ 技术栈

- **语言**：Python 3.x
- **日志解析**：`python-hslog`（Hearthstone 官方日志解析库）
- **卡牌数据**：`hearthstone`（官方卡牌库）
- **AI 模型**：OpenAI API（可配置）
- **环境管理**：`python-dotenv`

## 📦 依赖

```
hearthstone
python-hslog
openai
python-dotenv
```

## 🚀 快速开始

### 1. 环境准备

```bash
# 克隆项目
git clone https://github.com/yunwuneo/AI-Hearthstone.git
cd AI-Hearthstone

# 安装依赖
pip install -r requirements.txt
```

### 2. 配置

创建 `.env` 文件，配置以下环境变量：

```env
# Hearthstone Power.log 路径（通常在 Logs 文件夹根目录或其子文件夹中）
POWER_LOG_PATH=C:/Users/YourUsername/AppData/Local/Blizzard/Hearthstone/Logs

# OpenAI API 密钥（如果使用官方 API）
OPENAI_API_KEY=sk-xxxxx

# 玩家 ID（可选，默认为 1）
MY_PLAYER_ID=1
```

**查找 Hearthstone Logs 路径**：
- Windows: `%APPDATA%/Local/Blizzard/Hearthstone/Logs`
- Mac: `~/Library/Preferences/Blizzard/Hearthstone/Logs`
- Linux: `~/.local/share/Blizzard/Hearthstone/Logs`（若已安装）

### 3. 配置文件 (config.json)

```json
{
  "openai_model": "grok-4-1-fast-reasoning",
  "openai_base_url": "https://ai.neo7.cn/v1",
  "system_prompt": "你是一个顶级的炉石传说职业选手，请只用中文回答。根据当前局面，简要推测对方卡组并给出本回合最佳前三个行动步骤，控制在150字以内。",
  "poll_interval_seconds": 1.0
}
```

**配置说明**：
- `openai_model`: 使用的 AI 模型（支持自定义 API 端点）
- `openai_base_url`: API 服务地址（留空则默认使用官方 OpenAI 接口）
- `system_prompt`: AI 系统提示词，定义了 AI 的角色和回应风格
- `poll_interval_seconds`: 日志轮询间隔（秒），控制 CPU 使用率

### 4. 运行

```bash
python main.py
```

程序会输出如下信息：
```
[*] Loading Hearthstone card database…
    [background] Loading cardxml...
    [background] Loaded 10000+ cards

[*] Watching: C:/Users/.../Power.log
    Poll interval: 1.0s  |  Model: grok-4-1-fast-reasoning
    Waiting for your turn…

============================================================
  🎮  Turn 1 — YOUR TURN
============================================================

[Game State Snapshot]
...
[AI Coach Response]
```

## 📊 游戏状态格式

AI 接收的游戏状态包含以下信息：

```
[Game State Snapshot]
Turn: 5

My Hero (Warrior): 20 HP | 5 Armor | 4/8 Mana [Player Name]
Opponent Hero (Mage): 18 HP | 15/10 Mana [Opponent Name]

- My Hand:
  1. 火焰冲击 (3 Mana, 6/1) [Spell]
  2. 盾牌格挡 (1 Mana) [Spell]
  
- My Board:
  1. 海巨人 (4/5) [Taunt]
  2. 圣光之喜 (3/2)

- Opponent Board:
  1. 冰霜新星 (2/3) [Frozen]
```

## 🔧 核心模块说明

### 1. 配置加载 (`load_config`)
- 从 `.env` 文件读取环境变量
- 加载 `config.json` 配置
- 自动解析 Power.log 路径

### 2. 卡牌数据库 (`init_card_db`)
- 后台线程异步加载官方卡牌数据
- 支持超时控制
- 缓存机制避免重复加载

### 3. 日志解析 (`parse_log_content`)
- 将原始日志文本转换为游戏对象
- 使用 `hslog` 库处理 Hearthstone 专有格式
- 错误处理与异常捕获

### 4. 游戏状态提取 (`extract_game_state`)
- 解析双方英雄信息（生命值、护甲、法力值）
- 提取手牌与场地随从信息
- 识别特殊能力标签（嘲讽、圣盾、冰冻等）

### 5. 实时监听 (`tail_and_watch`)
- 轮询 Power.log 文件新内容
- 检测回合变化与玩家轮次
- 自动检测新游戏开始（新会话文件夹）
- 调用 AI 获取决策建议

### 6. AI 决策 (`ask_llm`)
- 调用 OpenAI 兼容 API
- 传递系统提示词和游戏状态
- 返回格式化的建议文本

## 🎯 使用场景

1. **玩家学习工具**：提升竞技水平
2. **卡组分析**：基于当前局面推测对方卡组
3. **决策支持**：在关键时刻获取专业建议
4. **游戏研究**：分析高阶玩家的决策逻辑

## ⚙️ 自定义选项

### 修改 AI 角色

编辑 `config.json` 的 `system_prompt`：

```json
"system_prompt": "你是一个炉石传说游戏解说员，用幽默的方式评价玩家的决策…"
```

### 更改 AI 模型

```json
"openai_model": "gpt-4",
"openai_base_url": "https://api.openai.com/v1"
```

### 调整轮询间隔

```json
"poll_interval_seconds": 2.0  // 增加间隔以降低 CPU 使用率
```

## 🐛 故障排除

### Power.log 找不到
- 确保 Hearthstone 已启动至少一次
- 检查 `POWER_LOG_PATH` 环境变量是否正确
- 日志通常位于最近修改的带时间戳的子文件夹中

### 卡牌数据库加载失败
- 首次运行可能需要 30-60 秒下载卡牌数据
- 确保网络连接正常
- 查看控制台的黄色警告信息

### API 调用失败
- 验证 `OPENAI_API_KEY` 是否正确
- 检查 `openai_base_url` 是否可访问
- 查看错误消息了解具体原因

### 回合检测不正确
- 使用 `MY_PLAYER_ID` 环境变量指定玩家 ID
- 尝试设置为 1 或 2
- 查看 DEBUG 日志输出

## 📝 日志输出颜色说明

- 🔵 **青色 (CYAN)**：普通信息与提示
- 🟢 **绿色 (GREEN)**：成功操作与卡牌数据加载
- 🟡 **黄色 (YELLOW)**：警告与调试信息
- 🔴 **红色 (RED)**：错误与异常

## 🔐 隐私与安全

- API 密钥存储在 `.env` 文件中（不提交到 Git）
- 所有敏感信息都在本地处理
- 日志文件只在本地读取

## 📄 项目结构

```
AI-Hearthstone/
├── main.py                 # 主程序
├── config.json            # 配置文件
├── requirements.txt       # 依赖列表
├── .env                   # 环境变量（不上传）
├── .gitignore            # Git 忽略配置
└── README.md             # 本文件
```

## 🤝 贡献指南

欢迎提交 Issue 和 Pull Request！

## 📜 许可证

MIT License

## 👨‍💻 作者

yunwuneo

## 🙏 致谢

- Hearthstone 官方库提供者
- OpenAI 和各类 LLM API 提供商
- python-hslog 社区维护者

---

**最后更新**：2026年3月
**项目状态**：Phase 2 - 实时监听与决策建议 ✅
