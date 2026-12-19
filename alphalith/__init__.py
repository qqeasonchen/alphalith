"""
Alphalith · 慧投
AI 投研委员会 — 多智能体 LLM 投资决策框架
The Bedrock of AI-Driven Alpha
"""

__version__ = "0.5.0"
__author__ = "Alphalith Project"

from .core import analyze
from .market import Market, detect_market
from .schema import Decision
from .comparison import CompareResult, compare

__all__ = [
    "analyze", "compare", "CompareResult", "Decision",
    "Market", "detect_market", "__version__",
]
