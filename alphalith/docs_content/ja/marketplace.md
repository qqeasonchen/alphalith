# ストラテジーマーケット（v0.8）

ストラテジーをパッケージのように検索・導入・配布・評価できる仕組みです。外部依存は不要です。

## 3 種類の戦略

- `builtin`：内蔵テクニカル戦略。導入不要：`ma_cross`、`macd`、`rsi`、`bollinger`、`momentum`、`reversal`。
- `rule`：宣言的ルール DSL（JSON）。コードを実行しないため安全に配布できます。
- `plugin`：manifest に Python ソースを埋め込み `decide(bars)` を定義。複雑なロジック向け（提供元を信頼すること）。

## ルール DSL

ルール戦略は `params` と `rules.buy` / `rules.sell` の条件ツリーを持ちます：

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

- 組み合わせ：`{"all": [...]}`、`{"any": [...]}`、`{"not": {...}}`。
- 演算子 `op`：`>`、`>=`、`<`、`<=`、`==`、`!=`、`between`、`cross_above`、`cross_below`。
- 式：数値定数、`{"const": x}`、`{"param": "name"}`、`{"price": "open|high|low|close|volume"}`、`{"indicator": ...}`。
- 指標：`sma`、`ema`、`rsi`、`macd`、`macd_signal`、`macd_hist`、`boll_upper`、`boll_mid`、`boll_lower`、`vol_ratio`、`pct_change`、`high_n`、`low_n`、`zscore`。
- パラメータは `{"param": "fast"}` で参照。既定の信頼度は manifest の `confidence` です。

データ不足の条件は不成立になります。buy と sell が同時に成立した場合は `hold` を返します。

## コミュニティ戦略

内蔵カタログには 6 つのルール戦略があります：`golden_cross_volume`、`rsi_reversal`、`boll_breakout`、
`macd_cross`、`momentum_breakout`、`mean_reversion_z`。

## CLI チートシート

```bash
alphalith strategy list                      # 利用可能な全戦略
alphalith strategy list --installed          # 導入済みのみ
alphalith strategy search momentum --json    # キーワード / タグ検索
alphalith strategy info golden_cross_volume  # manifest・評価・コメント
alphalith strategy install golden_cross_volume
alphalith strategy install --file my_strategy.json --force
alphalith strategy uninstall golden_cross_volume
alphalith strategy export golden_cross_volume --output packs/gcv.json
alphalith strategy rate golden_cross_volume --stars 5 --comment "good"
alphalith strategy refresh                   # ALPHALITH_MARKETPLACE_URL を取得
```

## バンドル・チェックサム・共有

エクスポート形式は `alphalith-strategy/1` です：

```json
{"format": "alphalith-strategy/1", "manifest": {...}, "checksum": "sha256..."}
```

インストール時に `checksum` があれば正規化 JSON の SHA-256 を再計算し、不一致なら拒否します。
共有は JSON ファイルを渡し、相手が `alphalith strategy install --file <path>` を実行します。

## リモートインデックスと評価

`ALPHALITH_MARKETPLACE_URL` に `{"strategies": [manifest, ...]}` を返す JSON を設定し、
`alphalith strategy refresh` を実行すると `list` / `search` / `install` に反映されます。
評価は `~/.alphalith/marketplace/ratings.json` に保存され、`strategy info` で平均と最新コメントを表示します。
