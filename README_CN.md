<div align="center">

<img src="https://raw.githubusercontent.com/alphalith/alphalith/main/assets/logo.svg" alt="Alphalith Logo" width="160"/>

# Alphalith · 慧投

### 🪨 AI 慧眼，洞察先机

**多智能体 AI 投研委员会 — A 股、港股、美股一站式分析。**

[![PyPI](https://img.shields.io/pypi/v/alphalith?color=D4AF37&label=PyPI)](https://pypi.org/project/alphalith)
[![Python](https://img.shields.io/badge/python-3.10+-1F2228)](https://python.org)
[![License](https://img.shields.io/badge/license-Apache_2.0-D4AF37)](LICENSE)
[![Stars](https://img.shields.io/github/stars/alphalith/alphalith?style=social)](https://github.com/alphalith/alphalith)

[English](README.md) · [在线文档](https://alphalith.ai) · [在线演示](https://alphalith.ai/demo)

</div>

---

> **项目名来源**: *Alphalith* = **Alpha**（超额收益）+ **Lith**（古希腊语 λίθος，"立石 / bedrock"）→ "封存于立石的 Alpha 决策"，与文末铭文 *Sealed in the Bedrock* 呼应。中文名"慧投"= 慧眼投研。

> 一个轻量、零外部依赖的多智能体 AI 投研引擎，原生支持 **A 股 / 港股 / 美股**。

> 对冲基金有分析师团队，**现在你也有了。**

**慧投（Alphalith）** 召集一支由技术、基本面、新闻、情绪四位 AI 分析师组成的投研委员会，像真正的投资决策会议那样激辩多空，最终输出可复现、可追溯的交易决策。一条命令，三大市场，普通人也能拥有自己的 AI 投研团队。

---

## ✨ 为什么是慧投

| 痛点 | 慧投的解决方案 |
|------|--------------|
| 现有 AI 量化框架要装 Conda + 配 13 个 API Key + 折腾半小时 | `pip install alphalith`，**30 秒**就能跑 |
| 单一 LLM 分析浅，容易幻觉 | **4 个专业 Agent 多空辩论**后再决策 |
| 单次成本 $0.5+，散户用不起 | 默认 DeepSeek，**单次 < ¥0.07** |
| A 股 / 港股规则（T+1、整手、印花税）没人管 | 内置完整 **市场规则引擎** |
| 国外工具全英文，国内用户用不顺手 | 从第一天起就是 **中英双语** |
| 决策没法落地实盘 | **TradingView Webhook** + **模拟盘引擎** + **Broker / WebhookBroker** 实盘桥接 |

---

## 🏛 投研委员会

```
                ┌──────────────────────────┐
                │  📜 投资组合经理           │  最终封印
                ├──────────────────────────┤
                │  🛡 风控经理               │  审批 / 否决
                ├──────────────────────────┤
                │  💼 交易员                 │  仓位 / 时机
                ├──────────────────────────┤
                │  🐂 多方  ⚔  🐻 空方     │  结构化辩论
                ├──────────────────────────┤
                │  📈 技术 │ 📊 基本面       │
                │  📰 新闻 │ 💬 情绪         │  4 分析师（并行）
                └──────────────────────────┘
```

---

## 🖥 Web GUI（内置）

启动 GUI 工作台 — 零额外依赖：

```bash
alphalith gui          # http://127.0.0.1:8888
alphalith gui --port 28080   # 自定义端口
```

**前 3 张截图** 为 Alphalith 在 **中际旭创 (300308)** 上真实运行生成；**v0.8 / v1.0 新页面** 截图取自内置演示账户（v1.0.0）：

#### 🔍 投研分析

4 位 AI 分析师 → 多轮多空辩论 → 风控评审 → 最终决策。流式实时输出。

![投研分析](docs/screenshots/research_300308.png)

#### 📈 策略回测

7 种内置策略，多策略对比表格，含 Sharpe / 最大回撤 / 胜率等指标。

![策略回测](docs/screenshots/backtest_300308.png)

#### 📊 投研面板

多标的监控面板：行情卡片 / 策略信号矩阵 / 回测热力图。可导出自包含 HTML 文件。

![投研面板](docs/screenshots/dashboard_300308.png)

#### 🛒 策略市场

内置 / 规则 DSL / 插件策略目录：按关键词与来源搜索、安装卸载、1–5 ★ 评分与评论、刷新远程索引，并可用上方标的与周期一键回测。

![策略市场](docs/screenshots/marketplace.png)

#### 💹 模拟实盘

模拟账户账本：市价 / 限价单、佣金 / 印花税 / 过户费 / 滑点、A 股 100 股整数倍与 T+1、仓位与单日亏损限制、熔断开关、止损止盈、策略信号自动执行，以及 WebhookBroker 券商网关桥接。

![模拟实盘](docs/screenshots/trading.png)

#### 📚 文档中心

应用内多语言文档阅读器：简体中文 / English / 日本語 切换，总览 / 策略市场 / 实盘交易分页，Markdown 实时渲染。

![文档中心](docs/screenshots/docs.png)

### 功能页面

| 页面 | 功能亮点 |
|---|---|
| 🏠 **投研分析** | SSE 流式实时辩论，进度条追踪分析阶段，ECharts 图表 + 决策卡片 |
| 📈 **策略回测** | 7 策略多选并行回测，14 项风险指标（Sharpe/Sortino/Calmar/信息比率），收益曲线 + 交易明细 |
| 📊 **投研面板** | 一键 Dashboard（行情卡片 + 信号矩阵 + 回测热力图 + 决策时间线） |
| ⭐ **自选股** | 多列表管理，实时行情刷新，一键跳转分析 |
| 💼 **持仓追踪** | 持仓盈亏实时计算，加权均价，分批买入自动合并 |
| 📰 **舆情分析** | 6 内置 + 自定义数据源（RSS/JSON/HTML），LLM 情绪打分，覆盖多市场 |
| 🔔 **预警通知** | 价格/涨跌幅条件触发，浏览器桌面通知 |
| 📦 **批量分析** | 空格分隔多标的，串行执行 + 实时进度 |
| 📋 **决策历史** | 按标的筛选 + 未读计数 badge，默认加载全部最近记录 |
| 🛒 **策略市场** | 内置 / 规则 DSL / 插件策略目录，搜索、安装卸载、评分、刷新远程索引，一键回测（v0.8） |
| 💹 **模拟实盘** | 模拟账户账本、市价/限价单、费用与 T+1、风控参数与熔断、止损止盈、策略信号自动执行（v1.0） |
| 📚 **文档中心** | 简中 / English / 日本語 三语切换，总览 / 策略市场 / 实盘交易分页阅读（v1.0） |
| ⚙️ **系统配置** | 15 家供应商列表、数据源管理、自定义舆情源配置、账户设置 |

### 界面特性

- 🌓 **暗黑 / 浅色主题**（CSS 变量驱动，ECharts 自适应重绘）
- 🔐 **安全登录**（PBKDF2-SHA256 加密，Cookie session，默认管理员 admin/alphalith）
- 📡 **SSE 流式输出**（实时推送分析进度 / 分析师报告 / 多空辩论 / 最终决策）
- 🎯 **标的格式校验**（失焦自动校验 A股/港股/美股/中文名，绿✓/红✗ 视觉反馈）
- 🏷️ **供应商列表 Logo**（下拉菜单中每家供应商前附带品牌图标，一目了然）
- 💬 **底部 AI 对话**（支持 /analyze /backtest /dashboard /history 等斜杠命令）
- 📊 **ECharts 图表**（主题自适应配色，收益曲线 / 净值走势）

---

## 🌍 三大市场，一套代码

| 功能 | 🇨🇳 A 股 | 🇭🇰 港股 | 🇺🇸 美股 |
|------|---------|---------|---------|
| 代码格式 | `300308` / `中际旭创` | `0700` / `腾讯` | `NVDA` / `英伟达` |
| 结算 | T+1 | T+0 | T+0 |
| 涨跌停 | ±10% / ±20% / ST ±5% | 无 | 无（仅熔断） |
| 最小手数 | 100 股 | 不固定（自动获取） | 1 股 |
| 默认数据 | AkShare（免费） | AkShare（免费） | yfinance（免费） |
| 默认新闻 | 东方财富 | 信报 / 富途 | Yahoo Finance |
| 情绪源 | 雪球 / 东财股吧 | 雪球 / 富途 | Reddit / StockTwits |

---

## 🪖 三档研究深度

| 深度 | 耗时 | Agent 数 | 辩论 | 成本 | 适用 |
|------|------|---------|------|------|------|
| 🐇 `quick` | 30s-1m | 技术+新闻 | 无 | <¥0.04 | 日常盯盘 |
| 🦊 `standard`（默认） | 2-3m | 全部 4 个 | 1 轮 | <¥0.14 | 重要决策 |
| 🦅 `deep` | 5-8m | 全部 4 个 | 3 轮 + 反思 | <¥0.7 | 重大投资 |

---

## ⚖️ 跨市场对比（v0.5）

把 A 股 / 港股 / 美股放进**同一张表**，一条命令排出相对优劣：

```bash
alphalith compare 600519 0700.HK NVDA            # 终端表格
alphalith compare 600519 0700.HK NVDA --json     # JSON 输出
alphalith compare 600519 0700.HK NVDA --html cmp.html   # 自包含 HTML 对比页
alphalith compare 600519 0700.HK NVDA --depth standard  # 每个标的用更深档分析
```

对比维度（全部用百分比 / 标准化数值，跨市场可比）：

| 字段 | 含义 |
|---|---|
| `action` / `confidence` | 各标的最终决策与置信度 |
| `composite_score` | 排序分：`方向（buy +1 / hold 0 / sell −1）× 置信度 + 0.10 × 资金流信号 + 盈亏比微调（±0.05）` |
| `stop_pct` / `target_pct` | 距止损 / 止盈的百分比 |
| `risk_reward` | 盈亏比 = 每股止盈空间 ÷ 每股风险 |
| `breakeven_pct` | 买卖双边成本占比（A 股印花税、港股各项征费、美股 SEC/FINRA 费用统一计入） |
| `signal_score` | A 股资金流信号评分（龙虎榜 / 大宗交易 / 北向 / 解禁 / 板块热点） |

单个标的失败会记入 `errors`，不影响其余标的；默认 `quick` 深度，**不写入**决策日志。
测试套件已补齐为 698 项测试（`pytest -q`，行覆盖率 97%；marketplace / trading / docs 99-100%，lark / telegram / webhook / AES 均 100%）。

---

## 🔔 集成能力（v0.6）

### TradingView Webhook

零依赖接收服务（stdlib `http.server` + SQLite）：

```bash
alphalith webhook --port 8787 --secret my-pass \
  --telegram-token $TELEGRAM_BOT_TOKEN --telegram-chat-id $TELEGRAM_CHAT_ID
```

TradingView 告警的 **Webhook URL** 填：

```
http://<你的主机>:8787/webhook/tradingview?secret=my-pass
```

告警消息（JSON 模板，占位符由 TradingView 替换）：

```json
{"symbol":"{{ticker}}","action":"{{strategy.order.action}}","price":"{{close}}",
 "strategy":"{{strategy}}","interval":"{{interval}}","message":"{{strategy.order.comment}}"}
```

纯文本告警同样支持（`NASDAQ:NVDA buy @ 145.2`）：

| 环节 | 说明 |
|---|---|
| 代码映射 | `SSE:600519`→`600519.SS`、`SZSE:000001`→`000001.SZ`、`HKEX:700`→`0700.HK`、`NASDAQ:NVDA`→`NASDAQ:NVDA` |
| 鉴权 | `?secret=` / `X-Webhook-Secret` 请求头 / JSON `secret` 字段（`--secret` 开启） |
| 自动分析 | 默认触发 `analyze(symbol, depth=quick)`，`--no-analyze` 关闭 |
| 落库 | 全部告警写入 `~/.alphalith/webhook.db`，`GET /alerts?secret=...&limit=20` 查询 |
| 推送渠道 | Telegram（token + chat id）和/或 Lark/飞书（`--lark-webhook-url`，或应用凭证 + `--lark-receive-id`） |
| 端点 | `POST /webhook/tradingview`、`GET /health`、`GET /alerts` |

### Telegram Bot

```bash
alphalith telegram --token $TELEGRAM_BOT_TOKEN --chat-id 123456789
alphalith telegram --token $TELEGRAM_BOT_TOKEN --test   # 发送连通性测试
```

指令：`/analyze <标的> [quick|standard|deep]`、`/compare <标的1> <标的2> ...`、
`/backtest <标的> [策略]`、`/id`、`/help`。长轮询实现，无需公网 IP / 域名。
`--chat-id`（逗号分隔）可限制只响应指定会话，留空表示响应所有人。

### Lark / 飞书 Bot（v0.7）

同一份代码覆盖两个区域：`--domain feishu`（中国飞书，`open.feishu.cn`）与
`--domain lark`（国际版 Lark，`open.larksuite.com`）。两个命令共用同一组参数：
`alphalith feishu` 默认飞书域名，`alphalith lark` 默认国际版域名。

```bash
# 1) 应用机器人：事件订阅回调服务（接收 /analyze /compare /backtest /id /help）
alphalith feishu --app-id $FEISHU_APP_ID --app-secret $FEISHU_APP_SECRET \
  --verification-token $FEISHU_VERIFICATION_TOKEN --encrypt-key $FEISHU_ENCRYPT_KEY \
  --port 8788 [--card]

# 2) 自定义机器人 webhook：仅出站推送，无需应用凭证
alphalith feishu --webhook-url https://open.feishu.cn/open-apis/bot/v2/hook/xxxx \
  [--webhook-secret $FEISHU_WEBHOOK_SECRET] --test
alphalith lark --webhook-url https://open.larksuite.com/open-apis/bot/v2/hook/xxxx \
  --message "Alphalith 告警测试"

# 3) 应用机器人主动推送到会话 / 个人
alphalith feishu --app-id ... --app-secret ... --receive-id oc_xxxx --test
```

方式 1 需在开放平台「事件与回调 → 请求地址」填入
`http://<你的主机>:8788/lark/events`（别名 `/feishu/events`、`/events`），
订阅 `im.message.receive_v1`，并为应用开通消息权限（`im:message`、
`im:message:send_as_bot`）。

| 能力 | 说明 |
|---|---|
| 鉴权 | `/auth/v3/tenant_access_token/internal` 获取并缓存 token（到期前约 5 分钟刷新），遇到失效码自动强刷并重试一次 |
| 发送 | `POST /im/v1/messages?receive_id_type=…`，支持 `chat_id`（`oc_`）/`open_id`（`ou_`）/`union_id`（`on_`）/邮箱 自动识别；`--card` 可选交互卡片 |
| 自定义机器人 | 群 webhook `bot/v2/hook/...`，可选 HMAC-SHA256 签名（`--webhook-secret`），支持文本与卡片 |
| 事件校验 | `url_verification` challenge、`verification_token` 校验；配置 `--encrypt-key` 时校验 `X-Lark-Signature` + 时间戳/随机数 |
| 事件解密 | AES-256-CBC，`key=SHA256(encrypt_key)`、`iv=key[:16]`、PKCS#7，纯 Python 实现，无第三方加密依赖 |
| 接收事件 | `im.message.receive_v1`（兼容 v2.0 / v1.0 负载）、`text` 与富文本 `post`、去除 `@_user_N` 提及、忽略机器人自身消息 |
| 投递机制 | 回调先立即 200 应答，后台线程分析并回复；按 `message_id` 去重；`GET /health` 暴露统计 |
| 环境变量 | `FEISHU_APP_ID` / `LARK_APP_ID`、`…_APP_SECRET`、`…_RECEIVE_ID`、`…_WEBHOOK_URL`、`…_WEBHOOK_SECRET`、`…_VERIFICATION_TOKEN`、`…_ENCRYPT_KEY`、`LARK_DOMAIN` |

`alphalith webhook`（TradingView）除 Telegram 外，也可同时推送 Lark/飞书：
`--lark-webhook-url`（+ `--lark-webhook-secret`），或
`--lark-app-id` / `--lark-app-secret` / `--lark-receive-id`（+ `--lark-domain`）。

---

## 🛒 策略市场（v0.8）

三类策略，均可直接用于 `alphalith backtest --strategy <id>` 与 `alphalith trade run`：

| 类型 | 内容 | 说明 |
|---|---|---|
| `builtin` | `ma_cross`、`macd`、`rsi`、`bollinger`、`momentum`、`reversal` | 内置，无需安装 |
| `rule` | JSON 规则 DSL（`params` + `buy`/`sell` 条件树） | 不执行代码，适合安全分享 |
| `plugin` | manifest 内嵌 Python `decide(bars)` | 安装前请审阅代码 |

规则 DSL 支持 `all` / `any` / `not`、运算符 `> >= < <= == != between cross_above cross_below`，
以及指标 `sma ema rsi macd macd_signal macd_hist boll_upper boll_mid boll_lower vol_ratio
pct_change high_n low_n zscore`。

```bash
alphalith strategy list                       # 内置 + 6 个社区规则策略 + 远程 + 已安装
alphalith strategy search 放量 --json
alphalith strategy info golden_cross_volume
alphalith strategy install golden_cross_volume
alphalith strategy export golden_cross_volume --output packs/gcv.json   # alphalith-strategy/1 + SHA-256
alphalith strategy install --file packs/gcv.json
alphalith strategy rate golden_cross_volume --stars 5 --comment "稳健"
alphalith strategy refresh                    # 拉取 ALPHALITH_MARKETPLACE_URL 索引
```

社区策略以 `alphalith-strategy/1` 打包并带 SHA-256 校验和；评分保存在
`~/.alphalith/marketplace/ratings.json`；已安装策略位于 `~/.alphalith/marketplace/installed/`。

---

## 💼 模拟实盘交易（v1.0）

默认账户为**模拟盘**（本地 SQLite 记账，不涉及真实资金）。内置费用与规则模型：佣金万三（最低 5 元）、
A 股卖出印花税 0.05%、过户费 0.001%、5bp 滑点、A 股 100 股整数倍与 T+1。

```bash
alphalith trade init --account demo --cash 100000
alphalith trade buy 600519 --qty 100 --account demo
alphalith trade run 600519 0700.HK --strategy golden_cross_volume --account demo
alphalith trade run 600519 --strategy analyze         # 7 层 13 节点 AI 委员会信号
alphalith trade exits --account demo                  # 止损 / 止盈
alphalith trade summary --account demo --json
alphalith trade kill on                               # 熔断开关：禁止一切买入
alphalith trade config --set max_position_pct=0.2
```

风控：单票仓位上限、单日最大亏损、熔断开关、止损止盈、按 `trade_size_pct` 计算信号下单预算。
订单支持市价与限价（挂单 / 撤单）。

接入真实券商：实现 `alphalith.trading.Broker.submit_order` / `cancel_order`，或使用
`WebhookBroker` 把 JSON 订单 POST 到自建网关（`--broker-url`，可选 `X-Alphalith-Secret`）。
框架不内置任何券商凭证。

---

## 🌐 多语言文档站（v1.0）

文档源文件位于 `alphalith/docs_content/{zh,en,ja}/`，可生成零依赖静态站点：

```bash
alphalith docs --output site                 # site/index.html + site/{zh,en,ja}/{index,marketplace,trading}.html
alphalith docs --lang en --output site-en
```

---

## 🔌 LLM Providers

选择「供应商」→ 自动填入 API Base URL → 选择预设模型 → 或输入自定义模型 ID，三步完成配置。

| 供应商 | 最新模型 | 发布时间 |
|---|---|---|
| 🔥 **DeepSeek** | V4 Pro · V4 Flash | 2026.04 |
| ☁️ **阿里云百炼** | Qwen3.6 Max · Coder Plus · Omni | 2026.05 |
| 🌐 **OpenAI** | GPT-5.5 · GPT-5.6 Preview · o4-mini | 2026.04 |
| 🧠 **Anthropic Claude** | Opus 4.7 · Sonnet 4.6 | 2026.05 |
| ⭐ **Google Gemini** | 3.5 Flash · 3.1 Pro | 2026.06 |
| 🏛️ **智谱 GLM** | GLM-5.2 · Flash | 2026.06.13 |
| 🌙 **Kimi 月之暗面** | K2.7 Code · K2.6 | 2026.06.12 |
| 🌋 **火山方舟·豆包** | Pro 256K · Lite 128K | 2026 |
| 📘 **百度千帆** | ERNIE 4.5 · Speed | 2026 |
| 💻 **腾讯 Coding Plan** | Auto / GLM-5 / Kimi K2.5 / MiniMax M2.5 | 2026 |
| 🎫 **腾讯 Token Plan** | Auto / GLM-5.1 / Kimi K2.5 / MiniMax M2.7 | 2026 |
| 🚀 **腾讯 Hy Token Plan** | Hy3 Preview (295B MoE · 256K ctx) | 2026 |
| 🎯 **MiniMax** | MiniMax-M1 | 2026 |
| ⚡ **阶跃星辰** | Step 3.5 Flash | 2026 |
| 🔗 **硅基流动** | DS V4 Pro / Qwen3.6（国内直连代理） | — |

> 💡 海外供应商（OpenAI / Claude / Gemini）需代理或第三方中转。腾讯 Coding/Token Plan 提供固定月费编程订阅。支持**自定义模型 ID** 输入。

---

## 🛠 系统架构

```
┌────────────────────────────────────────────────────────────┐
│  CLI · Web GUI · Python API · 飞书/Telegram Bot            │
├────────────────────────────────────────────────────────────┤
│              慧投核心（多智能体投研委员会）                    │
│    数据路由 → 4 分析师 → 多空辩论 → 风控 → 决策              │
├────────────────────────────────────────────────────────────┤
│  数据: 新浪 · 腾讯 · 东财 · AkShare · yfinance              │
│  模型: DeepSeek · Qwen · Claude · Ollama（自动降级）        │
│  输出: JSON · Markdown · HTML · Webhook                     │
└────────────────────────────────────────────────────────────┘
```

---

## 📦 目录结构

```
alphalith/
├── alphalith/
│   ├── core.py          # analyze() 主入口
│   ├── comparison.py    # 跨市场 compare() + Markdown/HTML 渲染
│   ├── webhook.py       # TradingView Webhook 接收服务（HTTP + SQLite）
│   ├── telegram.py      # Telegram Bot（长轮询 + 指令 + 推送）
│   ├── lark.py          # Lark/飞书 Bot（应用机器人 + 自定义机器人 + 事件回调）
│   ├── marketplace.py   # 策略市场（规则 DSL + 插件 + 安装/导出/评分）
│   ├── trading.py       # 模拟/实盘交易引擎（订单、费用、T+1、风控、Broker 桥接）
│   ├── docs_site.py     # 多语言静态文档站点生成器（zh/en/ja）
│   ├── _aes.py          # 纯 Python AES-256-CBC 解密（加密事件）
│   ├── market.py        # 三市场识别 + 中文名解析
│   ├── data.py          # 行情/新闻/基本面统一 Provider
│   ├── rules.py         # A/HK/US 三市场规则引擎
│   ├── agents.py        # 4 分析师 + 多空辩论
│   ├── llm.py           # 降级链 + token 计数
│   ├── schema.py        # ADP v1.0 Decision dataclass
│   ├── backtest.py      # 回测引擎（7 策略 + 基准 + 风险指标）
│   ├── html_report.py   # HTML 可视化报告
│   ├── journal.py       # SQLite 决策日志
│   ├── report.py        # 文本报告渲染
│   ├── cli.py           # CLI 入口
│   ├── dashboard.py     # Dashboard 面板（行情 + 信号 + 热力图）
│   ├── watchlist.py     # 多列表自选股管理
│   ├── portfolio.py     # 持仓追踪 + 盈亏计算
│   ├── sentiment.py     # 多源舆情分析（6 内置 + 自定义源）
│   ├── alerts.py        # 价格/涨跌幅条件预警
│   ├── gui/
│   │   ├── __init__.py  # GUI HTTP 服务
│   │   └── app.html     # GUI 前端（单文件，CSS/JS 内联）
│   ├── docs/
│   │   └── CLI.md       # CLI 完整使用手册
│   └── tests/
├── pyproject.toml
├── LICENSE
└── README.md
```

---

## 🗺 路线图

- ✅ **v0.1** — CLI · 4 个 Agent · A 股规则 · DeepSeek
- ✅ **v0.2** — 港股 / 美股规则 · Web GUI · 多模型适配 · 策略回测
- ✅ **v0.3** — 自选股管理 · 持仓追踪 · 舆情情绪分析 · 预警通知 · 自定义数据源
- ✅ **v0.4.1** — 形势摘要 + 中立风控（7 层 13 节点）· 火山方舟 · 雪球/Reddit 情绪 · JSON 解析加固
- ✅ **v0.5** — 跨市场 `compare`（表格 / JSON / HTML）· 离线测试套件（94 项）· 补齐 Apache-2.0 LICENSE
- ✅ **v0.6** — TradingView Webhook（自动分析 + SQLite + Telegram 推送）· Telegram Bot（`/analyze` `/compare` `/backtest`）
- ✅ **v0.7** — Lark / 飞书 Bot（应用机器人 + 自定义机器人 + 加密事件回调）· Webhook → Lark/飞书 推送 · 200 项测试
- ✅ **v0.7.1** — 测试套件 200 → 634（覆盖率 49% → 97%；lark / telegram / webhook / AES 100%）· 修复 13 个真实 bug（相对导入、配置深拷贝、SSE 阻塞、CLI 遮蔽、信号评分字段错配、港股代码映射、LLM JSON 健壮性）
- ✅ **v0.8** — 策略市场：规则 DSL + 插件策略 · 6 个社区策略 · 打包导入导出（SHA-256 校验）· 评分 · 远程索引
- ✅ **v1.0** — 模拟实盘引擎（费用、T+1、风控、止损止盈、策略自动下单）· WebhookBroker 实盘桥接 · 社区策略包 · 中/英/日文档站 · 698 项测试

---

## 🤝 加入社区

- 📧 邮箱：hi@alphalith.ai
- 💬 Discord：[discord.gg/alphalith](https://discord.gg/alphalith)
- 🇨🇳 微信群：扫码加入（见官网）
- 🐦 Twitter：[@alphalith](https://twitter.com/alphalith)
- 📺 B 站：[慧投 Alphalith](https://space.bilibili.com/alphalith)

---

## ⚠️ 免责声明

慧投是**开源研究与教育工具**，不构成任何投资建议。投资有风险，过往表现不代表未来收益。使用风险请用户自行承担。本项目不对任何因使用本工具产生的损失负责。

---

<div align="center">

**⭐ 给项目点亮一颗星支持我们 ⭐**

Built with ❤️ by the Alphalith community
Apache License 2.0 · 阿尔法立石 · The Bedrock of AI-Driven Alpha

</div>
