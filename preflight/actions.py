"""所有会改变状态的操作（CLI 与网页共用），统一校验后写入台账。"""
from __future__ import annotations

import re

from . import report
from .context import Project
from .gate import check_sha, checklist_digest, checklist_problems, evidence_sha, load_checklist, policy, text_sha
from .match import AI, quotes
from .store import ROLES, Ledger, input_digests


def _need(v: str, what: str) -> str:
    v = (v or "").strip()
    if not v:
        raise ValueError(f"请填写{what}")
    return v


def _known(prj: Project, fp: str) -> str:
    """确认编号存在，返回当前证据摘要（说明与放行只对这份证据有效）。"""
    r = report.load(prj)
    for c in (r or {}).get("checks", []):
        if fp == "check:" + c["check"]:
            return check_sha(c)
        for f in c["findings"]:
            if f["fingerprint"] == fp:
                return evidence_sha(f)
    raise ValueError(f"当前报告中没有编号 {fp}")


def answer(prj, answers=None, tier=None, ai_stages=None, ai_note=None, actor="", ssh_key=None):
    cl = load_checklist(prj)
    ids = {i["id"] for s in cl["sections"] for i in s["items"]}
    d = {}
    if answers:
        for k, v in answers.items():
            if k not in ids or v.get("value") not in ("yes", "no", "na", None):
                raise ValueError(f"清单项无效：{k}")
        d["answers"] = {k: {"value": v.get("value"), "note": str(v.get("note", ""))[:2000]} for k, v in answers.items()}
    if tier:
        if tier not in cl["tiers"]:
            raise ValueError(f"未知清单级别：{tier}")
        d["tier"] = tier
    if ai_stages is not None:
        if set(ai_stages) - set(cl["ai_stages"]):
            raise ValueError("AI 环节选项无效")
        d["ai_stages"] = list(ai_stages)
    if ai_note is not None:
        d["ai_note"] = str(ai_note)[:5000]
    if d:
        Ledger(prj).append("answer", d, actor, "first_author")


def explain(prj, fingerprint, text, actor="", ssh_key=None):
    ev = _known(prj, fingerprint)
    f = next((f for c in report.load(prj)["checks"] for f in c["findings"] if f["fingerprint"] == fingerprint), None)
    t = _need(text, "说明")
    if len(t) < 6:
        raise ValueError("说明太短，请写清原因和核对方式")
    Ledger(prj).append("explain", {"fingerprint": fingerprint, "text": t, "evidence": ev} | ({"quotes": quotes(f)} if f and f["check"].endswith(AI) else {}), actor, "first_author", ssh_key)


def waive(prj, fingerprint, text, role="advisor", actor="", ssh_key=None):
    if role not in ("advisor", "auditor"):
        raise ValueError("只有导师或组内审核人可以放行")
    ev = _known(prj, fingerprint)
    led = Ledger(prj)
    ex = led.state()["explain"].get(fingerprint, {})
    if not fingerprint.startswith("check:") and ex.get("evidence") != ev:
        raise ValueError("作者尚未说明，不能放行")
    led.append("waive", {"fingerprint": fingerprint, "text": _need(text, "放行理由"), "evidence": ev, "explain": text_sha(ex.get("text", ""))}, _need(actor, "姓名"), role, ssh_key)


def sign(prj, role, actor="", ssh_key=None, image=""):
    if role not in ROLES or role == "system":
        raise ValueError("角色无效")
    if image and (not re.fullmatch(r"data:image/png;base64,[A-Za-z0-9+/=]+", image) or len(image) > 400_000):
        raise ValueError("签名图片格式不正确")
    led, rep = Ledger(prj), report.load(prj)
    st = led.state()
    if not rep:
        raise ValueError("尚无审核报告，不能签名")
    if rep["inputs"] != input_digests(prj) or {"scope": "full", **(rep.get("policy") or {})} != policy(prj):
        raise ValueError("论文、材料或放行规则在审核后有改动，请重新运行审核再签名")
    if (st["audit"] or {}).get("report_sha") != rep["sha"]:
        raise ValueError("报告与台账登记的不一致，请重新运行审核再签名")
    p = checklist_problems(load_checklist(prj), st)
    if p:
        raise ValueError("清单还没有填完：" + "；".join(p[:4]) + ("……" if len(p) > 4 else ""))
    led.append("sign", {"pdf_sha256": prj.paper.sha256, "checklist": checklist_digest(st), "report_sha": rep["sha"], "image": image}, _need(actor, "姓名"), role, ssh_key)
