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
                     choices=["ma_cross", "macd", "rsi", "bollinger", "momentum", "reversal", "llm"],
                     help="ma_cross/macd/rsi/bollinger/momentum/reversal=纯技术 / llm=每根 K 线调一次 LLM")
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
        except UnknownSymbolError as e:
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

    return 1


if __name__ == "__main__":
    sys.exit(main())
