# Alphalith — Overview & Quick Start

Alphalith is a **zero-dependency** multi-agent LLM investment research framework covering
A-shares, Hong Kong and US equities. v0.8 adds the Strategy Marketplace; v1.0 adds a
paper/live trading framework and a multilingual documentation site.

## What's new in v1.0

- **Strategy Marketplace (v0.8)**: 6 built-in technical strategies + 6 community rule strategies;
  rule DSL, Python plugins, install/uninstall, export/import with checksums, ratings, remote index.
- **Paper trading (v1.0)**: SQLite-backed trading engine with market/limit orders,
  commission/stamp duty/slippage, A-share 100-share lots and T+1, position/daily-loss/kill-switch
  risk limits, stop-loss/take-profit and automatic execution of strategy signals.
- **Community strategies**: `alphalith-strategy/1` bundle format, SHA-256 checksums and a remote
  registry via `ALPHALITH_MARKETPLACE_URL`.
- **Broker bridge**: a `Broker` interface and `WebhookBroker` (HTTP JSON gateway) to connect
  your own bridge to QMT / PTrade / IBKR / Futu or any broker SDK.
- **Multilingual docs**: Simplified Chinese / English / Japanese, built as a static site by
  `alphalith docs`.

## Install

```bash
pip install -e .
# optional market data extras
pip install -e ".[data]"
```

Python 3.10+; the core only uses the standard library (`urllib`, `sqlite3`, `http.server`).

## Quick start

```bash
# 1) Single-symbol AI research (falls back to StubLLM without API keys)
alphalith analyze 600519 --depth quick --no-save

# 2) Cross-market comparison
alphalith compare 600519 0700.HK NVDA --depth quick --json

# 3) Marketplace: browse / search / install / rate
alphalith strategy list
alphalith strategy search breakout
alphalith strategy install golden_cross_volume
alphalith strategy rate golden_cross_volume --stars 5 --comment "steady"

# 4) Backtest with a marketplace strategy
alphalith backtest 600519 --days 90 --strategy golden_cross_volume

# 5) Paper trading: account -> order -> strategy signals -> summary
alphalith trade init --account demo --cash 100000
alphalith trade buy 600519 --qty 100 --account demo
alphalith trade run 600519 0700.HK --strategy golden_cross_volume --account demo
alphalith trade summary --account demo

# 6) Build the multilingual docs site
alphalith docs --output site
```

## Environment variables

- `DEEPSEEK_API_KEY` / `VOLCANO_API_KEY`: LLM credentials (StubLLM is used when absent)
- `ALPHALITH_DB_PATH`: base SQLite location (also isolates `store.db` / `marketplace/` / `trading.db`)
- `ALPHALITH_MARKET_DIR`: installed strategy directory (default `~/.alphalith/marketplace`)
- `ALPHALITH_MARKETPLACE_URL`: remote community strategy index URL
- `ALPHALITH_TRADE_DB_PATH`: paper trading database (default `~/.alphalith/trading.db`)

## Disclaimer

Alphalith is for research and education only and is not investment advice. Community strategies
are third-party content: review rule or plugin code before use. Paper trading involves no real
capital; fully test your broker gateway and risk limits before going live.
