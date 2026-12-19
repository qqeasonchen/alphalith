"""入口测试：`python -m alphalith` 通过 __main__.py 正确转发到 cli.main。"""
from __future__ import annotations

import runpy
import sys

import pytest


def test_python_m_alphalith_help(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["alphalith", "--help"])
    with pytest.raises(SystemExit) as ei:
        runpy.run_module("alphalith", run_name="__main__")
    assert ei.value.code == 0
    out = capsys.readouterr().out
    assert "usage" in out.lower() or "alphalith" in out.lower()


def test_python_m_alphalith_unknown_command(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["alphalith", "definitely-not-a-command"])
    with pytest.raises(SystemExit) as ei:
        runpy.run_module("alphalith", run_name="__main__")
    assert ei.value.code != 0


def test_main_module_forwards_return_code(monkeypatch):
    """__main__ 模块里 sys.exit(main()) 使用 cli.main 的返回值。"""
    import alphalith.cli as cli

    monkeypatch.setattr(cli, "main", lambda: 7)
    monkeypatch.setattr(sys, "argv", ["alphalith"])
    with pytest.raises(SystemExit) as ei:
        runpy.run_module("alphalith", run_name="__main__")
    assert ei.value.code == 7
