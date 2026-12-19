# Strategy Marketplace (v0.8)

The marketplace lets strategies be discovered, installed, exported and rated like packages,
while staying completely dependency-free.

## Three kinds of strategies

- `builtin`: bundled technical strategies, no install needed: `ma_cross`, `macd`, `rsi`,
  `bollinger`, `momentum`, `reversal`.
- `rule`: declarative JSON DSL, no code execution, safe to distribute.
- `plugin`: Python source embedded in the manifest defining `decide(bars)`; trust the source first.

## Rule DSL

A rule strategy contains `params` and two condition trees, `rules.buy` and `rules.sell`:

```json
{
  "id": "my_trend",
  "name": "My Trend Strategy",
  "kind": "rule",
  "params": {"fast": 5, "slow": 20},
  "rules": {
    "buy": {"all": [
      {"left": {"indicator": "sma", "period": {"param": "fast"}}, "op": ">",
       "right": {"indicator": "sma", "period": {"param": "slow"}}}
    ]},
    "sell": {"any": [
      {"left": {"price": "close"}, "op": "cross_below",
       "right": {"indicator": "sma", "period": {"param": "slow"}}}
    ]}
  }
}
```

- Combinators: `{"all": [...]}`, `{"any": [...]}`, `{"not": {...}}`.
- Operators: `>`, `>=`, `<`, `<=`, `==`, `!=`, `between`, `cross_above`, `cross_below`.
- Expressions: numeric constants, `{"const": x}`, `{"param": "name"}`,
  `{"price": "open|high|low|close|volume"}`, `{"indicator": ...}`.
- Indicators: `sma`, `ema`, `rsi`, `macd`, `macd_signal`, `macd_hist`, `boll_upper`, `boll_mid`,
  `boll_lower`, `vol_ratio`, `pct_change`, `high_n`, `low_n`, `zscore`.
- Reference parameters with `{"param": "fast"}`; default confidence comes from manifest `confidence`.

When data is insufficient a condition is false; if buy and sell trigger together the result is `hold`.

## Community strategies

The bundled catalog ships six rule strategies: `golden_cross_volume`, `rsi_reversal`,
`boll_breakout`, `macd_cross`, `momentum_breakout`, `mean_reversion_z`.

## CLI cheat sheet

```bash
alphalith strategy list                      # all available strategies
alphalith strategy list --installed          # installed only
alphalith strategy search momentum --json    # keyword / tag search
alphalith strategy info golden_cross_volume  # manifest, rating, comments
alphalith strategy install golden_cross_volume
alphalith strategy install --file my_strategy.json --force
alphalith strategy uninstall golden_cross_volume
alphalith strategy export golden_cross_volume --output packs/gcv.json
alphalith strategy rate golden_cross_volume --stars 5 --comment "controlled drawdown"
alphalith strategy refresh                   # fetch ALPHALITH_MARKETPLACE_URL index
```

## Bundles, checksums and sharing

Exported files use the `alphalith-strategy/1` format:

```json
{"format": "alphalith-strategy/1", "manifest": {...}, "checksum": "sha256..."}
```

On install the SHA-256 of the canonical manifest JSON is recomputed when `checksum` is present;
a mismatch aborts the install. To share a strategy, send the JSON file and let others run
`alphalith strategy install --file <path>`.

## Remote index and ratings

Point `ALPHALITH_MARKETPLACE_URL` at a JSON endpoint returning `{"strategies": [manifest, ...]}`
then run `alphalith strategy refresh`; remote strategies appear in `list`, `search` and `install`.
Ratings are stored locally in `~/.alphalith/marketplace/ratings.json`; `strategy info` shows the
average score and latest comments.
