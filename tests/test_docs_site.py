"""多语言文档站点（v1.0）离线测试：Markdown 渲染 / 三语内容 / 站点生成 / CLI。"""
from __future__ import annotations

import json

import pytest

from alphalith import cli
from alphalith import docs_site as ds


def test_md_to_html_headings_paragraphs_inline_code_links():
    md = (
        "# 标题 Title\n\n"
        "第一段有 **加粗**、`code` 和 [链接](https://example.com/a?b=1)。\n"
        "第二行继续。\n\n"
        "## 小节 A\n\n"
        "### 子节 <tag>\n\n"
        "## 小节 A\n"
    )
    html = ds.md_to_html(md)
    assert '<h1 id="标题-title">标题 Title</h1>' in html
    assert "<strong>加粗</strong>" in html
    assert "<code>code</code>" in html
    assert '<a href="https://example.com/a?b=1">链接</a>' in html
    assert "第一段有" in html and "第二行继续。" in html
    assert 'id="小节-a"' in html and 'id="小节-a-2"' in html
    assert "&lt;tag&gt;" in html  # HTML 转义
    # 行内代码里的 ** 不被当成加粗
    html2 = ds.md_to_html("`**not bold**` 与 `a<b`")
    assert "<code>**not bold**</code>" in html2 and "<code>a&lt;b</code>" in html2
    assert "<strong>" not in html2


def test_md_to_html_lists_quote_hr_and_code_blocks():
    md = (
        "```python\n"
        "print('hi')\n"
        "x = a < b\n"
        "```\n\n"
        "- 项目一\n"
        "- 项目二 `code`\n\n"
        "1. 第一\n"
        "2. 第二\n\n"
        "> 引用 **重点**\n"
        "> 续行\n\n"
        "---\n\n"
        "结束。\n"
    )
    html = ds.md_to_html(md)
    assert '<pre><code class="language-python">' in html
    assert "print(&#x27;hi&#x27;)" in html and "x = a &lt; b" in html
    assert "<ul><li>项目一</li><li>项目二 <code>code</code></li></ul>" in html
    assert "<ol><li>第一</li><li>第二</li></ol>" in html
    assert "<blockquote><p>引用 <strong>重点</strong> 续行</p></blockquote>" in html
    assert "<hr>" in html
    assert "<p>结束。</p>" in html
    # 无语言代码块
    assert ds.md_to_html("```\nplain\n```").strip().startswith("<pre><code>")
    # 空文档
    assert ds.md_to_html("") == ""


def test_extract_headings_matches_rendered_ids():
    md = "# 标题\n\n## A B\n\n### A B\n\ntext\n\n## 中文 标题\n"
    heads = ds._extract_headings(md)
    assert [h[0] for h in heads] == [1, 2, 3, 2]
    assert heads[0] == (1, "标题", "标题")
    assert heads[1][2] == "a-b"
    assert heads[2][2] == "a-b-2"
    html = ds.md_to_html(md)
    for _, _, hid in heads:
        assert f'id="{hid}"' in html
    # 代码块中的 # 不算标题
    assert ds._extract_headings("```\n# not heading\n```\n# real") == [(1, "real", "real")]


def test_content_languages_pages_and_key_sections():
    assert ds.available_langs() == ["zh", "en", "ja"]
    assert set(ds.LANGS) == {"zh", "en", "ja"}
    for lang in ds.available_langs():
        pages = ds.available_pages(lang)
        assert pages == ["index", "marketplace", "trading"]
        for slug in pages:
            text = ds.read_page(lang, slug)
            assert len(text) > 200
            assert text.lstrip().startswith("# ")
        index_md = ds.read_page(lang, "index")
        market_md = ds.read_page(lang, "marketplace")
        trading_md = ds.read_page(lang, "trading")
        for needle in ("alphalith analyze", "alphalith strategy", "alphalith trade", "alphalith docs"):
            assert needle in index_md
        assert "golden_cross_volume" in market_md and "checksum" in market_md
        assert "WebhookBroker" in trading_md and "kill_switch" in trading_md
    # 未知页面/语言返回空
    assert ds.read_page("zh", "nope") == ""
    assert ds.available_pages("xx") == []


def test_build_site_all_languages(tmp_path):
    out = tmp_path / "site" / "nested"
    files = ds.build_site(out)
    assert len(files) == 10  # 3 语言 × 3 页 + 根 index
    for lang in ("zh", "en", "ja"):
        for page in ("index", "marketplace", "trading"):
            fp = out / lang / f"{page}.html"
            assert fp.exists()
            html = fp.read_text(encoding="utf-8")
            assert f'<html lang="{lang}">' in html
            assert "Alphalith Docs" in html
            # 语言切换链接
            assert f'href="../zh/{page}.html"' in html
            assert f'href="../en/{page}.html"' in html
            assert f'href="../ja/{page}.html"' in html
            # 站内导航
            assert f'href="index.html"' in html
            assert 'class="active" href="../' in html  # 当前语言高亮
    zh_index = (out / "zh" / "index.html").read_text(encoding="utf-8")
    assert '<h1 id="alphalith-慧投-总览与快速开始">' in zh_index
    assert "ON THIS PAGE" in zh_index  # 目录
    assert 'href="#策略市场"' in zh_index or 'href="#' in zh_index
    assert "<pre><code" in zh_index
    en_trading = (out / "en" / "trading.html").read_text(encoding="utf-8")
    assert "WebhookBroker" in en_trading and "trade run" in en_trading
    root = (out / "index.html").read_text(encoding="utf-8")
    assert 'href="zh/index.html"' in root and 'href="en/index.html"' in root and 'href="ja/index.html"' in root
    assert "简体中文" in root and "English" in root and "日本語" in root


def test_build_site_single_language_and_errors(tmp_path):
    out = tmp_path / "only_en"
    files = ds.build_site(out, langs=["en"])
    assert len(files) == 4
    assert (out / "en" / "index.html").exists()
    assert not (out / "zh").exists() and not (out / "ja").exists()
    root = (out / "index.html").read_text(encoding="utf-8")
    assert 'href="en/index.html"' in root and 'href="zh/index.html"' not in root
    page = (out / "en" / "index.html").read_text(encoding="utf-8")
    assert 'href="../zh/index.html"' not in page  # 只生成选中语言时切换器只含 en

    with pytest.raises(ValueError) as ei:
        ds.build_site(out, langs=["xx"])
    assert "未知语言" in str(ei.value)


def test_cli_docs_command(tmp_path, capsys):
    out = tmp_path / "docs_out"
    rc = cli.main(["docs", "--output", str(out)])
    text = capsys.readouterr().out
    assert rc == 0 and "文档站点已生成：10 个文件" in text
    assert str(out / "zh" / "index.html") in text
    assert (out / "ja" / "trading.html").exists()

    rc = cli.main(["docs", "--lang", "en", "--output", str(out / "en_only")])
    text = capsys.readouterr().out
    assert rc == 0 and "4 个文件" in text and "en/index.html" in text
    assert not (out / "en_only" / "zh").exists()

    rc = cli.main(["docs", "--lang", "zh,ja", "--output", str(out / "two")])
    text = capsys.readouterr().out
    assert rc == 0 and "7 个文件" in text
    assert (out / "two" / "zh" / "index.html").exists() and (out / "two" / "ja" / "index.html").exists()

    rc = cli.main(["docs", "--lang", "xx", "--output", str(out / "bad")])
    text = capsys.readouterr().out
    assert rc == 1 and "未知语言" in text
