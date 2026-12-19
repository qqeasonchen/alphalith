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

> GUI 页面：投研分析 / 策略回测 / 策略市场（v0.8）/ 投研面板 / 决策历史 / 对比分析 / 自选股 / 持仓追踪 / 模拟实盘（v1.0）/ 舆情分析 / 预警通知 / 文档中心（zh·en·ja，v1.0）/ 系统配置。
> GUI 页面：投研分析 / 策略回测 / 策略市场（v0.8）/ 投研面板 / 决策历史 / 对比分析 / 自选股 / 持仓追踪 / 模拟实盘（v1.0）/ 舆情分析 / 预警通知 / 文档中心（zh·en·ja，v1.0）/ 系统配置。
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
| `--lark-webhook-url` | `$LARK_WEBHOOK_URL` / `$FEISHU_WEBHOOK_URL` | Lark/飞书自定义机器人 webhook（群机器人） |
| `--lark-webhook-secret` | `$LARK_WEBHOOK_SECRET` / `$FEISHU_WEBHOOK_SECRET` | 自定义机器人签名密钥（可选） |
| `--lark-app-id` | `$LARK_APP_ID` / `$FEISHU_APP_ID` | 应用机器人 App ID（与 secret + receive-id 配合） |
| `--lark-app-secret` | `$LARK_APP_SECRET` / `$FEISHU_APP_SECRET` | 应用机器人 App Secret |
| `--lark-receive-id` | `$LARK_RECEIVE_ID` / `$FEISHU_RECEIVE_ID` | 应用机器人推送目标（`oc_` / `ou_` / 邮箱） |
| `--lark-domain` | `feishu` | 区域域名：`feishu`（飞书）/ `lark`（Lark 国际版） |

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

---

## `lark` / `feishu` — Lark / 飞书 Bot（v0.7）

同一模块 `alphalith/lark.py` 同时支持两个区域：

| 命令 | 默认区域 | API Base |
|---|---|---|
| `alphalith feishu` | 中国飞书 | `https://open.feishu.cn/open-apis` |
| `alphalith lark` | 国际版 Lark | `https://open.larksuite.com/open-apis` |

可用 `--domain feishu|lark`（或 `LARK_DOMAIN` / `FEISHU_DOMAIN`）显式覆盖。

```bash
# 应用机器人：启动事件回调服务（接收指令）
alphalith feishu --app-id $FEISHU_APP_ID --app-secret $FEISHU_APP_SECRET \
  --verification-token $FEISHU_VERIFICATION_TOKEN --encrypt-key $FEISHU_ENCRYPT_KEY \
  --port 8788 [--card]

# 自定义机器人：仅出站推送
alphalith feishu --webhook-url https://open.feishu.cn/open-apis/bot/v2/hook/xxxx \
  [--webhook-secret $FEISHU_WEBHOOK_SECRET] --test
alphalith lark --webhook-url https://open.larksuite.com/open-apis/bot/v2/hook/xxxx \
  --message "hello"

# 应用机器人：主动推送到指定会话 / 用户
alphalith feishu --app-id ... --app-secret ... --receive-id oc_xxxx --test
```

参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--domain` | 按命令（`lark`→lark，`feishu`→feishu） | `feishu` 或 `lark` |
| `--app-id` | `$LARK_APP_ID` / `$FEISHU_APP_ID` | 应用 App ID |
| `--app-secret` | `$LARK_APP_SECRET` / `$FEISHU_APP_SECRET` | 应用 App Secret |
| `--receive-id` | `$LARK_RECEIVE_ID` / `$FEISHU_RECEIVE_ID` | 推送目标：`oc_`→chat_id、`ou_`→open_id、`on_`→union_id、含 `@`→email |
| `--receive-id-type` | 自动判断 | 显式指定 `chat_id` / `open_id` / `union_id` / `user_id` / `email` |
| `--webhook-url` | `$LARK_WEBHOOK_URL` / `$FEISHU_WEBHOOK_URL` | 自定义机器人 webhook（无需 app 凭证） |
| `--webhook-secret` | `$LARK_WEBHOOK_SECRET` / `$FEISHU_WEBHOOK_SECRET` | 自定义机器人签名密钥 |
| `--verification-token` | `$LARK_VERIFICATION_TOKEN` / `$FEISHU_VERIFICATION_TOKEN` | 事件订阅 Verification Token |
| `--encrypt-key` | `$LARK_ENCRYPT_KEY` / `$FEISHU_ENCRYPT_KEY` | 事件订阅 Encrypt Key（开启加密时填写） |
| `--host` / `--port` | `127.0.0.1` / `8788` | 事件回调监听地址与端口 |
| `--card` | 关 | 指令回复使用交互卡片（`interactive`） |
| `--test` | 关 | 发送测试消息后退出 |
| `--message TEXT` | 无 | 推送一条自定义消息后退出 |

事件回调（配置 `--app-id`/`--app-secret` 后默认启动）：

- 请求地址：`POST /lark/events`（别名 `/feishu/events`、`/events`、`/lark/event`、`/feishu/event`、`/webhook/lark`、`/webhook/feishu`）
- 健康检查：`GET /health`
- 开放平台配置：事件与回调 → 请求地址填 `http://<host>:8788/lark/events`，订阅 `im.message.receive_v1`
- 支持 `url_verification` challenge、`verification_token` 校验、`X-Lark-Signature` 签名校验、AES-256-CBC 加密事件解密
- 先 200 应答再后台线程分析，`message_id` 去重；忽略机器人自身消息；指令与 Telegram 一致：

| 指令 | 说明 |
|---|---|
| `/analyze <标的> [quick\|standard\|deep]` | 7 层 13 节点投研分析 |
| `/compare <标的1> <标的2> ...` | 跨市场对比 |
| `/backtest <标的> [策略]` | 策略回测 |
| `/id` | 返回当前 chat id |
| `/help` / `/start` | 指令帮助 |

## `strategy` — 策略市场（v0.8）

```bash
alphalith strategy list                     # 内置 + 社区 + 远程 + 已安装
alphalith strategy list --installed --json
alphalith strategy search 放量 [--tag trend] [--source community]
alphalith strategy info golden_cross_volume [--json]
alphalith strategy install golden_cross_volume [--force]
alphalith strategy install --file my_strategy.json [--force]
alphalith strategy export golden_cross_volume --output packs/gcv.json
alphalith strategy rate golden_cross_volume --stars 5 --comment "稳健"
alphalith strategy uninstall golden_cross_volume
alphalith strategy refresh                  # 拉取 ALPHALITH_MARKETPLACE_URL 远程索引
```

导出的策略包格式为 `alphalith-strategy/1`，带 SHA-256 校验和；安装校验失败会拒绝导入。
规则 DSL、指标列表与社区策略说明见 `alphalith docs` 生成的 marketplace 页面。

## `trade` — 模拟实盘交易（v1.0）

```bash
alphalith trade init --account demo --cash 100000
alphalith trade summary --account demo [--json]
alphalith trade buy 600519 --qty 100 --account demo [--price 1587] [--limit 1580]
alphalith trade sell 600519 --qty 100 --account demo
alphalith trade orders --account demo [--recent 20] [--json]
alphalith trade positions --account demo [--json]
alphalith trade run 600519 0700.HK --strategy golden_cross_volume --account demo
alphalith trade run 600519 --strategy analyze --account demo
alphalith trade exits --account demo
alphalith trade kill on|off
alphalith trade config [--set key=value ...] [--json]
```

默认使用模拟盘（SQLite 记账）；`--broker-url URL` 改为通过 `WebhookBroker` 把订单 POST 到自建券商网关。
费用、风控与配置项说明见 `alphalith docs` 生成的 trading 页面。

## `docs` — 多语言文档站点（v1.0）

```bash
alphalith docs --output site                # zh / en / ja 全量
alphalith docs --lang en --output site-en   # 单语言
```

生成 `site/index.html` 与 `site/<lang>/{index,marketplace,trading}.html`，纯静态无外部依赖。
