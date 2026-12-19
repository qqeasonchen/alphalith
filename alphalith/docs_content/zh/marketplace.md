# 策略市场（v0.8）

策略市场让策略像包一样被检索、安装、导出和评分，同时保持零第三方依赖。

## 三类策略

- `builtin`：内置技术策略，无需安装：`ma_cross`、`macd`、`rsi`、`bollinger`、`momentum`、`reversal`。
- `rule`：声明式规则 DSL（纯 JSON），不执行代码，适合安全分发。
- `plugin`：manifest 内嵌 Python 源码，定义 `decide(bars)`，适合复杂逻辑（需信任来源）。

## 规则 DSL

一个规则策略包含 `params` 与 `rules.buy` / `rules.sell` 两个条件树：

```json
{
  "id": "my_trend",
  "name": "我的趋势策略",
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

- 条件组合：`{"all": [...]}`、`{"any": [...]}`、`{"not": {...}}`。
- 比较运算 `op`：`>`、`>=`、`<`、`<=`、`==`、`!=`、`between`、`cross_above`、`cross_below`。
- 表达式：数字常量、`{"const": x}`、`{"param": "name"}`、`{"price": "open|high|low|close|volume"}`、`{"indicator": ...}`。
- 指标：`sma`、`ema`、`rsi`、`macd`、`macd_signal`、`macd_hist`、`boll_upper`、`boll_mid`、`boll_lower`、`vol_ratio`、`pct_change`、`high_n`、`low_n`、`zscore`。
- 参数可以写成 `{"param": "fast"}`，默认置信度由 manifest 的 `confidence` 指定。

数据不足时条件判为不成立；`buy` 与 `sell` 同时成立时输出 `hold`。

## 社区策略示例

内置目录已附带 6 个规则策略：`golden_cross_volume`（金叉放量确认）、`rsi_reversal`（RSI 超卖反弹）、`boll_breakout`（布林带突破）、`macd_cross`（MACD 金叉死叉）、`momentum_breakout`（动量新高突破）、`mean_reversion_z`（Z-Score 均值回归）。

## CLI 速查

```bash
alphalith strategy list                      # 全部可用策略（内置 + 社区 + 远程 + 已安装）
alphalith strategy list --installed          # 只看已安装
alphalith strategy search 动量 --json        # 关键词 / 标签搜索
alphalith strategy info golden_cross_volume  # manifest、评分与评论
alphalith strategy install golden_cross_volume
alphalith strategy install --file my_strategy.json --force
alphalith strategy uninstall golden_cross_volume
alphalith strategy export golden_cross_volume --output packs/gcv.json
alphalith strategy rate golden_cross_volume --stars 5 --comment "回撤可控"
alphalith strategy refresh                   # 拉取 ALPHALITH_MARKETPLACE_URL 远程索引
```

## 打包、校验与共享

导出的文件是 `alphalith-strategy/1` 格式：

```json
{"format": "alphalith-strategy/1", "manifest": {...}, "checksum": "sha256..."}
```

安装时若存在 `checksum` 会重新计算规范化 JSON 的 SHA-256，不匹配则拒绝安装。
分享策略只需发送该 JSON 文件，对方用 `strategy install --file <path>` 安装。

## 远程索引与评分

设置 `ALPHALITH_MARKETPLACE_URL` 指向一个返回 `{"strategies": [manifest, ...]}` 的 JSON 地址，
执行 `alphalith strategy refresh` 后即可在 `list` / `search` / `install` 中看到远程策略。
评分保存在本地 `~/.alphalith/marketplace/ratings.json`，`strategy info` 会显示平均分与最新评论。
