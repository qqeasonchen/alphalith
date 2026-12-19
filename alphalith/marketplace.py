"""
Strategy Marketplace — v0.8 策略市场（社区策略 + 规则 DSL + 安装/评分/远程索引）。

三类策略：
  builtin  内置技术策略（ma_cross / macd / rsi / bollinger / momentum / reversal）
  rule     声明式规则策略（JSON DSL，零代码执行，安全分发）
  plugin   Python 插件策略（manifest 内嵌 code，定义 decide(bars) → (action, conf, reason)）

规则 DSL 示例::

    {
      "buy":  {"all": [
        {"left": {"indicator": "sma", "period": {"param": "fast"}}, "op": ">",
         "right": {"indicator": "sma", "period": {"param": "slow"}}},
        {"left": {"indicator": "vol_ratio", "period": 20}, "op": ">=", "right": 1.5}
      ]},
      "sell": {"any": [
        {"left": {"indicator": "sma", "period": {"param": "fast"}}, "op": "<",
         "right": {"indicator": "sma", "period": {"param": "slow"}}}
      ]}
    }

条件节点：{"all": [...]} / {"any": [...]} / {"not": cond} / 比较节点
比较节点：{"left": Expr, "op": OP, "right": Expr}
  OP: > >= < <= == != between cross_above cross_below
表达式 Expr：
  数字常量 | {"const": x} | {"param": "name"} | {"price": "open|high|low|close|volume"}
  {"indicator": NAME, ...参数}

指标：sma / ema / rsi / macd / macd_signal / macd_hist / boll_upper / boll_mid /
      boll_lower / vol_ratio / pct_change / momentum(别名) / high_n / low_n / zscore

存储位置（默认 ~/.alphalith/marketplace；可用 ALPHALITH_MARKET_DIR 覆盖；测试里跟随
ALPHALITH_DB_PATH 的父目录隔离）：
  installed/<id>.json   已安装策略 manifest
  registry_cache.json   远程索引缓存
  ratings.json          社区评分

零依赖：仅标准库。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional


# ────────────────────────────────────────────────────────────
# 异常
# ────────────────────────────────────────────────────────────
class MarketplaceError(Exception):
    """策略市场通用异常。"""


class UnknownStrategyError(MarketplaceError, ValueError):
    """未知策略 ID（同时是 ValueError，便于调用方兼容捕获）。"""


# ────────────────────────────────────────────────────────────
# 路径
# ────────────────────────────────────────────────────────────
def _market_dir() -> Path:
    env = os.getenv("ALPHALITH_MARKET_DIR")
    if env:
        return Path(env).expanduser()
    dbp = os.getenv("ALPHALITH_DB_PATH")
    if dbp:
        # 测试注入 ALPHALITH_DB_PATH 时自动隔离到临时目录
        return Path(dbp).expanduser().parent / "marketplace"
    return Path.home() / ".alphalith" / "marketplace"


def _installed_dir() -> Path:
    p = _market_dir() / "installed"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _cache_path() -> Path:
    return _market_dir() / "registry_cache.json"


def _ratings_path() -> Path:
    return _market_dir() / "ratings.json"


def _read_json(path: Path, default: Any) -> Any:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return default


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


# ────────────────────────────────────────────────────────────
# Manifest
# ────────────────────────────────────────────────────────────
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
KINDS = ("builtin", "rule", "plugin")


@dataclass
class StrategyManifest:
    id: str
    name: str
    version: str = "1.0.0"
    author: str = "alphalith"
    description: str = ""
    tags: list[str] = field(default_factory=list)
    kind: str = "rule"
    market: list[str] = field(default_factory=lambda: ["a_stock", "hk_stock", "us_stock"])
    params: dict = field(default_factory=dict)
    rules: dict = field(default_factory=dict)
    builtin: str = ""
    code: str = ""
    confidence: float = 0.6
    min_bars: int = 0
    homepage: str = ""
    source: str = field(default="", compare=False)  # builtin / community / remote / installed

    def to_dict(self) -> dict:
        d = {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "author": self.author,
            "description": self.description,
            "tags": list(self.tags),
            "kind": self.kind,
            "market": list(self.market),
            "params": dict(self.params),
            "rules": dict(self.rules),
            "confidence": self.confidence,
            "min_bars": int(self.min_bars),
            "homepage": self.homepage,
        }
        if self.builtin:
            d["builtin"] = self.builtin
        if self.code:
            d["code"] = self.code
        return d

    @classmethod
    def from_dict(cls, data: dict, *, source: str = "", validate: bool = True) -> "StrategyManifest":
        if not isinstance(data, dict):
            raise MarketplaceError("策略 manifest 必须是 JSON 对象")
        sid = str(data.get("id", "")).strip().lower()
        name = str(data.get("name", "")).strip() or sid
        tags = data.get("tags", [])
        if isinstance(tags, str):
            tags = [tags]
        if not isinstance(tags, list):
            tags = []
        market = data.get("market", ["a_stock", "hk_stock", "us_stock"])
        if isinstance(market, str):
            market = [market]
        if not isinstance(market, list):
            market = ["a_stock", "hk_stock", "us_stock"]
        params = data.get("params", {})
        if not isinstance(params, dict):
            raise MarketplaceError("params 必须是对象")
        rules = data.get("rules", {})
        if not isinstance(rules, dict):
            raise MarketplaceError("rules 必须是对象")
        try:
            confidence = float(data.get("confidence", 0.6))
        except (TypeError, ValueError):
            confidence = 0.6
        try:
            min_bars = int(data.get("min_bars", 0) or 0)
        except (TypeError, ValueError):
            min_bars = 0
        m = cls(
            id=sid,
            name=name,
            version=str(data.get("version", "1.0.0")),
            author=str(data.get("author", "alphalith")),
            description=str(data.get("description", "")),
            tags=[str(t) for t in tags],
            kind=str(data.get("kind", "rule")).strip().lower(),
            market=[str(t) for t in market],
            params=params,
            rules=rules,
            builtin=str(data.get("builtin", "")),
            code=str(data.get("code", "")),
            confidence=max(0.0, min(1.0, confidence)),
            min_bars=max(0, min_bars),
            homepage=str(data.get("homepage", "")),
            source=source or str(data.get("source", "")),
        )
        if validate:
            m.validate()
        return m

    def validate(self) -> None:
        if not SLUG_RE.match(self.id):
            raise MarketplaceError(
                f"非法策略 ID『{self.id}』：需为 2-40 位小写字母/数字/下划线/连字符"
            )
        if not self.name:
            raise MarketplaceError("策略缺少 name")
        if self.kind not in KINDS:
            raise MarketplaceError(f"未知策略类型 kind={self.kind!r}（允许：{', '.join(KINDS)}）")
        if self.kind == "builtin":
            from .backtest import STRATEGIES
            if self.builtin not in STRATEGIES:
                raise MarketplaceError(f"内置策略不存在：{self.builtin!r}")
        elif self.kind == "rule":
            if not (self.rules.get("buy") or self.rules.get("sell")):
                raise MarketplaceError("规则策略至少需要 rules.buy 或 rules.sell")
            for key in ("buy", "sell"):
                if key in self.rules and not isinstance(self.rules[key], (dict, bool)):
                    raise MarketplaceError(f"rules.{key} 必须是条件对象")
        elif self.kind == "plugin":
            if "def decide" not in self.code:
                raise MarketplaceError("插件策略 code 必须定义 decide(bars) 函数")


# ────────────────────────────────────────────────────────────
# 校验和 / 打包
# ────────────────────────────────────────────────────────────
BUNDLE_FORMAT = "alphalith-strategy/1"


def manifest_checksum(manifest: dict) -> str:
    """对除 checksum 外的 manifest 做规范化 JSON 的 SHA-256。"""
    body = {k: v for k, v in manifest.items() if k != "checksum"}
    blob = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def make_bundle(manifest: StrategyManifest | dict) -> dict:
    m = manifest.to_dict() if isinstance(manifest, StrategyManifest) else dict(manifest)
    return {
        "format": BUNDLE_FORMAT,
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "manifest": m,
        "checksum": manifest_checksum(m),
    }


# ────────────────────────────────────────────────────────────
# 指标引擎（全部返回与 bars 等长的序列，None 表示数据不足）
# ────────────────────────────────────────────────────────────
def _sma_series(values: list[float], n: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(values)
    if n <= 0 or len(values) < n:
        return out
    total = 0.0
    for i, v in enumerate(values):
        total += v
        if i >= n:
            total -= values[i - n]
        if i >= n - 1:
            out[i] = total / n
    return out


def _ema_series(values: list[float], n: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(values)
    if n <= 0 or len(values) < n:
        return out
    k = 2.0 / (n + 1)
    ema = sum(values[:n]) / n
    out[n - 1] = ema
    for i in range(n, len(values)):
        ema = values[i] * k + ema * (1 - k)
        out[i] = ema
    return out


def _rsi_series(closes: list[float], period: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(closes)
    if period <= 0 or len(closes) <= period:
        return out
    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, period + 1):
        ch = closes[i] - closes[i - 1]
        gains.append(max(ch, 0.0))
        losses.append(max(-ch, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    def _rsi(g: float, l: float) -> float:
        if l == 0:
            return 100.0 if g > 0 else 50.0
        return 100.0 - 100.0 / (1.0 + g / l)

    out[period] = _rsi(avg_gain, avg_loss)
    for i in range(period + 1, len(closes)):
        ch = closes[i] - closes[i - 1]
        gain = max(ch, 0.0)
        loss = max(-ch, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        out[i] = _rsi(avg_gain, avg_loss)
    return out


def _macd_series(
    closes: list[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[list[Optional[float]], list[Optional[float]], list[Optional[float]]]:
    ef = _ema_series(closes, fast)
    es = _ema_series(closes, slow)
    dif: list[Optional[float]] = [
        None if (a is None or b is None) else a - b for a, b in zip(ef, es)
    ]
    dea: list[Optional[float]] = [None] * len(closes)
    start = next((i for i, v in enumerate(dif) if v is not None), None)
    if start is not None:
        valid = [v for v in dif[start:] if v is not None]
        dea_valid = _ema_series(valid, signal)
        for j, v in enumerate(dea_valid):
            if v is not None:
                dea[start + j] = v
    hist: list[Optional[float]] = [
        None if (a is None or b is None) else a - b for a, b in zip(dif, dea)
    ]
    return dif, dea, hist


def _boll_series(
    closes: list[float], period: int = 20, mult: float = 2.0
) -> tuple[list[Optional[float]], list[Optional[float]], list[Optional[float]]]:
    mid = _sma_series(closes, period)
    upper: list[Optional[float]] = [None] * len(closes)
    lower: list[Optional[float]] = [None] * len(closes)
    if period <= 0:
        return upper, mid, lower
    for i in range(period - 1, len(closes)):
        m = mid[i]
        if m is None:
            continue
        window = closes[i - period + 1: i + 1]
        var = sum((x - m) ** 2 for x in window) / period
        sd = var ** 0.5
        upper[i] = m + mult * sd
        lower[i] = m - mult * sd
    return upper, mid, lower


def _vol_ratio_series(volumes: list[float], period: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(volumes)
    if period <= 0:
        return out
    for i in range(period, len(volumes)):
        prev = volumes[i - period: i]
        avg = sum(prev) / period
        out[i] = (volumes[i] / avg) if avg > 0 else None
    return out


def _pct_change_series(closes: list[float], period: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(closes)
    if period <= 0:
        return out
    for i in range(period, len(closes)):
        base = closes[i - period]
        if base:
            out[i] = closes[i] / base - 1.0
    return out


def _rolling_extreme(values: list[float], period: int, fn) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(values)
    if period <= 0:
        return out
    for i in range(period - 1, len(values)):
        out[i] = fn(values[i - period + 1: i + 1])
    return out


def _zscore_series(closes: list[float], period: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(closes)
    mid = _sma_series(closes, period)
    if period <= 0:
        return out
    for i in range(period - 1, len(closes)):
        m = mid[i]
        if m is None:
            continue
        window = closes[i - period + 1: i + 1]
        var = sum((x - m) ** 2 for x in window) / period
        sd = var ** 0.5
        out[i] = 0.0 if sd == 0 else (closes[i] - m) / sd
    return out


def _resolve_num(value: Any, params: dict, default: Optional[float] = None) -> Optional[float]:
    """把数字 / 参数字符串 / {"param": "x"} / 参数默认值解析成 float。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        if value in params:
            return _resolve_num(params[value], {}, default)
        try:
            return float(value)
        except ValueError:
            return default
    if isinstance(value, dict) and "param" in value:
        name = value.get("param")
        if name in params:
            return _resolve_num(params[name], {}, default)
        return default
    return default


def _int_arg(value: Any, params: dict, default: int = 0) -> int:
    v = _resolve_num(value, params, float(default))
    if v is None:
        return default
    n = int(v)
    return n if n > 0 else default


def _price_values(bars: list, key: str) -> list[float]:
    return [float(getattr(b, key)) for b in bars]


def indicator_series(bars: list, name: str, params: Optional[dict] = None, **kwargs) -> list[Optional[float]]:
    """计算指标全序列（与 bars 等长；None=数据不足）。

    Args:
        bars: Bar 列表
        name: 指标名（见模块 docstring）
        params: 参数表（用于 {"param": ...} 解析，也可直接写参数名）
        **kwargs: 指标参数，如 period=14, fast=12, slow=26, signal=9, mult=2.0
    """
    p = dict(params or {})
    p.update(kwargs)
    closes = _price_values(bars, "close")
    n = len(bars)

    def _period(default: int = 0) -> int:
        return _int_arg(p.get("period"), {}, default)

    if name == "sma":
        return _sma_series(closes, _period())
    if name == "ema":
        return _ema_series(closes, _period())
    if name == "rsi":
        return _rsi_series(closes, _period(14))
    if name in ("macd", "macd_signal", "macd_hist"):
        dif, dea, hist = _macd_series(
            closes,
            fast=_int_arg(p.get("fast"), {}, 12),
            slow=_int_arg(p.get("slow"), {}, 26),
            signal=_int_arg(p.get("signal"), {}, 9),
        )
        return {"macd": dif, "macd_signal": dea, "macd_hist": hist}[name]
    if name in ("boll_upper", "boll_mid", "boll_lower"):
        period = _period(20)
        mult_v = _resolve_num(p.get("mult", p.get("std")), {}, 2.0) or 2.0
        upper, mid, lower = _boll_series(closes, period, mult_v)
        return {"boll_upper": upper, "boll_mid": mid, "boll_lower": lower}[name]
    if name == "vol_ratio":
        return _vol_ratio_series(_price_values(bars, "volume"), _period(20))
    if name in ("pct_change", "momentum", "roc"):
        return _pct_change_series(closes, _period(20))
    if name == "high_n":
        return _rolling_extreme(_price_values(bars, "high"), _period(20), max)
    if name == "low_n":
        return _rolling_extreme(_price_values(bars, "low"), _period(20), min)
    if name == "zscore":
        return _zscore_series(closes, _period(10))
    return [None] * n


# ────────────────────────────────────────────────────────────
# 规则 DSL 求值
# ────────────────────────────────────────────────────────────
_PRICE_FIELDS = ("open", "high", "low", "close", "volume")


class _EvalCtx:
    def __init__(self, bars: list, params: dict):
        self.bars = bars
        self.params = params or {}
        self._series_cache: dict[tuple, list[Optional[float]]] = {}
        self._price_cache: dict[str, list[float]] = {}

    def _series(self, spec: dict) -> list[Optional[float]]:
        name = str(spec.get("indicator", ""))
        args = {
            k: v for k, v in spec.items() if k not in ("indicator",)
        }
        # 缓存键：把参数解析后的数值参与 key，避免同指标不同参数串味
        key_parts = [name]
        for k in sorted(args):
            v = args[k]
            if isinstance(v, dict):
                v = _resolve_num(v, self.params)
            elif isinstance(v, str) and v in self.params:
                v = _resolve_num(v, self.params)
            key_parts.append((k, v))
        key = tuple(key_parts)
        if key not in self._series_cache:
            resolved = {}
            for k, v in args.items():
                rv = _resolve_num(v, self.params)
                resolved[k] = rv if rv is not None else v
            self._series_cache[key] = indicator_series(self.bars, name, params=self.params, **resolved)
        return self._series_cache[key]

    def _prices(self, field: str) -> list[float]:
        if field not in self._price_cache:
            self._price_cache[field] = _price_values(self.bars, field)
        return self._price_cache[field]

    def value(self, expr: Any, idx: int) -> Optional[float]:
        if idx < 0 or idx >= len(self.bars):
            return None
        if isinstance(expr, bool) or expr is None:
            return None
        if isinstance(expr, (int, float)):
            return float(expr)
        if isinstance(expr, str):
            return _resolve_num(expr, self.params)
        if not isinstance(expr, dict):
            return None
        if "const" in expr:
            return _resolve_num(expr.get("const"), self.params)
        if "param" in expr:
            return _resolve_num(expr, self.params)
        if "price" in expr:
            field = expr.get("price")
            if field not in _PRICE_FIELDS:
                return None
            return self._prices(field)[idx]
        if "indicator" in expr:
            series = self._series(expr)
            return series[idx] if idx < len(series) else None
        return None


def _compare(left: float, op: str, right: float) -> bool:
    if op == ">":
        return left > right
    if op == ">=":
        return left >= right
    if op == "<":
        return left < right
    if op == "<=":
        return left <= right
    if op == "==":
        return left == right
    if op == "!=":
        return left != right
    return False


VALID_OPS = (">", ">=", "<", "<=", "==", "!=", "between", "cross_above", "cross_below")


def _eval_cond(cond: Any, ctx: _EvalCtx, idx: int) -> bool:
    if idx < 0:
        return False
    if isinstance(cond, bool):
        return cond
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        items = cond.get("all")
        if not isinstance(items, list) or not items:
            return False
        return all(_eval_cond(c, ctx, idx) for c in items)
    if "any" in cond:
        items = cond.get("any")
        if not isinstance(items, list) or not items:
            return False
        return any(_eval_cond(c, ctx, idx) for c in items)
    if "not" in cond:
        return not _eval_cond(cond.get("not"), ctx, idx)

    op = str(cond.get("op", ""))
    if op not in VALID_OPS:
        return False
    left = ctx.value(cond.get("left"), idx)
    if left is None:
        return False

    if op == "between":
        low = ctx.value(cond.get("low"), idx)
        high = ctx.value(cond.get("high"), idx)
        if low is None or high is None:
            right = cond.get("right")
            if isinstance(right, list) and len(right) == 2:
                low = ctx.value(right[0], idx)
                high = ctx.value(right[1], idx)
        if low is None or high is None:
            return False
        return min(low, high) <= left <= max(low, high)

    right = ctx.value(cond.get("right"), idx)
    if right is None:
        return False

    if op in ("cross_above", "cross_below"):
        prev_left = ctx.value(cond.get("left"), idx - 1)
        prev_right = ctx.value(cond.get("right"), idx - 1)
        if prev_left is None or prev_right is None:
            return False
        if op == "cross_above":
            return prev_left <= prev_right and left > right
        return prev_left >= prev_right and left < right

    return _compare(left, op, right)


def eval_condition(condition: dict, bars: list, params: Optional[dict] = None) -> bool:
    """在最新一根 K 线上求值单个规则条件（公开 API，便于测试与调试）。"""
    if not bars:
        return False
    ctx = _EvalCtx(bars, params or {})
    return _eval_cond(condition, ctx, len(bars) - 1)


def evaluate_rule_strategy(manifest: StrategyManifest, bars: list) -> tuple[str, float, str]:
    """规则策略决策器：返回 (action, confidence, reason)。"""
    if not bars:
        return ("hold", 0.5, "无 K 线数据")
    if manifest.min_bars and len(bars) < manifest.min_bars:
        return ("hold", 0.5, f"数据不足 {manifest.min_bars} 根 K 线，等待")
    ctx = _EvalCtx(bars, manifest.params)
    idx = len(bars) - 1
    buy_cond = manifest.rules.get("buy")
    sell_cond = manifest.rules.get("sell")
    buy_hit = _eval_cond(buy_cond, ctx, idx) if buy_cond is not None else False
    sell_hit = _eval_cond(sell_cond, ctx, idx) if sell_cond is not None else False
    if buy_hit and sell_hit:
        return ("hold", 0.5, f"[{manifest.name}] 多空条件同时成立，观望")
    if buy_hit:
        return ("buy", manifest.confidence, f"[{manifest.name}] 命中买入规则")
    if sell_hit:
        return ("sell", manifest.confidence, f"[{manifest.name}] 命中卖出规则")
    return ("hold", 0.5, f"[{manifest.name}] 未触发规则")


def build_decide_fn(manifest: StrategyManifest) -> Callable[[list], tuple[str, float, str]]:
    """根据 manifest 构造回测/交易决策器。"""

    def _decide(bars: list) -> tuple[str, float, str]:
        if manifest.kind == "rule":
            return evaluate_rule_strategy(manifest, bars)
        if manifest.kind == "builtin":
            from .backtest import STRATEGIES
            return STRATEGIES[manifest.builtin](bars)
        if manifest.kind == "plugin":
            return _run_plugin(manifest, bars)
        return ("hold", 0.5, "未知策略类型")

    return _decide


def _run_plugin(manifest: StrategyManifest, bars: list) -> tuple[str, float, str]:
    ns: dict[str, Any] = {}
    try:
        exec(compile(manifest.code, f"<strategy:{manifest.id}>", "exec"), ns)  # noqa: S102
    except Exception as e:
        return ("hold", 0.3, f"[{manifest.name}] 插件加载失败: {type(e).__name__}: {e}")
    fn = ns.get("decide")
    if not callable(fn):
        return ("hold", 0.3, f"[{manifest.name}] 插件缺少 decide(bars)")
    try:
        out = fn(list(bars))
    except Exception as e:
        return ("hold", 0.3, f"[{manifest.name}] 插件异常: {type(e).__name__}")
    if isinstance(out, dict):
        out = (out.get("action", "hold"), out.get("confidence", 0.5), out.get("reason", ""))
    if not isinstance(out, (tuple, list)) or len(out) < 2:
        return ("hold", 0.3, f"[{manifest.name}] 插件返回值格式错误（应为 (action, confidence, reason)）")
    action = str(out[0]).lower()
    if action not in ("buy", "sell", "hold"):
        action = "hold"
    try:
        conf = max(0.0, min(1.0, float(out[1])))
    except (TypeError, ValueError):
        conf = 0.5
    reason = str(out[2]) if len(out) > 2 else ""
    return (action, conf, reason)


# ────────────────────────────────────────────────────────────
# 内置目录（6 个内置 + 6 个社区规则策略）
# ────────────────────────────────────────────────────────────
_BUILTIN_META = [
    ("ma_cross", "双均线交叉（5/20）", "5 日均线上穿 20 日均线且当日收涨买入；下穿且收跌卖出。", ["trend", "ma"]),
    ("macd", "MACD 动量反转", "DIF(12/26) 三阶方向转折，动量反转信号。", ["momentum", "macd"]),
    ("rsi", "RSI 超买超卖", "RSI(14) 超买超卖 30/70，方向确认防毛刺。", ["oscillator", "rsi"]),
    ("bollinger", "布林带轨道策略", "布林带(20,2.0) %B 0.15/0.85 阈值策略。", ["volatility", "boll"]),
    ("momentum", "20 日动量突破", "涨幅 >8% 且创 20 日新高做多；跌幅 <-5% 且创 20 日新低做空。", ["momentum", "breakout"]),
    ("reversal", "Z-Score 均值回归", "偏离 10 日均线超过 2σ 时反向，极度精选。", ["reversal", "mean-reversion"]),
]


def _community_manifests() -> list[StrategyManifest]:
    def _sma(n_key):
        return {"indicator": "sma", "period": {"param": n_key}}

    def _cmp(left, op, right):
        return {"left": left, "op": op, "right": right}

    raw = [
        {
            "id": "golden_cross_volume",
            "name": "金叉放量确认",
            "version": "1.0.0",
            "author": "alphalith-community",
            "description": "快慢均线金叉且成交量放大到均量 1.5 倍以上才买入；死叉离场。",
            "tags": ["trend", "volume", "ma"],
            "kind": "rule",
            "confidence": 0.65,
            "min_bars": 25,
            "params": {"fast": 5, "slow": 20, "vol_period": 20, "vol_mult": 1.5},
            "rules": {
                "buy": {"all": [
                    _cmp(_sma("fast"), ">", _sma("slow")),
                    _cmp({"indicator": "vol_ratio", "period": {"param": "vol_period"}}, ">=", {"param": "vol_mult"}),
                ]},
                "sell": _cmp(_sma("fast"), "<", _sma("slow")),
            },
        },
        {
            "id": "rsi_reversal",
            "name": "RSI 超卖反弹",
            "version": "1.0.0",
            "author": "alphalith-community",
            "description": "RSI(14) 跌破 30 超卖买入，升破 70 超买卖出。",
            "tags": ["oscillator", "rsi", "reversal"],
            "kind": "rule",
            "confidence": 0.58,
            "min_bars": 20,
            "params": {"period": 14, "oversold": 30, "overbought": 70},
            "rules": {
                "buy": _cmp({"indicator": "rsi", "period": {"param": "period"}}, "<", {"param": "oversold"}),
                "sell": _cmp({"indicator": "rsi", "period": {"param": "period"}}, ">", {"param": "overbought"}),
            },
        },
        {
            "id": "boll_breakout",
            "name": "布林带突破",
            "version": "1.0.0",
            "author": "alphalith-community",
            "description": "收盘价突破布林上轨追涨，跌回中轨离场。",
            "tags": ["volatility", "boll", "breakout"],
            "kind": "rule",
            "confidence": 0.6,
            "min_bars": 25,
            "params": {"period": 20, "std": 2.0},
            "rules": {
                "buy": _cmp(
                    {"price": "close"}, ">",
                    {"indicator": "boll_upper", "period": {"param": "period"}, "std": {"param": "std"}},
                ),
                "sell": _cmp(
                    {"price": "close"}, "<",
                    {"indicator": "boll_mid", "period": {"param": "period"}},
                ),
            },
        },
        {
            "id": "macd_cross",
            "name": "MACD 金叉死叉",
            "version": "1.0.0",
            "author": "alphalith-community",
            "description": "DIF 上穿 DEA 金叉买入，下穿死叉卖出。",
            "tags": ["momentum", "macd", "trend"],
            "kind": "rule",
            "confidence": 0.6,
            "min_bars": 35,
            "params": {"fast": 12, "slow": 26, "signal": 9},
            "rules": {
                "buy": {
                    "left": {"indicator": "macd", "fast": {"param": "fast"}, "slow": {"param": "slow"}, "signal": {"param": "signal"}},
                    "op": "cross_above",
                    "right": {"indicator": "macd_signal", "fast": {"param": "fast"}, "slow": {"param": "slow"}, "signal": {"param": "signal"}},
                },
                "sell": {
                    "left": {"indicator": "macd", "fast": {"param": "fast"}, "slow": {"param": "slow"}, "signal": {"param": "signal"}},
                    "op": "cross_below",
                    "right": {"indicator": "macd_signal", "fast": {"param": "fast"}, "slow": {"param": "slow"}, "signal": {"param": "signal"}},
                },
            },
        },
        {
            "id": "momentum_breakout",
            "name": "动量新高突破",
            "version": "1.0.0",
            "author": "alphalith-community",
            "description": "20 日涨幅超过 8% 且收盘创 20 日新高买入；跌幅超过 5% 且创新低离场。",
            "tags": ["momentum", "breakout"],
            "kind": "rule",
            "confidence": 0.62,
            "min_bars": 25,
            "params": {"period": 20, "up": 0.08, "down": -0.05},
            "rules": {
                "buy": {"all": [
                    _cmp({"indicator": "pct_change", "period": {"param": "period"}}, ">", {"param": "up"}),
                    _cmp({"price": "close"}, ">=", {"indicator": "high_n", "period": {"param": "period"}}),
                ]},
                "sell": {"all": [
                    _cmp({"indicator": "pct_change", "period": {"param": "period"}}, "<", {"param": "down"}),
                    _cmp({"price": "close"}, "<=", {"indicator": "low_n", "period": {"param": "period"}}),
                ]},
            },
        },
        {
            "id": "mean_reversion_z",
            "name": "Z-Score 均值回归（社区版）",
            "version": "1.0.0",
            "author": "alphalith-community",
            "description": "10 日 z-score 低于 -2 超跌买入，高于 +2 超涨卖出。",
            "tags": ["reversal", "mean-reversion", "zscore"],
            "kind": "rule",
            "confidence": 0.55,
            "min_bars": 15,
            "params": {"period": 10, "entry_z": 2.0},
            "rules": {
                "buy": _cmp({"indicator": "zscore", "period": 10}, "<", -2.0),
                "sell": _cmp({"indicator": "zscore", "period": 10}, ">", 2.0),
            },
        },
    ]
    return [StrategyManifest.from_dict(r, source="community") for r in raw]


def builtin_catalog() -> list[StrategyManifest]:
    out: list[StrategyManifest] = []
    for builtin, name, desc, tags in _BUILTIN_META:
        out.append(StrategyManifest(
            id=builtin, name=name, description=desc,
            tags=["builtin"] + list(tags), kind="builtin", builtin=builtin,
            author="alphalith", source="builtin",
        ))
    return out


def catalog() -> list[StrategyManifest]:
    """内置 + 社区规则策略 + 远程缓存（不含已安装）。"""
    items: list[StrategyManifest] = builtin_catalog() + _community_manifests()
    for m in _cached_remote():
        items.append(m)
    return _dedupe(items)


def _dedupe(items: list[StrategyManifest]) -> list[StrategyManifest]:
    seen: dict[str, StrategyManifest] = {}
    for m in items:
        if m.id not in seen:
            seen[m.id] = m
    return list(seen.values())


# ────────────────────────────────────────────────────────────
# 已安装策略
# ────────────────────────────────────────────────────────────
def _installed_path(strategy_id: str) -> Path:
    return _installed_dir() / f"{strategy_id}.json"


def list_installed() -> list[StrategyManifest]:
    d = _installed_dir()
    out: list[StrategyManifest] = []
    for p in sorted(d.glob("*.json")):
        data = _read_json(p, None)
        if not isinstance(data, dict):
            continue
        try:
            out.append(StrategyManifest.from_dict(data, source="installed"))
        except MarketplaceError:
            continue
    return out


def get_manifest(strategy_id: str) -> Optional[StrategyManifest]:
    sid = str(strategy_id).strip().lower()
    for m in list_installed():
        if m.id == sid:
            return m
    for m in catalog():
        if m.id == sid:
            return m
    return None


def install_strategy(manifest: StrategyManifest, *, force: bool = False) -> StrategyManifest:
    if manifest.kind == "builtin":
        raise MarketplaceError(f"『{manifest.id}』是内置策略，无需安装")
    manifest.validate()
    path = _installed_path(manifest.id)
    if path.exists() and not force:
        raise MarketplaceError(f"策略『{manifest.id}』已安装；如需覆盖请使用 --force")
    _write_json(path, manifest.to_dict())
    manifest.source = "installed"
    return manifest


def install(strategy_id: str, *, force: bool = False) -> StrategyManifest:
    """按 ID 安装（来自内置目录 / 远程缓存）。"""
    sid = str(strategy_id).strip().lower()
    m = next((x for x in catalog() if x.id == sid), None)
    if m is None:
        raise MarketplaceError(f"策略市场里找不到『{strategy_id}』；可先 strategy refresh 更新远程索引")
    return install_strategy(m, force=force)


def uninstall(strategy_id: str) -> bool:
    p = _installed_path(str(strategy_id).strip().lower())
    if p.exists():
        p.unlink()
        return True
    return False


def export_strategy(strategy_id: str, path: str | os.PathLike) -> Path:
    """把策略打包为可分享的 JSON 文件（含校验和）。"""
    sid = str(strategy_id).strip().lower()
    m = next((x for x in list_installed() if x.id == sid), None)
    if m is None:
        m = next((x for x in catalog() if x.id == sid), None)
    if m is None:
        raise MarketplaceError(f"未知策略：{strategy_id}")
    if m.kind == "builtin":
        raise MarketplaceError("内置策略随包发布，无需导出")
    out = Path(path).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(make_bundle(m), ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def install_file(path: str | os.PathLike, *, force: bool = False) -> StrategyManifest:
    """从导出的策略包（或裸 manifest JSON）安装。"""
    p = Path(path).expanduser()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise MarketplaceError(f"文件不存在：{p}")
    except (OSError, ValueError) as e:
        raise MarketplaceError(f"策略包读取失败：{e}")
    if not isinstance(raw, dict):
        raise MarketplaceError("策略包格式错误：根节点必须是对象")
    if "manifest" in raw:
        manifest_data = raw.get("manifest")
        checksum = raw.get("checksum")
        if not isinstance(manifest_data, dict):
            raise MarketplaceError("策略包格式错误：manifest 必须是对象")
        if checksum is not None and str(checksum) != manifest_checksum(manifest_data):
            raise MarketplaceError("策略包校验和不匹配：文件可能已损坏或被篡改")
    else:
        manifest_data = raw
    m = StrategyManifest.from_dict(manifest_data)
    return install_strategy(m, force=force)


# ────────────────────────────────────────────────────────────
# 搜索 / 过滤
# ────────────────────────────────────────────────────────────
def search(
    query: str = "",
    *,
    tag: str = "",
    source: str = "",
    include_installed: bool = True,
) -> list[StrategyManifest]:
    """按关键词 / 标签 / 来源过滤策略（不区分大小写，匹配 id/name/description/author/tags）。"""
    items: list[StrategyManifest] = []
    if include_installed:
        items.extend(list_installed())
    installed_ids = {m.id for m in items}
    for m in catalog():
        if m.id not in installed_ids:
            items.append(m)
    q = (query or "").strip().lower()
    tag = (tag or "").strip().lower()
    src = (source or "").strip().lower()
    out: list[StrategyManifest] = []
    for m in items:
        if src and (m.source or "").lower() != src:
            continue
        if tag and tag not in [t.lower() for t in m.tags]:
            continue
        if q:
            hay = " ".join([m.id, m.name, m.description, m.author] + list(m.tags)).lower()
            if q not in hay:
                continue
        out.append(m)
    return sorted(out, key=lambda m: (m.source != "installed", m.id))


# ────────────────────────────────────────────────────────────
# 评分（本地社区口碑）
# ────────────────────────────────────────────────────────────
def rate(strategy_id: str, stars: int, comment: str = "") -> dict:
    sid = str(strategy_id).strip().lower()
    try:
        s = int(stars)
    except (TypeError, ValueError):
        raise MarketplaceError("评分必须是 1-5 的整数")
    if s < 1 or s > 5:
        raise MarketplaceError("评分必须在 1-5 之间")
    if get_manifest(sid) is None:
        raise MarketplaceError(f"未知策略：{strategy_id}")
    data = _read_json(_ratings_path(), {})
    if not isinstance(data, dict):
        data = {}
    entries = data.get(sid)
    if not isinstance(entries, list):
        entries = []
    entries.append({
        "stars": s,
        "comment": str(comment or "")[:200],
        "at": time.time(),
    })
    data[sid] = entries
    _write_json(_ratings_path(), data)
    return rating_summary(sid)


def rating_summary(strategy_id: str) -> dict:
    sid = str(strategy_id).strip().lower()
    data = _read_json(_ratings_path(), {})
    entries = data.get(sid, []) if isinstance(data, dict) else []
    if not isinstance(entries, list) or not entries:
        return {"id": sid, "average": 0.0, "count": 0, "comments": []}
    stars = [int(e.get("stars", 0)) for e in entries if isinstance(e, dict)]
    stars = [s for s in stars if s > 0]
    if not stars:
        return {"id": sid, "average": 0.0, "count": 0, "comments": []}
    comments = [
        {"stars": int(e.get("stars", 0)), "comment": str(e.get("comment", ""))}
        for e in entries[-5:] if isinstance(e, dict)
    ]
    return {
        "id": sid,
        "average": round(sum(stars) / len(stars), 2),
        "count": len(stars),
        "comments": comments,
    }


# ────────────────────────────────────────────────────────────
# 远程注册表（社区策略索引）
# ────────────────────────────────────────────────────────────
def registry_url() -> str:
    return os.getenv("ALPHALITH_MARKETPLACE_URL", "").strip()


def _cached_remote() -> list[StrategyManifest]:
    data = _read_json(_cache_path(), {})
    if not isinstance(data, dict):
        return []
    raw = data.get("strategies", [])
    if not isinstance(raw, list):
        return []
    out: list[StrategyManifest] = []
    for item in raw:
        try:
            out.append(StrategyManifest.from_dict(item, source="remote"))
        except MarketplaceError:
            continue
    return out


def cached_remote() -> list[StrategyManifest]:
    return _cached_remote()


def refresh_registry(url: str | None = None, timeout: float = 10.0) -> list[StrategyManifest]:
    """拉取远程索引 JSON 并写入本地缓存。

    远程格式：``{"strategies": [manifest, ...]}`` 或直接 ``[manifest, ...]``。
    """
    u = (url or registry_url()).strip()
    if not u:
        raise MarketplaceError("未配置远程市场地址：设置 ALPHALITH_MARKETPLACE_URL 或传入 url")
    req = urllib.request.Request(u, headers={"User-Agent": "alphalith-marketplace/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="ignore")
        payload = json.loads(body)
    except Exception as e:
        raise MarketplaceError(f"远程市场索引获取失败：{type(e).__name__}: {e}")
    if isinstance(payload, dict):
        raw = payload.get("strategies", [])
    elif isinstance(payload, list):
        raw = payload
    else:
        raw = []
    if not isinstance(raw, list):
        raise MarketplaceError("远程市场索引格式错误：strategies 必须是数组")
    valid: list[dict] = []
    manifests: list[StrategyManifest] = []
    for item in raw:
        try:
            m = StrategyManifest.from_dict(item, source="remote")
        except MarketplaceError:
            continue
        valid.append(m.to_dict())
        manifests.append(m)
    _write_json(_cache_path(), {
        "url": u,
        "fetched_at": time.time(),
        "strategies": valid,
    })
    return manifests


# ────────────────────────────────────────────────────────────
# 决策器解析（回测 / 实盘模拟共用）
# ────────────────────────────────────────────────────────────
def available_strategy_ids() -> list[str]:
    from .backtest import STRATEGIES
    ids = list(STRATEGIES.keys())
    for m in list_installed() + catalog():
        if m.id not in ids:
            ids.append(m.id)
    return ids


def get_decide_fn(
    strategy_id: str, llm: Any = None
) -> Callable[[list], tuple[str, float, str]]:
    """把策略 ID 解析为决策函数。

    内置策略（STRATEGIES）、``llm``、已安装策略、内置目录里的规则/插件策略都支持。
    未知 ID 抛 UnknownStrategyError。
    """
    from .backtest import STRATEGIES, llm_decide_factory

    sid = str(strategy_id or "").strip()
    if sid in STRATEGIES:
        return STRATEGIES[sid]
    if sid == "llm":
        return llm_decide_factory(llm)
    m = None
    for installed in list_installed():
        if installed.id == sid.lower():
            m = installed
            break
    if m is None:
        for cat in catalog():
            if cat.id == sid.lower():
                m = cat
                break
    if m is None:
        raise UnknownStrategyError(
            f"未知策略『{strategy_id}』（可用：{', '.join(available_strategy_ids())}；"
            f"或使用 `alphalith strategy install <id>` 安装社区策略）"
        )
    return build_decide_fn(m)
