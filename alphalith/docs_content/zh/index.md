# Alphalith 慧投 — 总览与快速开始

Alphalith 是一个**零第三方依赖**的多智能体 LLM 投研框架，覆盖 A 股 / 港股 / 美股。
v0.8 引入策略市场，v1.0 补充模拟实盘交易框架与多语言文档站点。

## v1.0 新能力

- **策略市场（v0.8）**：内置 6 个技术策略 + 6 个社区规则策略；支持规则 DSL、Python 插件、安装/卸载、导入导出（带校验和）、社区评分、远程索引。
- **模拟实盘（v1.0）**：SQLite 记账的纸面交易引擎，含市价/限价单、佣金/印花税/滑点、A 股 100 股整数倍与 T+1、仓位/单日亏损/熔断风控、止损止盈、策略信号自动下单。
- **社区策略**：`alphalith-strategy/1` 打包格式、SHA-256 校验、远程注册表 `ALPHALITH_MARKETPLACE_URL`。
- **实盘桥接**：`Broker` 抽象接口与 `WebhookBroker`（HTTP JSON 网关，可对接 QMT / PTrade / IBKR / Futu 等自建网关）。
- **多语言文档**：简体中文 / English / 日本語，由 `alphalith docs` 生成零依赖静态站点。

## 安装

```bash
pip install -e .
# 可选数据源
pip install -e ".[data]"
```

Python 3.10+，核心功能只用标准库（`urllib` / `sqlite3` / `http.server`）。

## 快速开始

```bash
# 1) 单标的 AI 投研（无 API Key 自动降级为 StubLLM）
alphalith analyze 600519 --depth quick --no-save

# 2) 跨市场对比
alphalith compare 600519 0700.HK NVDA --depth quick --json

# 3) 策略市场：浏览 / 搜索 / 安装 / 评分
alphalith strategy list
alphalith strategy search 放量
alphalith strategy install golden_cross_volume
alphalith strategy rate golden_cross_volume --stars 5 --comment "稳健"

# 4) 用市场策略回测
alphalith backtest 600519 --days 90 --strategy golden_cross_volume

# 5) 模拟盘：开户 → 下单 → 策略自动交易 → 查看账户
alphalith trade init --account demo --cash 100000
alphalith trade buy 600519 --qty 100 --account demo
alphalith trade run 600519 0700.HK --strategy golden_cross_volume --account demo
alphalith trade summary --account demo

# 6) 生成多语言文档站点
alphalith docs --output site
```

## 环境变量

- `DEEPSEEK_API_KEY` / `VOLCANO_API_KEY`：LLM 凭证（不配置则使用 StubLLM）
- `ALPHALITH_DB_PATH`：决策日志等 SQLite 根路径（自动隔离 `store.db` / `marketplace/` / `trading.db`）
- `ALPHALITH_MARKET_DIR`：策略市场安装目录（默认 `~/.alphalith/marketplace`）
- `ALPHALITH_MARKETPLACE_URL`：远程社区策略索引地址
- `ALPHALITH_TRADE_DB_PATH`：模拟盘数据库（默认 `~/.alphalith/trading.db`）

## 风险声明

Alphalith 仅用于研究与教学，不构成投资建议。策略市场中的社区策略由第三方提交，
请自行审阅规则或插件代码后再使用。模拟盘不承担真实资金风险；接入真实券商前请充分测试网关与风控。
