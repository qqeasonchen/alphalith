"""
CLI:
  alphalith analyze SYMBOL [--depth ...] [--json] [--no-save]
  alphalith compare SYM1 SYM2 ... [--depth ...] [--json] [--html PATH]
  alphalith analyze-batch SYM1 SYM2 ... [--depth ...] [--no-save]
  alphalith backtest SYMBOL [--days N] [--horizon N] [--json]
  alphalith history [--symbol X] [--limit N]
  alphalith review  [--symbol X] [--json]
  alphalith dashboard [--symbols X,Y,Z] [--output path.html]
  alphalith gui [--port PORT]
  alphalith webhook [--host H] [--port P] [--secret S] [--no-analyze]
  alphalith telegram --token T [--chat-id C] [--once|--test]
  alphalith lark [--domain feishu|lark] [--app-id A --app-secret S] [--test|--message TEXT]
  alphalith feishu [--app-id A --app-secret S] [--webhook-url URL] [--test|--message TEXT]
  alphalith strategy list|search|info|install|uninstall|export|rate|refresh   (v0.8 策略市场)
  alphalith trade summary|init|buy|sell|orders|positions|run|exits|kill|config (v1.0 模拟/实盘)
  alphalith docs [--lang zh|en|ja|all] [--output DIR]                          (v1.0 多语言文档站)
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import journal
from .backtest import render_backtest, run_backtest, STRATEGIES, to_dict as backtest_to_dict
from .core import analyze
from .html_report import (
    render_html as backtest_render_html,
    render_compare_html as backtest_render_compare_html,
)
from .market import UnknownSymbolError
from .marketplace import MarketplaceError
from .report import render


def _generate_llm_review(r_a, r_b) -> str:
    """用 LLM 对两个策略的回测结果生成对比评语。"""
    try:
        from .llm import get_llm
        llm = get_llm()
        a_dict = {
            "strategy": r_a.strategy,
            "total_pnl": f"{r_a.total_pnl*100:+.2f}%",
            "win_rate": f"{r_a.win_rate*100:.1f}%",
            "sharpe": f"{r_a.sharpe:.2f}",
            "calmar": f"{r_a.calmar:.2f}",
            "max_drawdown": f"{r_a.max_drawdown*100:.2f}%",
            "actionable": len(r_a.actionable),
        }
        b_dict = {
            "strategy": r_b.strategy,
            "total_pnl": f"{r_b.total_pnl*100:+.2f}%",
            "win_rate": f"{r_b.win_rate*100:.1f}%",
            "sharpe": f"{r_b.sharpe:.2f}",
            "calmar": f"{r_b.calmar:.2f}",
            "max_drawdown": f"{r_b.max_drawdown*100:.2f}%",
            "actionable": len(r_b.actionable),
        }
        prompt = (
            f"你是量化策略评审专家。以下是两个策略对 {r_a.symbol} 的回测结果对比：\n\n"
            f"【策略 A】{a_dict}\n"
            f"【策略 B】{b_dict}\n\n"
            f"请用 2-4 句话给出专业评语：哪个策略整体更优？为什么？有什么风险提示？"
            f"直接输出中文，不要 markdown。"
        )
        reply = llm.chat(prompt, system="你是量化评审专家，只输出简短专业评语。").strip()
        return reply[:500]
    except Exception as e:
        return f"（LLM 评语生成失败：{e}）"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="alphalith",
        description="🪨 Alphalith · 慧投 — AI 投研委员会 (A股 / 港股 / 美股)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_a = sub.add_parser("analyze", help="分析单个标的")
    p_a.add_argument("symbol", help="股票代码或中文名（如 600519、茅台、0700.HK、NVDA）")
    p_a.add_argument("--depth", default="standard", choices=["quick", "standard", "deep"])
    p_a.add_argument("--json", action="store_true", help="输出 ADP v1.0 JSON")
    p_a.add_argument("--no-save", action="store_true", help="不写入决策日志库")

    p_cmp = sub.add_parser("compare", help="跨市场多标的横向对比（A股/港股/美股同表排序）")
    p_cmp.add_argument("symbols", nargs="+", help="多个标的，空格分隔（可混合三市场）")
    p_cmp.add_argument("--depth", default="quick", choices=["quick", "standard", "deep"],
                       help="每个标的的分析深度（默认 quick，控制耗时与成本）")
    p_cmp.add_argument("--json", action="store_true", help="输出 JSON 汇总")
    p_cmp.add_argument("--html", default=None, metavar="PATH",
                       help="输出自包含 HTML 对比页到指定路径")
    p_cmp.add_argument("--no-save", action="store_true",
                       help="兼容参数（compare 默认不写决策日志）")

    p_ab = sub.add_parser("analyze-batch", help="批量分析多个标的（命令行多参数）")
    p_ab.add_argument("symbols", nargs="+", help="多个标的，空格分隔")
    p_ab.add_argument("--depth", default="standard", choices=["quick", "standard", "deep"])
    p_ab.add_argument("--no-save", action="store_true", help="不写入决策日志库")
    p_ab.add_argument("--json", action="store_true", help="输出 JSON 汇总")
    p_ab.add_argument("--continue-on-error", action="store_true",
                      help="单个失败时继续处理后续（默认开启）", default=True)

    p_bt = sub.add_parser("backtest", help="历史 K 线滚动回测（默认均线策略 / 可选 LLM 决策）")
    p_bt.add_argument("symbol", help="股票代码或中文名")
    p_bt.add_argument("--days", type=int, default=90, help="抓多少根日 K（默认 90）")
    p_bt.add_argument("--horizon", type=int, default=5, help="持有窗口（交易日，默认 5）")
    p_bt.add_argument("--strategy", default="ma_cross",
                     help="内置：ma_cross/macd/rsi/bollinger/momentum/reversal；llm；"
                          "或策略市场里已安装/内置的规则/插件策略 ID")
    p_bt.add_argument("--json", action="store_true", help="输出 JSON")
    p_bt.add_argument("--html", default=None, metavar="PATH",
                      help="输出单文件 HTML 报告到指定路径（含价格图/资金曲线/买卖点）")
    p_bt.add_argument("--compare", default=None, metavar="STRATEGY",
                      help="与另一策略对比（需同时指定 --html），如 --compare macd 或 --compare llm")

    p_h = sub.add_parser("history", help="查看历史决策")
    p_h.add_argument("--symbol", default=None, help="筛选某个标的")
    p_h.add_argument("--limit", type=int, default=20)

    p_r = sub.add_parser("review", help="对决策日志做聚合复盘")
    p_r.add_argument("--symbol", default=None, help="只看某个标的")
    p_r.add_argument("--json", action="store_true", help="输出 JSON")

    p_d = sub.add_parser("dashboard", help="生成 HTML Dashboard 面板")
    p_d.add_argument("--symbols", default="600519,0700.HK,NVDA",
                     help="监控标的列表，逗号分隔（默认 600519,0700.HK,NVDA）")
    p_d.add_argument("--output", default="alphalith_dashboard.html",
                     help="输出 HTML 路径（默认 alphalith_dashboard.html）")

    p_gui = sub.add_parser("gui", help="启动 AI 投研工作台 GUI")
    p_gui.add_argument("--port", type=int, default=8888, help="HTTP 服务端口（默认 8888）")
    p_gui.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")

    # ── v0.6.0 新增：TradingView Webhook + Telegram Bot ──
    p_wh = sub.add_parser("webhook", help="启动 TradingView Webhook 接收服务")
    p_wh.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    p_wh.add_argument("--port", type=int, default=8787, help="监听端口（默认 8787）")
    p_wh.add_argument("--secret", default=os.getenv("TRADINGVIEW_WEBHOOK_SECRET", ""),
                      help="校验密钥（留空=不校验；也可用 ?secret= / X-Webhook-Secret）")
    p_wh.add_argument("--depth", default="quick", choices=["quick", "standard", "deep"],
                      help="告警触发后的分析深度（默认 quick）")
    p_wh.add_argument("--no-analyze", action="store_true",
                      help="只落库/转发告警，不自动跑投研分析")
    p_wh.add_argument("--persist", action="store_true",
                      help="把自动分析产生的 Decision 写入决策日志（默认不写）")
    p_wh.add_argument("--telegram-token", default=os.getenv("TELEGRAM_BOT_TOKEN", ""),
                      help="Telegram Bot Token（配置后告警推送到 Telegram）")
    p_wh.add_argument("--telegram-chat-id", default=os.getenv("TELEGRAM_CHAT_ID", ""),
                      help="Telegram 推送目标 chat id")
    p_wh.add_argument("--lark-webhook-url",
                      default=os.getenv("LARK_WEBHOOK_URL") or os.getenv("FEISHU_WEBHOOK_URL", ""),
                      help="Lark/飞书自定义机器人 webhook（配置后告警同步推送）")
    p_wh.add_argument("--lark-webhook-secret",
                      default=os.getenv("LARK_WEBHOOK_SECRET") or os.getenv("FEISHU_WEBHOOK_SECRET", ""),
                      help="Lark/飞书自定义机器人签名密钥")
    p_wh.add_argument("--lark-app-id",
                      default=os.getenv("LARK_APP_ID") or os.getenv("FEISHU_APP_ID", ""),
                      help="Lark/飞书应用 App ID（配合 secret + receive-id 推送）")
    p_wh.add_argument("--lark-app-secret",
                      default=os.getenv("LARK_APP_SECRET") or os.getenv("FEISHU_APP_SECRET", ""),
                      help="Lark/飞书应用 App Secret")
    p_wh.add_argument("--lark-receive-id",
                      default=os.getenv("LARK_RECEIVE_ID") or os.getenv("FEISHU_RECEIVE_ID", ""),
                      help="Lark/飞书应用机器人推送目标（oc_xxx / ou_xxx / 邮箱）")
    p_wh.add_argument("--lark-domain", default=os.getenv("LARK_DOMAIN") or os.getenv("FEISHU_DOMAIN", "feishu"),
                      choices=["feishu", "lark"], help="Lark/飞书区域域名（默认 feishu）")

    p_tg = sub.add_parser("telegram", help="启动 Telegram Bot（长轮询指令）")
    p_tg.add_argument("--token", default=os.getenv("TELEGRAM_BOT_TOKEN", ""),
                      help="Telegram Bot Token（也可用环境变量 TELEGRAM_BOT_TOKEN）")
    p_tg.add_argument("--chat-id", default=os.getenv("TELEGRAM_CHAT_ID", ""),
                      help="允许的 chat id（多个逗号分隔；留空=响应所有人）")
    p_tg.add_argument("--once", action="store_true", help="只处理一轮待办更新后退出")
    p_tg.add_argument("--test", action="store_true", help="发送一条测试消息后退出")

    # ── v0.7.0 新增：Lark / 飞书 Bot ──
    def _add_lark_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--domain", choices=["feishu", "lark"], default=None,
                       help="区域域名：feishu=飞书(open.feishu.cn)，lark=Lark(open.larksuite.com)")
        p.add_argument("--app-id", default=os.getenv("LARK_APP_ID") or os.getenv("FEISHU_APP_ID", ""),
                       help="应用 App ID（也可用 LARK_APP_ID / FEISHU_APP_ID）")
        p.add_argument("--app-secret", default=os.getenv("LARK_APP_SECRET") or os.getenv("FEISHU_APP_SECRET", ""),
                       help="应用 App Secret")
        p.add_argument("--receive-id", default=os.getenv("LARK_RECEIVE_ID") or os.getenv("FEISHU_RECEIVE_ID", ""),
                       help="推送目标：chat_id(oc_xxx) / open_id(ou_xxx) / user_id / 邮箱")
        p.add_argument("--receive-id-type", default=os.getenv("LARK_RECEIVE_ID_TYPE") or os.getenv("FEISHU_RECEIVE_ID_TYPE", ""),
                       choices=["", "chat_id", "open_id", "union_id", "user_id", "email"],
                       help="接收方 ID 类型（默认按前缀自动判断）")
        p.add_argument("--webhook-url",
                       default=os.getenv("LARK_WEBHOOK_URL") or os.getenv("FEISHU_WEBHOOK_URL", ""),
                       help="自定义机器人 webhook 地址（无需 app 凭证，仅出站推送）")
        p.add_argument("--webhook-secret",
                       default=os.getenv("LARK_WEBHOOK_SECRET") or os.getenv("FEISHU_WEBHOOK_SECRET", ""),
                       help="自定义机器人签名密钥（可选）")
        p.add_argument("--verification-token",
                       default=os.getenv("LARK_VERIFICATION_TOKEN") or os.getenv("FEISHU_VERIFICATION_TOKEN", ""),
                       help="事件订阅 Verification Token（校验回调来源）")
        p.add_argument("--encrypt-key",
                       default=os.getenv("LARK_ENCRYPT_KEY") or os.getenv("FEISHU_ENCRYPT_KEY", ""),
                       help="事件订阅 Encrypt Key（开启事件加密时填写）")
        p.add_argument("--host", default="127.0.0.1", help="事件回调监听地址（默认 127.0.0.1）")
        p.add_argument("--port", type=int, default=8788, help="事件回调监听端口（默认 8788）")
        p.add_argument("--card", action="store_true", help="指令回复使用交互卡片（默认纯文本）")
        p.add_argument("--test", action="store_true", help="发送一条测试消息后退出")
        p.add_argument("--message", default=None, help="推送一条自定义文本消息后退出")

    p_lk = sub.add_parser("lark", help="Lark（国际版）/ 飞书 Bot：消息指令 + 推送")
    _add_lark_args(p_lk)
    p_fs = sub.add_parser("feishu", help="飞书 Bot（中国版，用法同 lark 命令）")
    _add_lark_args(p_fs)

    # ── v0.3.0 新增 ──
    p_wl = sub.add_parser("watchlist", help="管理自选股/观察列表")
    p_wl.add_argument("action", nargs="?", default="list", choices=["list", "create", "add", "remove", "delete"])
    p_wl.add_argument("--name", help="列表名称（create 时必填）")
    p_wl.add_argument("--list-id", type=int, default=None, help="列表 ID（不指定则用第一个）")
    p_wl.add_argument("--symbol", help="标的代码")
    p_wl.add_argument("--notes", default="", help="备注")

    p_pf = sub.add_parser("portfolio", help="管理持仓追踪")
    p_pf.add_argument("action", nargs="?", default="list", choices=["list", "summary", "add", "remove"])
    p_pf.add_argument("--symbol", help="标的代码")
    p_pf.add_argument("--entry-price", type=float, default=0, help="成本价")
    p_pf.add_argument("--quantity", type=float, default=0, help="数量")
    p_pf.add_argument("--entry-date", default="", help="入场日期")
    p_pf.add_argument("--id", type=int, default=0, help="持仓 ID")

    p_sent = sub.add_parser("sentiment", help="舆情情绪分析")
    p_sent.add_argument("symbol", help="标的代码")

    # ── v0.8.0 新增：策略市场 ──
    p_st = sub.add_parser("strategy", help="策略市场：浏览/搜索/安装/导出/评分策略")
    p_st.add_argument("action", nargs="?", default="list",
                      choices=["list", "search", "info", "install", "uninstall", "export", "rate", "refresh"])
    p_st.add_argument("target", nargs="?", default=None, help="策略 ID / 搜索关键词")
    p_st.add_argument("--installed", action="store_true", help="list: 只显示已安装策略")
    p_st.add_argument("--tag", default="", help="按标签过滤")
    p_st.add_argument("--source", default="", help="按来源过滤：builtin/community/remote/installed")
    p_st.add_argument("--file", default=None, help="install: 从导出的策略包文件安装")
    p_st.add_argument("--output", default=None, help="export: 输出文件路径")
    p_st.add_argument("--stars", type=int, default=0, help="rate: 1-5 星")
    p_st.add_argument("--comment", default="", help="rate: 评论")
    p_st.add_argument("--force", action="store_true", help="install: 覆盖已安装策略")
    p_st.add_argument("--json", action="store_true", help="输出 JSON")

    # ── v1.0.0 新增：实盘/模拟盘交易 ──
    p_tr = sub.add_parser("trade", help="实盘/模拟盘交易（默认模拟盘纸面交易）")
    p_tr.add_argument("action", nargs="?", default="summary",
                      choices=["init", "summary", "buy", "sell", "orders", "positions", "run", "exits", "kill", "config"])
    p_tr.add_argument("symbols", nargs="*", help="标的代码（buy/sell/run/kill on|off）")
    p_tr.add_argument("--account", default="default", help="账户名（默认 default）")
    p_tr.add_argument("--qty", type=float, default=0, help="数量（buy/sell 必填）")
    p_tr.add_argument("--price", type=float, default=None, help="指定参考成交价（默认自动取行情）")
    p_tr.add_argument("--limit", type=float, default=None, help="限价单价格（不填=市价单）")
    p_tr.add_argument("--strategy", default="ma_cross", help="run 使用：内置/市场策略 ID 或 analyze")
    p_tr.add_argument("--cash", type=float, default=100000, help="init: 初始资金")
    p_tr.add_argument("--set", dest="sets", action="append", default=[], help="config: key=value，可多次")
    p_tr.add_argument("--broker-url", default="", help="通过 WebhookBroker 网关下单（实盘桥接）")
    p_tr.add_argument("--secret", default="", help="broker 网关密钥（X-Alphalith-Secret）")
    p_tr.add_argument("--force", action="store_true", help="init: 重置已有账户")
    p_tr.add_argument("--recent", type=int, default=20, help="orders: 显示最近 N 条（默认 20）")
    p_tr.add_argument("--json", action="store_true", help="输出 JSON")

    # ── v1.0.0 新增：多语言文档站点 ──
    p_docs = sub.add_parser("docs", help="生成多语言静态文档站点（zh/en/ja）")
    p_docs.add_argument("--lang", default="all", help="语言：zh/en/ja/all（默认 all）")
    p_docs.add_argument("--output", default="alphalith_docs", help="输出目录（默认 alphalith_docs）")

    args = parser.parse_args(argv)

    if args.cmd == "analyze":
        try:
            d = analyze(args.symbol, depth=args.depth, persist=not args.no_save)
        except UnknownSymbolError as e:
            print(f"❌ {e}")
            return 2
        if args.json:
            print(json.dumps(d.to_adp_json(), ensure_ascii=False, indent=2, default=str))
        else:
            print(render(d))
            if not args.no_save:
                print(f"📚 已记入决策日志：{journal.db_path()}")
        return 0

    if args.cmd == "compare":
        from .comparison import (
            compare, render_compare_text, render_compare_html as render_cmp_html,
        )
        try:
            cmp_res = compare(args.symbols, depth=args.depth, persist=False)
        except ValueError as e:
            print(f"❌ {e}")
            return 2
        if args.json:
            print(json.dumps(cmp_res.to_dict(), ensure_ascii=False, indent=2, default=str))
        else:
            print(render_compare_text(cmp_res))
        if args.html:
            from pathlib import Path as _P
            p = _P(args.html).expanduser().resolve()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(render_cmp_html(cmp_res), encoding="utf-8")
            print(f"\n📄 跨市场对比 HTML 已生成：{p}")
        return 0 if cmp_res.rows else 1

    if args.cmd == "analyze-batch":
        results = []
        ok = fail = 0
        for sym in args.symbols:
            print(f"\n{'═'*72}\n▶ 分析：{sym}\n{'═'*72}")
            try:
                d = analyze(sym, depth=args.depth, persist=not args.no_save)
                ok += 1
                if args.json:
                    results.append({"input": sym, "ok": True, "decision": d.to_adp_json()})
                else:
                    print(render(d))
            except UnknownSymbolError as e:
                fail += 1
                print(f"❌ 跳过 {sym}：{e}")
                if args.json:
                    results.append({"input": sym, "ok": False, "error": str(e)})
            except Exception as e:
                fail += 1
                print(f"❌ {sym} 分析异常：{e}")
                if args.json:
                    results.append({"input": sym, "ok": False, "error": str(e)})
        if args.json:
            print(json.dumps(
                {"ok": ok, "fail": fail, "results": results},
                ensure_ascii=False, indent=2, default=str,
            ))
        else:
            print(f"\n📊 批量完成：成功 {ok} 个，失败 {fail} 个，共 {len(args.symbols)} 个")
            if not args.no_save:
                print(f"📚 决策日志：{journal.db_path()}")
        return 0 if fail == 0 else 1

    if args.cmd == "backtest":
        try:
            r = run_backtest(
                args.symbol, days=args.days, horizon=args.horizon,
                strategy=args.strategy,
            )
        except (UnknownSymbolError, MarketplaceError) as e:
            print(f"❌ {e}")
            return 2
        if args.json:
            print(json.dumps(backtest_to_dict(r), ensure_ascii=False, indent=2))
        else:
            print(render_backtest(r))
        if args.html and args.compare:
            from pathlib import Path as _P
            try:
                r2 = run_backtest(
                    args.symbol, days=args.days, horizon=args.horizon,
                    strategy=args.compare,
                )
            except Exception as e:
                print(f"❌ 对比策略 {args.compare} 执行失败：{e}")
                return 1

            # 若对比双方有 LLM 策略，让 LLM 生成对比评语
            llm_review = ""
            if args.strategy == "llm" or args.compare == "llm":
                llm_review = _generate_llm_review(r, r2)

            html = backtest_render_compare_html(r, r2, llm_review=llm_review)
            p = _P(args.html).expanduser().resolve()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(html, encoding="utf-8")
            print(f"\n📄 策略对比 HTML 报告已生成：{p}")
            if llm_review:
                preview = llm_review[:120].replace("\n", " ")
                print(f"🤖 LLM 评语：{preview}...")
        elif args.html:
            from pathlib import Path as _P
            html = backtest_render_html(r)
            p = _P(args.html).expanduser().resolve()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(html, encoding="utf-8")
            print(f"\n📄 HTML 报告已生成：{p}")
        return 0

    if args.cmd == "history":
        rows = journal.history(symbol=args.symbol, limit=args.limit)
        if not rows:
            print("（决策日志为空）")
            return 0
        print(f"决策日志（共 {len(rows)} 条，库：{journal.db_path()}）")
        print("─" * 96)
        print(f"{'时间':<20} {'标的':<14} {'市场':<8} {'决策':<5} {'置信':<5} {'手数':<6} {'入场价':<10} {'LLM':<10} {'tok':<6}")
        print("─" * 96)
        for r in rows:
            ts = r["ts"][:19].replace("T", " ")
            print(
                f"{ts:<20} {r['symbol']:<14} {r['market']:<8} {r['action']:<5} "
                f"{r['confidence']:<5.2f} {r['shares']:<6} {r['entry_price']:<10.2f} "
                f"{(r['llm'] or '-'):<10} {(r['llm_total_tokens'] or 0):<6}"
            )
        return 0

    if args.cmd == "review":
        stats = journal.review(symbol=args.symbol)
        if args.json:
            print(json.dumps(stats, ensure_ascii=False, indent=2))
            return 0
        if "error" in stats:
            print(f"复盘失败：{stats['error']}")
            return 1
        scope = f"标的 {args.symbol}" if args.symbol else "全部决策"
        print(f"📊 决策复盘 · {scope}")
        print("─" * 60)
        print(f"总数：{stats['total']}    平均置信度：{stats['avg_confidence']:.2f}    "
              f"累计 token：{stats['tokens_total']:,}")
        if stats["by_action"]:
            print(f"按决策：{dict(stats['by_action'])}")
        if stats["by_llm"]:
            print(f"按 LLM：{dict(stats['by_llm'])}")
        if stats["by_source"]:
            print(f"按数据源：{dict(stats['by_source'])}")
        if stats["latest"]:
            print("\n最近 5 条：")
            for r in stats["latest"]:
                ts = r["ts"][:19].replace("T", " ")
                print(f"  {ts}  {r['symbol']:<14} {r['action']:<5} "
                      f"conf={r['confidence']:.2f}  @ {r['entry_price']:.2f} × {r['shares']}")
        return 0

    if args.cmd == "dashboard":
        from pathlib import Path as _P
        from .dashboard import DashboardConfig, render_dashboard
        syms = [s.strip() for s in args.symbols.split(",") if s.strip()]
        cfg = DashboardConfig(symbols=syms)
        html = render_dashboard(cfg)
        p = _P(args.output).expanduser().resolve()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(html, encoding="utf-8")
        print(f"📊 Dashboard 已生成：{p}")
        print(f"   监控标的：{', '.join(syms)}")
        print(f"   用浏览器打开即可查看")
        return 0

    if args.cmd == "gui":
        from .gui import start_gui
        server, thread = start_gui(port=args.port, open_browser=not args.no_browser)
        try:
            while thread.is_alive():
                thread.join(1)
        except KeyboardInterrupt:
            print("\n  收到中断信号，正在停止...")
            server.shutdown()
        return 0

    # ── v0.6.0 新增 ──
    if args.cmd == "webhook":
        from .webhook import WebhookConfig, run_webhook_server
        cfg = WebhookConfig(
            host=args.host,
            port=args.port,
            secret=args.secret,
            depth=args.depth,
            analyze=not args.no_analyze,
            persist=args.persist,
            telegram_token=args.telegram_token,
            telegram_chat_id=args.telegram_chat_id,
            lark_webhook_url=args.lark_webhook_url,
            lark_webhook_secret=args.lark_webhook_secret,
            lark_app_id=args.lark_app_id,
            lark_app_secret=args.lark_app_secret,
            lark_receive_id=args.lark_receive_id,
            lark_domain=args.lark_domain,
        )
        server, _thread = run_webhook_server(cfg)
        host, port = server.server_address[:2]
        print(f"📡 Alphalith Webhook 已启动：http://{host}:{port}")
        print(f"   TradingView 告警地址：http://{host}:{port}/webhook/tradingview")
        print(f"   健康检查：http://{host}:{port}/health")
        print(f"   Secret 校验：{'开启' if cfg.secret else '关闭（建议加 --secret）'}")
        print(f"   自动分析：{'开启 · ' + cfg.depth if cfg.analyze else '关闭'}")
        print(f"   Telegram 推送：{'开启' if (cfg.telegram_token and cfg.telegram_chat_id) else '关闭'}")
        _lark_on = bool(cfg.lark_webhook_url) or bool(
            cfg.lark_app_id and cfg.lark_app_secret and cfg.lark_receive_id
        )
        print(f"   Lark/飞书 推送：{'开启' if _lark_on else '关闭'}")
        print("   按 Ctrl+C 停止")
        try:
            while True:
                import time as _time
                _time.sleep(1)
        except KeyboardInterrupt:
            print("\n  收到中断信号，正在停止...")
            server.shutdown()
            server.server_close()
        return 0

    if args.cmd == "telegram":
        from .telegram import (
            TelegramBot, TelegramConfig, TelegramError, TelegramPoller,
        )
        token = (args.token or "").strip()
        if not token:
            print("❌ 缺少 Telegram Bot Token：--token 或环境变量 TELEGRAM_BOT_TOKEN")
            return 2
        chat_ids = [c.strip() for c in (args.chat_id or "").split(",") if c.strip()]
        cfg = TelegramConfig(token=token, chat_id=chat_ids[0] if chat_ids else "")
        bot = TelegramBot(cfg)

        if args.test:
            if not cfg.chat_id:
                print("❌ --test 需要同时指定 --chat-id")
                return 2
            try:
                bot.send_message(
                    "✅ Alphalith · 慧投 Telegram Bot 已连接。发送 /help 查看指令。",
                    chat_id=cfg.chat_id,
                )
            except TelegramError as e:
                print(f"❌ 发送失败：{e}")
                return 1
            print(f"✅ 测试消息已发送到 chat_id={cfg.chat_id}")
            return 0

        poller = TelegramPoller(bot, allowed_chat_ids=chat_ids or None)
        if args.once:
            try:
                n = poller.poll_once(timeout=0)
            except TelegramError as e:
                print(f"❌ 拉取更新失败：{e}")
                return 1
            print(f"✅ 本轮处理并回复 {n} 条消息")
            return 0

        try:
            me = bot.get_me()
            print(f"🤖 Telegram Bot 已启动：@{me.get('username', '?')}（Ctrl+C 停止）")
        except TelegramError as e:
            print(f"❌ 无法连接 Telegram：{e}")
            return 1
        print(f"   允许的 chat id：{', '.join(chat_ids) if chat_ids else '全部（不限制）'}")
        print("   指令：/analyze /compare /backtest /help")
        try:
            poller.poll_forever()
        except KeyboardInterrupt:
            print("\n  收到中断信号，已停止。")
        return 0

    # ── v0.7.0 新增：Lark / 飞书 Bot ──
    if args.cmd in ("lark", "feishu"):
        from .lark import (
            DOMAIN_LABELS, LarkBot, LarkConfig, LarkError, run_lark_event_server,
        )
        default_domain = "feishu" if args.cmd == "feishu" else "lark"
        domain = args.domain or os.getenv("LARK_DOMAIN") or os.getenv("FEISHU_DOMAIN") or default_domain
        cfg = LarkConfig(
            app_id=(args.app_id or "").strip(),
            app_secret=(args.app_secret or "").strip(),
            domain=domain,
            receive_id=(args.receive_id or "").strip(),
            receive_id_type=args.receive_id_type or "",
            verification_token=(args.verification_token or "").strip(),
            encrypt_key=(args.encrypt_key or "").strip(),
            webhook_url=(args.webhook_url or "").strip(),
            webhook_secret=(args.webhook_secret or "").strip(),
            host=args.host,
            port=args.port,
            use_card=bool(args.card),
        )
        bot = LarkBot(cfg)
        label = DOMAIN_LABELS.get(domain, domain)

        if args.test:
            try:
                bot.send("✅ Alphalith · 慧投 Lark / 飞书 Bot 已连接。发送 /help 查看指令。")
            except LarkError as e:
                print(f"❌ 发送失败：{e}")
                return 1
            print(f"✅ 测试消息已发送（{label}）")
            return 0

        if args.message is not None:
            try:
                bot.send(args.message)
            except LarkError as e:
                print(f"❌ 发送失败：{e}")
                return 1
            print(f"✅ 消息已发送（{label}）")
            return 0

        if not (cfg.app_id and cfg.app_secret):
            if cfg.webhook_url:
                print("❌ 当前仅配置了自定义机器人 webhook（只能出站推送）。")
                print('   用 --test 或 --message "..." 推送；要接收指令请配置 --app-id/--app-secret。')
            else:
                print("❌ 缺少 Lark/飞书应用凭证：需要 --app-id 和 --app-secret（或 --webhook-url 仅推送）")
            return 2

        server, _thread = run_lark_event_server(cfg, bot=bot)
        host, port = server.server_address[:2]
        print(f"🤖 Alphalith · 慧投 {label} Bot 事件服务已启动：http://{host}:{port}/lark/events")
        print("   在开放平台「事件与回调」把请求地址设为上面的 URL，并订阅 im.message.receive_v1")
        print(f"   Verification Token：{'已配置' if cfg.verification_token else '未配置（建议配置）'}")
        print(f"   事件加密：{'已开启（AES-256-CBC + 签名校验）' if cfg.encrypt_key else '未开启'}")
        print(f"   健康检查：http://{host}:{port}/health")
        print("   指令：/analyze /compare /backtest /id /help（按 Ctrl+C 停止）")
        try:
            while True:
                import time as _time
                _time.sleep(1)
        except KeyboardInterrupt:
            print("\n  收到中断信号，正在停止...")
            server.shutdown()
            server.server_close()
        return 0

    # ── v0.3.0 新增 ──
    if args.cmd == "watchlist":
        from .watchlist import create_list, delete_list, list_lists, list_items, add_item, remove_item_by_symbol
        if args.action == "list":
            lists = list_lists()
            if not lists:
                print("（暂无自选列表，用 watchlist create --name 创建）")
                return 0
            for lst in lists:
                items = list_items(lst["id"])
                print(f"\n📋 {lst['name']} (id={lst['id']}, {len(items)} 个标的)")
                print("─" * 60)
                if items:
                    for it in items:
                        print(f"  {it['symbol']:<14} {it['name']:<12} {it['market']:<10} {it.get('notes','')}")
                else:
                    print("  （空）")
        elif args.action == "create":
            if not args.name:
                print("❌ --name 必填")
                return 1
            r = create_list(args.name)
            print(f"✅ 列表已创建: {r['name']} (id={r['id']})")
        elif args.action == "add":
            if not args.symbol:
                print("❌ --symbol 必填")
                return 1
            # Auto-select list
            lid = args.list_id
            if lid is None:
                lists = list_lists()
                if not lists:
                    print("❌ 暂无列表，请先 create")
                    return 1
                lid = lists[0]["id"]
            add_item(lid, args.symbol, notes=args.notes)
            print(f"✅ {args.symbol} 已加入列表 {lid}")
        elif args.action == "remove":
            if not args.symbol:
                print("❌ --symbol 必填")
                return 1
            lid = args.list_id
            if lid is None:
                lists = list_lists()
                if not lists:
                    print("❌ 暂无列表")
                    return 1
                lid = lists[0]["id"]
            remove_item_by_symbol(lid, args.symbol)
            print(f"✅ {args.symbol} 已从列表 {lid} 移除")
        elif args.action == "delete":
            lid = args.list_id
            if lid is None:
                lists = list_lists()
                if not lists:
                    print("❌ 暂无列表")
                    return 1
                lid = lists[0]["id"]
            delete_list(lid)
            print(f"✅ 列表 {lid} 已删除")
        return 0

    if args.cmd == "portfolio":
        from .portfolio import add_position, remove_position, list_positions, get_summary
        if args.action in ("list", "summary"):
            s = get_summary()
            if s["count"] == 0:
                print("（暂无持仓记录）")
                return 0
            print(f"\n💼 持仓汇总：{s['count']} 只")
            print(f"总成本: ¥{s['total_cost']:,.2f}  总市值: ¥{s['total_value']:,.2f}  盈亏: {s['total_pnl']:+,.2f} ({s['total_pnl_pct']:+.2f}%)")
            print("─" * 80)
            for p in s["positions"]:
                pnl_s = f"{p['pnl']:+,.2f} ({p['pnl_pct']:+.2f}%)"
                print(f"  {p['symbol']:<14} 成本:{p['entry_price']:.2f} 现价:{p['current_price']:.2f} "
                      f"×{p['quantity']:<8} 市值:¥{p['market_value']:,.2f}  盈亏:{pnl_s}")
        elif args.action == "add":
            if not args.symbol or not args.entry_price:
                print("❌ --symbol 和 --entry-price 必填")
                return 1
            add_position(args.symbol, args.entry_price, args.quantity or 1,
                        entry_date=args.entry_date)
            print(f"✅ 持仓已添加: {args.symbol} @ {args.entry_price} × {args.quantity or 1}")
        elif args.action == "remove":
            if not args.id:
                print("❌ --id 必填")
                return 1
            remove_position(args.id)
            print(f"✅ 持仓 id={args.id} 已删除")
        return 0

    if args.cmd == "sentiment":
        from .sentiment import analyze as sentiment_analyze
        try:
            report = sentiment_analyze(args.symbol)
            emo = {"bullish": "🐂 偏多", "bearish": "🐻 偏空", "neutral": "😐 中性"}
            print(f"\n📰 舆情分析: {report.name or report.symbol}")
            print(f"{emo.get(report.overall_sentiment, report.overall_sentiment)}  指数: {report.overall_score}/100  置信: {report.confidence:.0%}")
            print(f"摘要: {report.summary}")
            print(f"数据源: {report.data_source}")
            if report.headlines:
                print(f"\n新闻标题 ({len(report.headlines)} 条):")
                for h in report.headlines:
                    em = {"bullish": "🟢", "bearish": "🔴", "neutral": "🟡"}
                    print(f"  {em.get(h.sentiment, '⚪')} [{h.score}] {h.title}")
        except Exception as e:
            print(f"❌ 舆情分析失败: {e}")
            return 1
        return 0

    # ── v0.8.0 策略市场 ──
    if args.cmd == "strategy":
        from . import marketplace as mk

        def _strategy_line(m) -> str:
            r = mk.rating_summary(m.id)
            stars = f"  ★{r['average']:.1f}({r['count']})" if r["count"] else ""
            return f"  {m.id:<24} [{m.source:<9}] {m.name} v{m.version} — {m.description}{stars}"

        try:
            if args.action in ("list", "search"):
                if args.action == "search":
                    if not args.target:
                        print("❌ 请提供搜索关键词")
                        return 1
                    items = mk.search(args.target, tag=args.tag, source=args.source)
                else:
                    items = mk.search(tag=args.tag, source=args.source)
                if args.action == "list" and args.installed:
                    items = [m for m in items if m.source == "installed"]
                if not items:
                    print("（暂无策略）" if args.action == "list" else f"（未找到与『{args.target}』匹配的策略）")
                    return 0
                if args.json:
                    print(json.dumps(
                        [{**m.to_dict(), "source": m.source} for m in items],
                        ensure_ascii=False, indent=2,
                    ))
                else:
                    for m in items:
                        print(_strategy_line(m))
                return 0

            if args.action == "info":
                if not args.target:
                    print("❌ 请提供策略 ID")
                    return 1
                m = mk.get_manifest(args.target)
                if m is None:
                    print(f"❌ 未知策略：{args.target}")
                    return 1
                r = mk.rating_summary(m.id)
                if args.json:
                    print(json.dumps(
                        {"manifest": {**m.to_dict(), "source": m.source}, "rating": r},
                        ensure_ascii=False, indent=2,
                    ))
                else:
                    print(f"\n🧩 {m.name}  (id={m.id}, v{m.version})")
                    print(f"    类型: {m.kind} / 来源: {m.source} / 作者: {m.author}")
                    print(f"    描述: {m.description}")
                    print(f"    标签: {', '.join(m.tags) or '-'}")
                    if m.builtin:
                        print(f"    内置实现: {m.builtin}")
                    if m.params:
                        print(f"    参数: {json.dumps(m.params, ensure_ascii=False)}")
                    if m.kind == "rule":
                        print(f"    规则: {json.dumps(m.rules, ensure_ascii=False)[:300]}")
                    if m.kind == "plugin":
                        print(f"    插件代码: {len(m.code)} 字符（执行前请确认来源可信）")
                    if r["count"]:
                        print(f"    评分: ★{r['average']:.2f}（{r['count']} 人）")
                        for c in r["comments"][-3:]:
                            if c["comment"]:
                                print(f"      ★{c['stars']} {c['comment']}")
                return 0

            if args.action == "install":
                if args.file:
                    m = mk.install_file(args.file, force=args.force)
                else:
                    if not args.target:
                        print("❌ 请提供策略 ID 或 --file")
                        return 1
                    m = mk.install(args.target, force=args.force)
                print(f"✅ 策略已安装：{m.id}（{m.name}, v{m.version}）")
                return 0

            if args.action == "uninstall":
                if not args.target:
                    print("❌ 请提供策略 ID")
                    return 1
                if mk.uninstall(args.target):
                    print(f"✅ 已卸载：{args.target}")
                    return 0
                print(f"❌ 未安装：{args.target}")
                return 1

            if args.action == "export":
                if not args.target or not args.output:
                    print("❌ export 需要策略 ID 和 --output 路径")
                    return 1
                p = mk.export_strategy(args.target, args.output)
                print(f"📦 策略包已导出：{p}")
                return 0

            if args.action == "rate":
                if not args.target:
                    print("❌ 请提供策略 ID")
                    return 1
                if args.stars < 1:
                    print("❌ 请用 --stars 1-5 评分")
                    return 1
                r = mk.rate(args.target, args.stars, args.comment)
                print(f"✅ 已评分：{args.target} 平均 ★{r['average']:.2f}（{r['count']} 人）")
                return 0

            if args.action == "refresh":
                items = mk.refresh_registry()
                print(f"✅ 远程索引已刷新：{len(items)} 个策略")
                return 0
        except MarketplaceError as e:
            print(f"❌ {e}")
            return 1
        return 0

    # ── v1.0.0 实盘/模拟盘交易 ──
    if args.cmd == "trade":
        from . import trading as tr

        acct = args.account

        def _order_line(o: dict) -> str:
            icon = {"filled": "✅", "open": "⏳", "rejected": "❌", "cancelled": "🚫"}.get(o["status"], "•")
            px = f" @ {o['filled_price']:.3f}" if o.get("filled_price") else ""
            extra = f"  原因：{o['note']}" if o.get("note") else ""
            return (
                f"{icon} #{o['id']} {o['side']} {o['symbol']} × {o['quantity']:g}{px} "
                f"[{o['status']}] 费用 {o['fee']:.2f} 税 {o['tax']:.2f}{extra}"
            )

        try:
            if args.action == "init":
                acc = tr.create_account(acct, args.cash, reset=args.force)
                print(f"✅ 账户已就绪：{acc['name']}  初始资金 ¥{acc['initial_cash']:,.2f}  现金 ¥{acc['cash']:,.2f}")
                return 0

            if args.action == "summary":
                s = tr.account_summary(acct, price_fn=tr.quote_price)
                if args.json:
                    print(json.dumps(s, ensure_ascii=False, indent=2, default=str))
                else:
                    print(f"\n💼 交易账户：{s['account']}")
                    print(f"现金: ¥{s['cash']:,.2f}  持仓市值: ¥{s['market_value']:,.2f}  总权益: ¥{s['equity']:,.2f}")
                    print(f"初始资金: ¥{s['initial_cash']:,.2f}  收益率: {s['total_return_pct']:+.2f}%  "
                          f"已实现: ¥{s['realized_pnl']:+,.2f}  浮盈: ¥{s['unrealized_pnl']:+,.2f}")
                    if s["positions"]:
                        print("─" * 72)
                        for p in s["positions"]:
                            print(f"  {p['symbol']:<12} ×{p['quantity']:<8g} 成本 {p['avg_cost']:.3f}  "
                                  f"现价 {p['price']:.3f}  市值 ¥{p['market_value']:,.2f}  "
                                  f"浮盈 ¥{p['unrealized_pnl']:+,.2f}")
                return 0

            if args.action in ("buy", "sell"):
                if not args.symbols:
                    print("❌ 请指定标的代码")
                    return 1
                if args.qty <= 0:
                    print("❌ --qty 必填且需大于 0")
                    return 1
                symbol = args.symbols[0]
                order_type = "limit" if args.limit is not None else "market"
                if args.broker_url:
                    broker = tr.WebhookBroker(args.broker_url, account=acct, secret=args.secret)
                    res = broker.submit_order(
                        symbol, args.action, args.qty, order_type=order_type,
                        limit_price=args.limit, reason="CLI 手动下单", account=acct,
                    )
                    if args.json:
                        print(json.dumps(res, ensure_ascii=False, indent=2))
                    elif res.get("ok"):
                        msg = f" — {res['message']}" if res.get("message") else ""
                        print(f"✅ 网关已受理：{res.get('order_id', '')} [{res.get('status')}] "
                              f"成交价 {res.get('filled_price', 0):.3f} 数量 {res.get('filled_qty', 0):g}{msg}")
                    else:
                        print(f"❌ 网关下单失败：{res.get('error') or res.get('message')}")
                    return 0 if res.get("ok") else 1
                order = tr.place_order(
                    acct, symbol, args.action, args.qty, price=args.price,
                    order_type=order_type, limit_price=args.limit, reason="CLI 手动下单",
                )
                if args.json:
                    print(json.dumps(order, ensure_ascii=False, indent=2))
                else:
                    print(_order_line(order))
                return 0 if order["status"] in ("filled", "open") else 1

            if args.action == "orders":
                orders = tr.get_orders(acct, limit=args.recent)
                if args.json:
                    print(json.dumps(orders, ensure_ascii=False, indent=2))
                else:
                    if not orders:
                        print("（暂无订单）")
                    for o in orders:
                        print(_order_line(o))
                return 0

            if args.action == "positions":
                positions = tr.get_positions(acct, price_fn=tr.quote_price)
                if args.json:
                    print(json.dumps(positions, ensure_ascii=False, indent=2))
                else:
                    if not positions:
                        print("（暂无持仓）")
                    for p in positions:
                        print(f"  {p['symbol']:<12} ×{p['quantity']:<8g} 可用 {p['available_qty']:g}  "
                              f"成本 {p['avg_cost']:.3f}  现价 {p['price']:.3f}  "
                              f"市值 ¥{p['market_value']:,.2f}  浮盈 {p['unrealized_pnl_pct']:+.2f}%")
                return 0

            if args.action == "run":
                if not args.symbols:
                    print("❌ 请至少指定一个标的代码")
                    return 1
                results = tr.run_signals(acct, args.symbols, strategy=args.strategy, price_fn=tr.quote_price)
                if args.json:
                    print(json.dumps(results, ensure_ascii=False, indent=2, default=str))
                else:
                    for r in results:
                        mark = "✅" if r["executed"] else "•"
                        line = (f"{mark} {r['symbol']} → {r['action']}（置信 {r['confidence']:.0%}）"
                                f" {r.get('signal_reason', '')}")
                        if r["order"]:
                            line += f"\n    {_order_line(r['order'])}"
                        elif r.get("reason"):
                            line += f" — {r['reason']}"
                        print(line)
                return 0

            if args.action == "exits":
                res = tr.check_exits(acct, price_fn=tr.quote_price, auto=True)
                if args.json:
                    print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
                elif not res:
                    print("（未触发止损/止盈）")
                else:
                    for e in res:
                        print(f"{'✅' if e['executed'] else '⚠️'} {e['symbol']} {e['trigger']} "
                              f"盈亏 {e['pnl_pct']:+.2f}% 数量 {e['quantity']:g} {e.get('reason', '')}")
                return 0

            if args.action == "kill":
                state = args.symbols[0].lower() if args.symbols else "on"
                on = state not in ("off", "false", "0", "no")
                cfg = tr.set_config(kill_switch=on)
                print(f"🛑 熔断开关：{'开启（禁止买入）' if cfg['kill_switch'] else '关闭（允许买入）'}")
                return 0

            if args.action == "config":
                if args.sets:
                    updates: dict = {}
                    for item in args.sets:
                        if "=" not in item:
                            print(f"❌ 配置格式应为 key=value：{item}")
                            return 1
                        k, v = item.split("=", 1)
                        updates[k.strip()] = v.strip()
                    cfg = tr.set_config(**updates)
                else:
                    cfg = tr.get_config()
                if args.json:
                    print(json.dumps(cfg, ensure_ascii=False, indent=2))
                else:
                    for k, v in cfg.items():
                        print(f"  {k:<22} {v}")
                return 0
        except (ValueError, MarketplaceError, UnknownSymbolError) as e:
            print(f"❌ {e}")
            return 1
        return 0

    # ── v1.0.0 多语言文档站点 ──
    if args.cmd == "docs":
        from .docs_site import available_langs, build_site
        langs = None if args.lang == "all" else [x.strip() for x in args.lang.split(",") if x.strip()]
        try:
            files = build_site(args.output, langs=langs)
        except (ValueError, FileNotFoundError) as e:
            print(f"❌ {e}")
            return 1
        print(f"📚 文档站点已生成：{len(files)} 个文件 → {args.output}/")
        for l in (langs or available_langs()):
            print(f"   - {args.output}/{l}/index.html")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
