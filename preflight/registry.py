"""检查项注册表。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .context import Project
from .models import CheckResult


class Skip(Exception):
    """检查项缺少输入时抛出；理由会原样写进报告。"""


@dataclass
class Check:
    id: str
    name: str
    func: Callable[[Project, CheckResult], None]
    required: bool        # 未能执行时阻止放行
    network: bool = False
    llm: bool = False
    offline_ok: bool = False   # 联网更全，但离线也能跑


REGISTRY: dict[str, Check] = {}
# 只审 PDF 时做不了的检查：需要代码、源数据、日志或 LaTeX 源码
NEEDS_MATERIAL = ("code.", "trace.", "logic.code_match", "randomness.prng_data", "numeric.data_sanity")


def in_scope(id: str, scope: str) -> bool:
    return scope != "pdf" or not id.startswith(NEEDS_MATERIAL)


def check(id: str, name: str, *, required: bool = True, network: bool = False, llm: bool = False, offline_ok: bool = False):
    def deco(fn):
        REGISTRY[id] = Check(id, name, fn, required, network, llm, offline_ok)
        return fn
    return deco


def load_all() -> dict[str, Check]:
    from .checks import (citations, code_audit, curves, data_forensics, figures, llm_review,  # noqa: F401
                         numerics, text_risk, trace)
    return REGISTRY
