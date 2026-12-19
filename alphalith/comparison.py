"""
Cross-market comparison — v0.5 跨市场多标的横向对比。

把 A 股 / 港股 / 美股标的放在同一张表里比较：
  - 决策方向与置信度（buy / hold / sell）
  - 跨市场可比的百分比指标：止损距离、止盈距离、盈亏比、交易成本（breakeven）
  - A 股专属资金流信号评分（signal_score_total）
  - 综合排序分 composite_score（数值越大越值得关注）

综合排序分公式（便于解释、可测试）：
    direction = buy: +1.0 | hold: 0.0 | sell: -1.0
    composite = direction × confidence
                + 0.10 × signal_score_total        （无资金流评分时按 0）
                + 风险收益微调（仅方向非 hold 时生效，±0.05 封顶）

用法：
    from alphalith import compare
    result = compare(["600519", "0700.HK", "NVDA"], depth="quick")
    print(result.to_markdown())
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Optional

from .core import analyze
from .market import Market, UnknownSymbolError

MARKET_LABEL = {
    "a_stock": "🇨🇳 A股",
    "hk_stock": "🇭🇰 港股",
    "us_stock": "🇺🇸 美股",
}
CURRENCY_SYM = {"CNY": "¥", "HKD": "HK$", "USD": "$"}
ACTION_LABEL = {"buy": "买入", "hold": "持有", "sell": "卖出"}
DIRECTION = {"buy": 1.0, "hold": 0.0, "sell": -1.0}


@dataclass
class CompareRow:
    """单个标的在横向对比中的一行数据。"""

    input_symbol: str
    symbol: str = ""
    market: str = ""
    currency: str = ""
    action: str = "hold"
    confidence: float = 0.0
    entry_price: float = 0.0
    stop_loss: float = 0.0
    take_profit: float = 0.0
    stop_pct: float = 0.0          # 止损距离（百分比，负数）
    target_pct: float = 0.0        # 止盈距离（百分比，正数）
    risk_reward: float = 0.0       # 盈亏比 = 止盈距离 / 止损距离
    fees_total: float = 0.0
    breakeven_pct: float = 0.0     # 盈亏平衡涨幅（%）
    suggested_shares: int = 0
    signal_score: Optional[float] = None
    composite_score: float = 0.0
    rank: int = 0
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["ok"] = self.ok
        return d


@dataclass
class CompareResult:
    """跨市场对比结果。"""

    rows: list[CompareRow] = field(default_factory=list)
    errors: list[dict[str, str]] = field(default_factory=list)
    depth: str = "quick"
    winner: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "depth": self.depth,
            "winner": self.winner,
            "rows": [r.to_dict() for r in self.rows],
            "errors": list(self.errors),
        }

    def to_markdown(self) -> str:
        return render_compare_markdown(self)


def _build_row(symbol: str, d: Any) -> CompareRow:
    """把 analyze() 产出的 Decision 转成跨市场可比的 CompareRow。"""
    entry = float(d.entry_price or 0.0)
    stop = float(d.stop_loss or 0.0)
    target = float(d.take_profit or 0.0)
    stop_pct = (stop - entry) / entry * 100 if entry else 0.0
    target_pct = (target - entry) / entry * 100 if entry else 0.0
    risk_per_share = entry - stop
    reward_per_share = target - entry
    risk_reward = (
        reward_per_share / risk_per_share if risk_per_share > 0 else 0.0
    )
    extra = d.extra or {}
    signal_raw = extra.get("signal_score_total")
    signal_score = float(signal_raw) if signal_raw is not None else None

    direction = DIRECTION.get(d.action, 0.0)
    composite = direction * float(d.confidence)
    if signal_score is not None:
        composite += 0.10 * signal_score
    if direction != 0.0:
        composite += max(-0.05, min(0.05, (risk_reward - 1.0) * 0.05))

    return CompareRow(
        input_symbol=symbol,
        symbol=d.symbol,
        market=d.market.value if hasattr(d.market, "value") else str(d.market),
        currency=d.currency,
        action=d.action,
        confidence=float(d.confidence),
        entry_price=entry,
        stop_loss=stop,
        take_profit=target,
        stop_pct=round(stop_pct, 4),
        target_pct=round(target_pct, 4),
        risk_reward=round(risk_reward, 4),
        fees_total=float(d.fees.total),
        breakeven_pct=float(d.fees.breakeven_pct),
        suggested_shares=int(d.suggested_shares),
        signal_score=signal_score,
        composite_score=round(composite, 4),
    )


def _rank(rows: list[CompareRow]) -> list[CompareRow]:
    """按综合排序分降序；同分按置信度降序，再按代码升序保证确定性。"""
    ordered = sorted(
        rows,
        key=lambda r: (-r.composite_score, -r.confidence, r.symbol),
    )
    for i, r in enumerate(ordered, 1):
        r.rank = i
    return ordered


def compare(
    symbols: list[str],
    depth: str = "quick",
    persist: bool = False,
    progress_cb: Optional[Callable[[str, int, int], None]] = None,
) -> CompareResult:
    """跨市场多标的横向对比。

    Args:
        symbols: 标的列表（可混合 A 股 / 港股 / 美股，如 ["600519", "0700.HK", "NVDA"]）
        depth: 每个标的的分析深度（quick / standard / deep）
        persist: 是否把每个 Decision 写入决策日志（默认 False，避免对比污染日志）
        progress_cb: 进度回调 (symbol, index, total)

    Returns:
        CompareResult（含按 composite_score 排序的 rows 与失败明细 errors）
    """
    if not symbols:
        raise ValueError("compare() 至少需要一个标的")

    total = len(symbols)
    rows: list[CompareRow] = []
    errors: list[dict[str, str]] = []

    for i, raw in enumerate(symbols, 1):
        sym = (raw or "").strip()
        if progress_cb:
            progress_cb(sym, i, total)
        if not sym:
            errors.append({"input": raw, "error": "空标的"})
            continue
        try:
            d = analyze(sym, depth=depth, persist=persist)
        except UnknownSymbolError as e:
            errors.append({"input": sym, "error": str(e)})
            continue
        except Exception as e:  # 单个标的失败不阻塞其余对比
            errors.append({"input": sym, "error": f"{type(e).__name__}: {e}"})
            continue
        rows.append(_build_row(sym, d))

    ranked = _rank(rows)
    return CompareResult(
        rows=ranked,
        errors=errors,
        depth=depth,
        winner=ranked[0].symbol if ranked else None,
    )


# ─────────────────────────── 渲染 ───────────────────────────
def render_compare_markdown(res: CompareResult) -> str:
    """Markdown 对比表（CLI 默认输出，也可直接粘贴到报告）。"""
    if not res.rows and not res.errors:
        return "（无可对比标的）"

    lines: list[str] = []
    lines.append("# 🪨 Alphalith 跨市场对比 · Cross-Market Compare")
    lines.append("")
    lines.append(f"深度：`{res.depth}`　标的数：{len(res.rows)}　失败：{len(res.errors)}")
    lines.append("")

    if res.rows:
        lines.append(
            "| 排名 | 标的 | 市场 | 决策 | 置信度 | 综合分 | 价格 | 止损% | 止盈% | 盈亏比 | 成本% | 资金流信号 |"
        )
        lines.append(
            "|---:|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"
        )
        for r in res.rows:
            cur = CURRENCY_SYM.get(r.currency, "")
            flag = MARKET_LABEL.get(r.market, r.market)
            act = ACTION_LABEL.get(r.action, r.action)
            if r.signal_score is None:
                sig = "—"
            else:
                sig = f"{r.signal_score:+.2f}"
            lines.append(
                f"| {r.rank} | `{r.symbol}` | {flag} | **{act}** | {r.confidence:.0%} "
                f"| {r.composite_score:+.3f} | {cur}{r.entry_price:,.2f} "
                f"| {r.stop_pct:+.2f}% | {r.target_pct:+.2f}% | {r.risk_reward:.2f} "
                f"| {r.breakeven_pct:.3f}% | {sig} |"
            )
        lines.append("")
        if res.winner:
            top = res.rows[0]
            lines.append(
                f"🏆 **相对最优**：`{top.symbol}`（{MARKET_LABEL.get(top.market, top.market)}，"
                f"{ACTION_LABEL.get(top.action, top.action)}，综合分 {top.composite_score:+.3f}）"
            )
            lines.append("")
        lines.append("> 综合分 = 方向(buy +1 / hold 0 / sell -1) × 置信度 "
                     "+ 0.10 × 资金流信号 + 盈亏比微调(±0.05)。仅用于横向排序参考，不构成投资建议。")
        lines.append("")

    if res.errors:
        lines.append("## ⚠️ 未参与对比的标的")
        lines.append("")
        for e in res.errors:
            lines.append(f"- `{e['input']}`：{e['error']}")
        lines.append("")

    lines.append("📜 决策已封存于立石（Sealed in the Bedrock）")
    return "\n".join(lines)


def render_compare_text(res: CompareResult) -> str:
    """终端紧凑文本版（CLI 非 --json 时使用）。"""
    lines = ["🪨 Alphalith · 慧投 — 跨市场对比", "─" * 78]
    if res.rows:
        lines.append(
            f"{'#':<3}{'标的':<14}{'市场':<8}{'决策':<6}{'置信':<6}{'综合分':<9}"
            f"{'盈亏比':<7}{'成本%':<8}{'信号':<7}"
        )
        for r in res.rows:
            mkt = {"a_stock": "A股", "hk_stock": "港股", "us_stock": "美股"}.get(r.market, r.market)
            sig = "  —  " if r.signal_score is None else f"{r.signal_score:+.2f}"
            lines.append(
                f"{r.rank:<3}{r.symbol:<14}{mkt:<8}{r.action:<6}{r.confidence:<6.2f}"
                f"{r.composite_score:<+9.3f}{r.risk_reward:<7.2f}"
                f"{r.breakeven_pct:<8.3f}{sig:<7}"
            )
        if res.winner:
            lines.append("─" * 78)
            lines.append(f"🏆 相对最优：{res.winner}")
    else:
        lines.append("（没有成功分析的标的）")
    if res.errors:
        lines.append("")
        lines.append("⚠️ 失败标的：")
        for e in res.errors:
            lines.append(f"  - {e['input']}: {e['error']}")
    lines.append("─" * 78)
    lines.append("📜 决策已封存于立石（Sealed in the Bedrock）")
    return "\n".join(lines)


def render_compare_html(res: CompareResult) -> str:
    """自包含 HTML 对比页（零外部依赖，内联 CSS）。"""
    def esc(s: Any) -> str:
        return (
            str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        )

    rows_html = []
    for r in res.rows:
        cur = CURRENCY_SYM.get(r.currency, "")
        flag = MARKET_LABEL.get(r.market, r.market)
        act_cls = {"buy": "buy", "sell": "sell"}.get(r.action, "hold")
        act = ACTION_LABEL.get(r.action, r.action)
        sig = "—" if r.signal_score is None else f"{r.signal_score:+.2f}"
        rows_html.append(
            f"<tr><td class='rank'>#{r.rank}</td>"
            f"<td><strong>{esc(r.symbol)}</strong></td>"
            f"<td>{flag}</td>"
            f"<td><span class='badge {act_cls}'>{act}</span></td>"
            f"<td>{r.confidence:.0%}</td>"
            f"<td class='num'>{r.composite_score:+.3f}</td>"
            f"<td class='num'>{cur}{r.entry_price:,.2f}</td>"
            f"<td class='num'>{r.stop_pct:+.2f}%</td>"
            f"<td class='num'>{r.target_pct:+.2f}%</td>"
            f"<td class='num'>{r.risk_reward:.2f}</td>"
            f"<td class='num'>{r.breakeven_pct:.3f}%</td>"
            f"<td class='num'>{sig}</td></tr>"
        )
    table_body = "\n".join(rows_html) or (
        "<tr><td colspan='12' class='empty'>没有成功分析的标的</td></tr>"
    )
    err_html = ""
    if res.errors:
        items = "".join(
            f"<li><code>{esc(e['input'])}</code>：{esc(e['error'])}</li>"
            for e in res.errors
        )
        err_html = f"<section class='errors'><h2>⚠️ 未参与对比</h2><ul>{items}</ul></section>"
    winner_html = ""
    if res.winner and res.rows:
        top = res.rows[0]
        winner_html = (
            f"<div class='winner'>🏆 相对最优：<strong>{esc(top.symbol)}</strong>"
            f"（{MARKET_LABEL.get(top.market, top.market)} · "
            f"{ACTION_LABEL.get(top.action, top.action)} · 综合分 {top.composite_score:+.3f}）</div>"
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Alphalith 跨市场对比</title>
<style>
:root {{ --bg:#101418; --card:#161d24; --line:#26323d; --text:#e6edf3; --muted:#8b98a5;
        --gold:#d4af37; --buy:#e5484d; --sell:#30a46c; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; padding:32px; background:var(--bg); color:var(--text);
        font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif; }}
h1 {{ font-size:22px; margin:0 0 6px; color:var(--gold); }}
.sub {{ color:var(--muted); font-size:13px; margin-bottom:20px; }}
.winner {{ background:var(--card); border:1px solid var(--gold); border-radius:10px;
           padding:12px 16px; margin-bottom:18px; font-size:14px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; overflow-x:auto; }}
table {{ width:100%; border-collapse:collapse; font-size:13px; }}
th, td {{ padding:10px 12px; text-align:left; border-bottom:1px solid var(--line); white-space:nowrap; }}
th {{ color:var(--muted); font-weight:600; }}
td.num {{ font-variant-numeric:tabular-nums; }}
td.rank {{ color:var(--gold); font-weight:700; }}
tr:last-child td {{ border-bottom:none; }}
.badge {{ padding:2px 8px; border-radius:999px; font-size:12px; font-weight:700; }}
.badge.buy {{ background:rgba(229,72,77,.18); color:#ff8a8d; }}
.badge.sell {{ background:rgba(48,164,108,.18); color:#5bd39a; }}
.badge.hold {{ background:rgba(139,152,165,.18); color:#b7c2cc; }}
.empty {{ text-align:center; color:var(--muted); padding:28px; }}
.note {{ color:var(--muted); font-size:12px; margin-top:14px; line-height:1.7; }}
.errors {{ margin-top:20px; background:var(--card); border:1px solid var(--line);
           border-radius:12px; padding:14px 18px; font-size:13px; }}
.errors h2 {{ font-size:14px; margin:0 0 8px; color:#f0b35b; }}
.errors ul {{ margin:0; padding-left:18px; }}
footer {{ margin-top:22px; color:var(--muted); font-size:12px; text-align:center; }}
</style></head>
<body>
<h1>🪨 Alphalith · 跨市场对比</h1>
<div class="sub">深度 {esc(res.depth)} · 标的 {len(res.rows)} 个 · 失败 {len(res.errors)} 个</div>
{winner_html}
<div class="card"><table>
<thead><tr><th>排名</th><th>标的</th><th>市场</th><th>决策</th><th>置信度</th><th>综合分</th>
<th>价格</th><th>止损</th><th>止盈</th><th>盈亏比</th><th>成本%</th><th>资金流信号</th></tr></thead>
<tbody>{table_body}</tbody></table></div>
{err_html}
<div class="note">综合分 = 方向（buy +1 / hold 0 / sell −1）× 置信度 + 0.10 × 资金流信号 + 盈亏比微调（±0.05）。
仅用于横向排序参考，不构成投资建议。</div>
<footer>📜 决策已封存于立石（Sealed in the Bedrock） · Alphalith v0.5</footer>
</body></html>"""
