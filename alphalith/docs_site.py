"""
Docs Site — v1.0 多语言文档站点生成器（零依赖静态站点）。

源文件：``alphalith/docs_content/<lang>/<page>.md``
支持语言：zh（简体中文）/ en（English）/ ja（日本語）

用法：
    from alphalith.docs_site import build_site
    build_site("site")          # 生成 site/<lang>/<page>.html + site/index.html

CLI：
    alphalith docs --output site
    alphalith docs --lang en --output site
"""
from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Optional

LANGS: dict[str, str] = {"zh": "简体中文", "en": "English", "ja": "日本語"}
PAGE_ORDER = ["index", "marketplace", "trading"]
CONTENT_DIR = Path(__file__).resolve().parent / "docs_content"


# ────────────────────────────────────────────────────────────
# 内容发现
# ────────────────────────────────────────────────────────────
def available_langs() -> list[str]:
    found = [d.name for d in CONTENT_DIR.iterdir() if d.is_dir() and list(d.glob("*.md"))] if CONTENT_DIR.exists() else []
    ordered = [l for l in LANGS if l in found]
    ordered += sorted(l for l in found if l not in LANGS)
    return ordered


def available_pages(lang: str) -> list[str]:
    d = CONTENT_DIR / lang
    if not d.is_dir():
        return []
    slugs = [p.stem for p in d.glob("*.md")]
    ordered = [s for s in PAGE_ORDER if s in slugs]
    ordered += sorted(s for s in slugs if s not in PAGE_ORDER)
    return ordered


def read_page(lang: str, page: str) -> str:
    p = CONTENT_DIR / lang / f"{page}.md"
    return p.read_text(encoding="utf-8") if p.exists() else ""


# ────────────────────────────────────────────────────────────
# 轻量 Markdown → HTML
# ────────────────────────────────────────────────────────────
def _slugify(text: str) -> str:
    plain = re.sub(r"[`*]", "", text).strip().lower()
    slug = re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff\u3040-\u30ff]+", "-", plain).strip("-")
    return slug or "section"


def _inline(text: str) -> str:
    tokens: list[str] = []

    def _code(m: re.Match) -> str:
        tokens.append("<code>" + html.escape(m.group(1), quote=False) + "</code>")
        return f"\x00{len(tokens) - 1}\x00"

    text = re.sub(r"`([^`]+)`", _code, text)
    text = html.escape(text, quote=False)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(
        r"\[([^\]]+)\]\(([^)\s]+)\)",
        lambda m: f'<a href="{html.escape(m.group(2), quote=True)}">{m.group(1)}</a>',
        text,
    )
    for i, tok in enumerate(tokens):
        text = text.replace(f"\x00{i}\x00", tok)
    return text


def _extract_headings(md: str) -> list[tuple[int, str, str]]:
    """返回 [(level, 纯文本, 锚点 id)]，id 规则与 md_to_html 完全一致。"""
    out: list[tuple[int, str, str]] = []
    counts: dict[str, int] = {}
    in_code = False
    for line in md.replace("\r\n", "\n").split("\n"):
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        m = re.match(r"^(#{1,4})\s+(.*)$", line.strip())
        if not m:
            continue
        level = len(m.group(1))
        text = m.group(2).strip()
        base = _slugify(text)
        counts[base] = counts.get(base, 0) + 1
        hid = base if counts[base] == 1 else f"{base}-{counts[base]}"
        out.append((level, re.sub(r"[`*]", "", text), hid))
    return out


def md_to_html(md: str) -> str:
    """极简 Markdown 渲染：标题 / 段落 / 代码块 / 行内代码 / 列表 / 引用 / 链接 / 加粗 / 分割线。"""
    lines = md.replace("\r\n", "\n").split("\n")
    n = len(lines)
    i = 0
    out: list[str] = []
    counts: dict[str, int] = {}

    def _heading_id(text: str) -> str:
        base = _slugify(text)
        counts[base] = counts.get(base, 0) + 1
        return base if counts[base] == 1 else f"{base}-{counts[base]}"

    def _is_block_start(line: str) -> bool:
        s = line.strip()
        return (
            s.startswith("```")
            or bool(re.match(r"^#{1,4}\s+", s))
            or s in ("---", "***", "___")
            or s.startswith(">")
            or bool(re.match(r"^\s*([-*]|\d+\.)\s+", line))
        )

    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            i += 1
            buf: list[str] = []
            while i < n and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            if i < n:
                i += 1  # 跳过结束围栏
            cls = f' class="language-{html.escape(lang, quote=True)}"' if lang else ""
            out.append(f"<pre><code{cls}>{html.escape(chr(10).join(buf))}</code></pre>")
            continue
        m = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if m:
            level = len(m.group(1))
            text = m.group(2).strip()
            hid = _heading_id(text)
            out.append(f'<h{level} id="{hid}">{_inline(text)}</h{level}>')
            i += 1
            continue
        if stripped in ("---", "***", "___"):
            out.append("<hr>")
            i += 1
            continue
        if stripped.startswith(">"):
            buf = []
            while i < n and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip()[1:].strip())
                i += 1
            out.append("<blockquote><p>" + _inline(" ".join(buf)) + "</p></blockquote>")
            continue
        if re.match(r"^\s*[-*]\s+", line):
            items: list[str] = []
            while i < n and re.match(r"^\s*[-*]\s+", lines[i]):
                items.append(re.sub(r"^\s*[-*]\s+", "", lines[i]).strip())
                i += 1
            out.append("<ul>" + "".join(f"<li>{_inline(it)}</li>" for it in items) + "</ul>")
            continue
        if re.match(r"^\s*\d+\.\s+", line):
            items = []
            while i < n and re.match(r"^\s*\d+\.\s+", lines[i]):
                items.append(re.sub(r"^\s*\d+\.\s+", "", lines[i]).strip())
                i += 1
            out.append("<ol>" + "".join(f"<li>{_inline(it)}</li>" for it in items) + "</ol>")
            continue
        buf = []
        while i < n and lines[i].strip() and not _is_block_start(lines[i]):
            buf.append(lines[i].strip())
            i += 1
        if buf:
            out.append("<p>" + _inline(" ".join(buf)) + "</p>")
        else:
            # 防死循环：未知块起始（例如孤立的列表符号）按段落消费一行
            out.append("<p>" + _inline(stripped) + "</p>")
            i += 1
    return "\n".join(out)


# ────────────────────────────────────────────────────────────
# 页面模板
# ────────────────────────────────────────────────────────────
_CSS = """
:root{--bg:#f7f8fa;--panel:#ffffff;--text:#1f2933;--muted:#5b6b7c;--accent:#d9480f;--border:#e4e8ee;--code-bg:#f1f3f7;}
*{box-sizing:border-box;}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Noto Sans CJK JP","Hiragino Sans",sans-serif;background:var(--bg);color:var(--text);line-height:1.7;}
a{color:var(--accent);text-decoration:none;}
a:hover{text-decoration:underline;}
.topbar{display:flex;align-items:center;justify-content:space-between;padding:12px 24px;background:var(--panel);border-bottom:1px solid var(--border);position:sticky;top:0;z-index:5;}
.brand{font-weight:700;font-size:17px;color:var(--text);}
.brand span{color:var(--accent);}
.langs a{margin-left:10px;padding:3px 9px;border-radius:6px;font-size:13px;color:var(--muted);}
.langs a.active{background:var(--accent);color:#fff;}
.layout{display:flex;max-width:1200px;margin:0 auto;gap:28px;padding:24px;}
.sidebar{width:240px;flex-shrink:0;position:sticky;top:64px;align-self:flex-start;}
.sidebar h4{margin:16px 0 6px;font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);}
.sidebar ul{list-style:none;padding:0;margin:0;}
.sidebar li{margin:4px 0;}
.sidebar li a{color:var(--text);font-size:14px;display:block;padding:4px 8px;border-radius:6px;}
.sidebar li a.active{background:#fff3e8;color:var(--accent);font-weight:600;}
.sidebar li.toc-h3{padding-left:12px;font-size:13px;}
main{flex:1;min-width:0;background:var(--panel);border:1px solid var(--border);border-radius:12px;padding:32px 40px;}
main h1{font-size:30px;margin:0 0 8px;}
main h2{font-size:21px;margin:30px 0 10px;padding-top:8px;border-top:1px solid var(--border);}
main h3{font-size:17px;margin:22px 0 8px;}
code{font-family:"SFMono-Regular",Consolas,"Liberation Mono",Menlo,monospace;font-size:.9em;background:var(--code-bg);padding:2px 5px;border-radius:4px;}
pre{background:#0f172a;color:#e2e8f0;padding:14px 16px;border-radius:10px;overflow-x:auto;font-size:13px;line-height:1.55;}
pre code{background:transparent;padding:0;color:inherit;}
blockquote{margin:14px 0;padding:8px 14px;border-left:4px solid var(--accent);background:#fff7f0;color:var(--muted);}
hr{border:none;border-top:1px solid var(--border);margin:26px 0;}
footer{max-width:1200px;margin:0 auto;padding:18px 24px 40px;color:var(--muted);font-size:12px;}
.landing{max-width:720px;margin:90px auto;background:var(--panel);border:1px solid var(--border);border-radius:14px;padding:40px;}
.landing h1{font-size:34px;margin:0 0 8px;}
.landing .langs-list{display:flex;gap:14px;margin-top:24px;flex-wrap:wrap;}
.landing .langs-list a{display:block;padding:14px 22px;border:1px solid var(--border);border-radius:10px;font-weight:600;color:var(--text);}
.landing .langs-list a:hover{border-color:var(--accent);color:var(--accent);text-decoration:none;}
@media (max-width:900px){.layout{flex-direction:column;padding:16px;}.sidebar{width:auto;position:static;}main{padding:22px;}}
"""


def _page_html(
    lang: str,
    current: str,
    pages: list[dict],
    body: str,
    headings: list[tuple[int, str, str]],
    langs: list[str],
) -> str:
    lang_links = []
    for l in langs:
        cls = ' class="active"' if l == lang else ""
        lang_links.append(f'<a{cls} href="../{l}/{current}.html">{html.escape(LANGS.get(l, l))}</a>')
    nav = []
    for p in pages:
        cls = "active" if p["slug"] == current else ""
        nav.append(f'<li><a class="{cls}" href="{p["slug"]}.html">{html.escape(p["title"])}</a></li>')
    toc = [
        f'<li class="toc-h{level}"><a href="#{hid}">{html.escape(text)}</a></li>'
        for level, text, hid in headings if level in (2, 3)
    ]
    toc_html = f'<h4>ON THIS PAGE</h4><ul>{"".join(toc)}</ul>' if toc else ""
    title = next((p["title"] for p in pages if p["slug"] == current), current)
    return f"""<!DOCTYPE html>
<html lang="{html.escape(lang)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} · Alphalith Docs</title>
<style>{_CSS}</style>
</head>
<body>
<header class="topbar">
  <a class="brand" href="index.html">🪨 Alphalith <span>Docs</span></a>
  <nav class="langs">{"".join(lang_links)}</nav>
</header>
<div class="layout">
  <aside class="sidebar">
    <h4>DOCS</h4>
    <ul>{"".join(nav)}</ul>
    {toc_html}
  </aside>
  <main>
{body}
  </main>
</div>
<footer>Alphalith · 慧投 — Apache-2.0 · 文档由 <code>alphalith docs</code> 静态生成</footer>
</body>
</html>
"""


def _landing_html(langs: list[str]) -> str:
    cards = []
    for l in langs:
        title = {
            "zh": "Alphalith 慧投 — AI 投研委员会 + 策略市场 + 模拟实盘",
            "en": "Alphalith — AI Investment Council + Strategy Marketplace + Paper Trading",
            "ja": "Alphalith — AI 投資委員会 + ストラテジーマーケット + ペーパートレード",
        }.get(l, "Alphalith Docs")
        cards.append(
            f'<a href="{l}/index.html">{html.escape(LANGS.get(l, l))}<br>'
            f'<span style="font-weight:400;font-size:13px;color:#5b6b7c">{html.escape(title)}</span></a>'
        )
    return f"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Alphalith Docs</title>
<style>{_CSS}</style>
</head>
<body>
<div class="landing">
  <h1>🪨 Alphalith <span style="color:#d9480f">Docs</span></h1>
  <p>AI 投研委员会 · 策略市场 · 模拟实盘 / AI Investment Council · Strategy Marketplace · Paper Trading</p>
  <div class="langs-list">{"".join(cards)}</div>
</div>
</body>
</html>
"""


def build_site(out_dir: str | Path, langs: Optional[list[str]] = None) -> list[str]:
    """构建多语言静态文档站点，返回生成的文件路径列表。"""
    all_langs = available_langs()
    if not all_langs:
        raise FileNotFoundError(f"未找到文档内容目录：{CONTENT_DIR}")
    chosen = list(langs) if langs else list(all_langs)
    for l in chosen:
        if l not in all_langs:
            raise ValueError(f"未知语言 {l!r}；可用：{', '.join(all_langs)}")
    out = Path(out_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for lang in chosen:
        pages: list[dict] = []
        for slug in available_pages(lang):
            md = read_page(lang, slug)
            heads = _extract_headings(md)
            title = next((t for lvl, t, _ in heads if lvl == 1), slug)
            pages.append({"slug": slug, "title": title, "md": md, "headings": heads})
        lang_dir = out / lang
        lang_dir.mkdir(parents=True, exist_ok=True)
        for page in pages:
            body = md_to_html(page["md"])
            doc = _page_html(lang, page["slug"], pages, body, page["headings"], chosen)
            fp = lang_dir / f"{page['slug']}.html"
            fp.write_text(doc, encoding="utf-8")
            written.append(str(fp))
    index = out / "index.html"
    index.write_text(_landing_html(chosen), encoding="utf-8")
    written.append(str(index))
    return written
