from alphalith.market import Market, detect_market


def test_a_stock():
    m, s = detect_market("600519")
    assert m == Market.A_STOCK and s == "600519.SS"


def test_chinese_name():
    m, s = detect_market("茅台")
    assert m == Market.A_STOCK and s == "600519.SS"


def test_hk():
    m, s = detect_market("00700")
    assert m == Market.HK_STOCK and s == "0700.HK"


def test_us():
    m, s = detect_market("NVDA")
    assert m == Market.US_STOCK and s == "NASDAQ:NVDA"


def test_pipeline_runs(offline):
    from alphalith import analyze
    d = analyze("茅台", depth="quick", persist=False)
    assert d.adp_version == "1.0"
    assert d.action in ("buy", "sell", "hold")
    assert 0.0 <= d.confidence <= 1.0
    assert len(d.agent_reports) == 4


def test_compare_smoke(offline):
    from alphalith import compare
    r = compare(["600519", "0700.HK", "NVDA"], depth="quick")
    assert len(r.rows) == 3
    assert r.errors == []
    assert r.winner
