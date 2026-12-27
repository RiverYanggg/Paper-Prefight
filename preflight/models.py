"""核心数据结构：Finding（一条发现）、CheckResult（一个检查项的执行结果）。

原则
----
* 机器只陈述"数据与什么吻合 / 与什么矛盾"，不判定动机。
* 每条 Finding 必须带可复核的证据，以及常见的无辜解释（benign）。
* 检查项没跑、跑挂、缺材料，都必须显式记录，绝不能等同于"通过"。
"""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from enum import IntEnum
from typing import Any


def jsonable(o):
    """把 numpy 标量/数组转成可 JSON 序列化的内建类型。"""
    if isinstance(o, dict):
        return {str(k): jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [jsonable(v) for v in o]
    if isinstance(o, str):
        return o.encode("utf-8", "replace").decode()          # 非 UTF-8 文件名带来的代理字符
    if hasattr(o, "item") and getattr(o, "ndim", 0) == 0:
        return o.item()
    if hasattr(o, "tolist"):
        return o.tolist()
    return o


class Severity(IntEnum):
    INFO = 0      # 仅提示
    LOW = 1       # 建议修改
    MEDIUM = 2    # 应当核对
    HIGH = 3      # 必须书面解释，经导师/审核人确认后才能放行
    BLOCKER = 4   # 底线问题：不修复不得投稿

    @property
    def zh(self) -> str:
        return {0: "提示", 1: "轻微", 2: "需核对", 3: "需解释", 4: "底线"}[int(self)]


CATEGORIES = {
    "citation": "参考文献",
    "randomness": "随机数与曲线取证",
    "numeric": "表格与统计一致性",
    "code": "代码与数据审计",
    "trace": "结果可追溯性",
    "figure": "图像完整性",
    "text": "正文与文本风险",
    "logic": "论文逻辑（LLM 审读）",
}


@dataclass
class Finding:
    check: str                 # 检查项 id，如 "randomness.prng_curve"
    severity: Severity
    title: str                 # 一句话结论
    evidence: str              # 可复核的证据（数字、原文、匹配对象）
    location: str = ""         # "p.9 Figure 4" / "train.py:120"
    benign: str = ""           # 可能的无辜解释
    action: str = ""           # 作者需要做什么
    confidence: float = 0.8    # 0~1，检测器对"现象存在"的把握，不是对"造假"的把握
    repro: str = ""            # 可直接运行的复现代码 / 命令
    data: dict[str, Any] = field(default_factory=dict)
    key: str = ""              # 稳定标识（用于跨次运行匹配作者说明）

    @property
    def category(self) -> str:
        return self.check.split(".")[0]

    @property
    def fingerprint(self) -> str:
        raw = f"{self.check}|{self.key or self.location + '|' + self.title}"
        return hashlib.sha256(raw.encode()).hexdigest()[:12]

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["severity"] = self.severity.name
        d["severity_zh"] = self.severity.zh
        d["category"] = self.category
        d["fingerprint"] = self.fingerprint
        return jsonable(d)


@dataclass
class CheckResult:
    check: str
    name: str
    status: str                          # ok | partial（有输入没读到）| skipped | error
    findings: list[Finding] = field(default_factory=list)
    note: str = ""                       # 跳过原因 / 错误信息 / 覆盖范围
    seconds: float = 0.0
    stats: dict[str, Any] = field(default_factory=dict)
    required: bool = False               # 该项未执行时，是否阻止放行

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check, "name": self.name, "status": self.status, "note": self.note,
            "seconds": round(self.seconds, 2), "stats": jsonable(self.stats), "required": self.required,
            "findings": [f.to_dict() for f in self.findings],
        }
