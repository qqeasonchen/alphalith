# Alphalith CLI 使用手册

> 命令行入口 `alphalith` 的所有子命令及完整用法。

---

## 安装与配置

```bash
git clone <repo> alphalith && cd alphalith
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
```

LLM Key（可选，不接也能跑 StubLLM 兜底）：

```bash
export DEEPSEEK_API_KEY=your-deepseek-key
```

---

## `analyze` — 单标的投研分析

```bash
alphalith analyze 茅台              # 中文名 → A 股
alphalith analyze 600519.SS         # A 股代码
alphalith analyze 0700.HK           # 港股
alphalith analyze NVDA              # 美股
alphalith analyze NVDA --depth deep # 多轮辩论（4 分析师 + 多空 + 风控）
```

参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `symbol` | (必填) | 标的代码 / 中文名 / 英文名 |
| `-d, --depth` | `standard` | `quick` / `standard` / `deep` |
| `--provider` | `sina` | 数据源 |
| `--model` | 系统配置 | 覆盖 LLM 模型 |

---

## `compare` — 跨市场多标的横向对比（v0.5）

```bash
alphalith compare 600519 0700.HK NVDA                 # 终端表格
alphalith compare 600519 0700.HK NVDA --json          # JSON 输出
alphalith compare 600519 0700.HK NVDA --html cmp.html # 自包含 HTML 对比页
alphalith compare 600519 0700.HK NVDA --depth standard
```

参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `symbols` | (必填) | 一个或多个标的，空格分隔，可混合 A股 / 港股 / 美股 |
| `-d, --depth` | `quick` | 每个标的的分析深度：`quick` / `standard` / `deep` |
| `--json` | 关 | 输出机器可读 JSON（含 `rows`、`errors`、`winner`） |
| `--html PATH` | — | 额外生成自包含 HTML 对比页 |
| `--no-save` | 关 | 兼容参数；`compare` 默认不写决策日志 |

输出列：排名 / 标的 / 市场 / 决策 / 置信度 / 综合分 / 价格 / 止损% / 止盈% / 盈亏比 / 成本% / 资金流信号。

- **综合分** = `方向（buy +1 / hold 0 / sell −1）× 置信度 + 0.10 × 资金流信号 + 盈亏比微调（±0.05 封顶）`
- **成本%**：买卖双边交易成本占成交额比例（A股 T+1、港股 T+0、美股 T+0 规则引擎统一计算）
- 某个标的识别/分析失败会记录到 `errors` 并继续对比其他标的；全部失败时退出码 `1`

---

## `analyze-batch` — 批量分析

```bash
alphalith analyze-batch 600519 0700.HK NVDA --depth quick
```

空格分隔多标的，串行执行，单个失败不阻塞后续。

---

## `backtest` — 策略回测

```bash
# 基础回测（均线策略，90 日数据，5 日持有窗口）
alphalith backtest 600519 --days 90 --horizon 5

# 指定策略
alphalith backtest 600519 --strategy rsi               # 单策略
alphalith backtest 600519 --days 30 --strategy llm     # LLM 决策器

# 输出 HTML 可视化报告
alphalith backtest 600519 --html report.html

# 双策略对比
alphalith backtest 600519 --compare rsi --html cmp.html
alphalith backtest 600519 --compare llm --html cmp.html
```

内置 7 策略：`ma_cross` / `macd` / `rsi` / `bollinger` / `momentum` / `reversal` / `llm`

---

## `dashboard` — 生成 Dashboard HTML

```bash
alphalith dashboard --symbols 600519,0700.HK,NVDA --output dashboard.html
```

生成自包含 HTML 面板，含行情卡片、策略信号矩阵、回测热力图、决策时间线。

---

## `history` — 决策历史

```bash
alphalith history --limit 20               # 最近 20 条
alphalith history --symbol 600519 --limit 10 # 按标的筛选
```

---

## `review` — 审查统计

```bash
alphalith review              # 全局统计
alphalith review --days 30    # 近 30 日
```

输出：买入/卖出/持仓次数 + 胜率 + 平均置信度。

---

## `gui` — 启动 GUI 工作台

```bash
alphalith gui                    # 默认 8888 端口
alphalith gui --port 3000        # 自定义端口
alphalith gui --no-browser       # 仅启动服务不打开浏览器
```

> GUI 功能详见 [README](../README.md#-gui-投研工作台)。

---

## `webhook` — TradingView Webhook 接收服务（v0.6）

```bash
alphalith webhook --port 8787 --secret my-pass
alphalith webhook --port 8787 --secret my-pass --no-analyze
alphalith webhook --telegram-token $TG_TOKEN --telegram-chat-id $TG_CHAT --persist
```

参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--host` | `127.0.0.1` | 监听地址（需公网访问可设 `0.0.0.0`） |
| `--port` | `8787` | 监听端口 |
| `--secret` | `$TRADINGVIEW_WEBHOOK_SECRET` | 校验密钥；空 = 不校验。支持 `?secret=`、`X-Webhook-Secret`、JSON `secret` |
| `--depth` | `quick` | 告警触发分析深度 |
| `--no-analyze` | 关 | 只落库/转发，不自动分析 |
| `--persist` | 关 | 自动分析产生的 Decision 写入决策日志 |
| `--telegram-token` | `$TELEGRAM_BOT_TOKEN` | 配置后告警推送到 Telegram |
| `--telegram-chat-id` | `$TELEGRAM_CHAT_ID` | Telegram 推送目标 |

端点与负载：

- `POST /webhook/tradingview`（别名 `/webhook`、`/api/webhook/tradingview`）
  - JSON 告警：`{"symbol":"{{ticker}}","action":"{{strategy.order.action}}","price":"{{close}}",...}`
  - 纯文本告警：`NASDAQ:NVDA buy @ 145.2`
  - 代码映射：`SSE:`/`SZSE:` → A股、`HKEX:` → 港股、`NASDAQ:`/`NYSE:` → 美股
  - 返回：`{"ok":true,"id":"WH-...","event":{...},"analysis":{...},"notify":true}`
  - 失败：缺标的/不支持的交易所/空请求体 → `400`；secret 不匹配 → `401`
- `GET /health` → 服务状态与版本
- `GET /alerts?limit=20&symbol=600519.SS` → 最近告警记录（配了 secret 同样校验）

告警存储：`~/.alphalith/webhook.db`（可用 `ALPHALITH_WEBHOOK_DB_PATH` 覆盖）。

---

## `telegram` — Telegram Bot（v0.6）

```bash
alphalith telegram --token $TELEGRAM_BOT_TOKEN --chat-id 123456789
alphalith telegram --token $TELEGRAM_BOT_TOKEN --test        # 发测试消息
alphalith telegram --token $TELEGRAM_BOT_TOKEN --once        # 处理一轮更新
```

参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--token` | `$TELEGRAM_BOT_TOKEN` | Bot Token（@BotFather 获取） |
| `--chat-id` | `$TELEGRAM_CHAT_ID` | 允许的会话白名单，逗号分隔；留空 = 响应所有人 |
| `--test` | 关 | 向 `--chat-id` 发送连通性测试消息后退出 |
| `--once` | 关 | 只拉取处理一轮待办更新后退出（适合 cron / 自检） |

Bot 指令：

| 指令 | 说明 |
|---|---|
| `/analyze <标的> [quick\|standard\|deep]` | 7 层 13 节点投研分析（默认 quick） |
| `/compare <标的1> <标的2> ...` | 跨市场对比（quick 深度） |
| `/backtest <标的> [策略]` | 策略回测（默认 ma_cross） |
| `/id` | 返回当前 chat id（用于配置白名单） |
| `/help` / `/start` | 指令帮助 |
