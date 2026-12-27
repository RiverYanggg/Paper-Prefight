"""两次审核之间认出“同一个问题”。程序发现靠指纹；AI 发现每次措辞不同，靠它引用的论文原文来认。"""
from __future__ import annotations

import re

from rapidfuzz import fuzz

AI = ".agent"


def quotes(f: dict) -> list[str]:
    """AI 发现里引用的论文原文（原文「…」/ 对照「…」），去掉空格和标点差异。"""
    q = re.findall(r"^(?:原文|对照)「(.+?)」$", f.get("evidence", ""), re.M | re.S)
    return [t for t in (re.sub(r"[\W_]+", "", x).lower() for x in q) if len(t) >= 8]


def score(a: list[str], b: list[str]) -> float:
    """两边引用重合的程度，0–100；短的那句必须基本包含在长的那句里。"""
    s = sorted((fuzz.partial_ratio(x, y) if min(len(x), len(y)) >= 16 else 100.0 * (x == y) for x in a for y in b), reverse=True)
    return s[0] if s else 0.0


def find(f: dict, old: list[dict], qkey=quotes) -> dict | None:
    """在旧发现里找同一处问题；只用于 AI 发现。优先两句都对得上的。"""
    if not f["check"].endswith(AI):
        return None
    a, best = quotes(f), (0.0, None)
    for o in old:
        b = qkey(o)
        s = score(a, b)
        if s >= 88:
            both = sum(max((fuzz.partial_ratio(x, y) for y in b), default=0) >= 88 for x in a)
            best = max(best, (s + 100 * both, o), key=lambda t: t[0])
    return best[1]
