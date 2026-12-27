"""放行闸门。四种结论：BLOCK 不得投稿 / INCOMPLETE 材料或流程不全 / REVIEW 待解释与放行 / PASS 可以投稿。

核心规则：没检查 ≠ 通过。必需检查未执行、报告过期、台账断链，都不会得到 PASS。
"""
from __future__ import annotations

import hashlib
import json
from importlib.resources import files
from pathlib import Path

import yaml

from .context import Project
from .models import Severity
from .store import Ledger, input_digests

ST = {"error": "出错", "skipped": "未执行", "partial": "没有查全"}
EXIT = {"PASS": 0, "BLOCK": 1, "REVIEW": 2, "INCOMPLETE": 3}
ZH = {"PASS": "可以投稿", "BLOCK": "不得投稿", "REVIEW": "待解释 / 待放行", "INCOMPLETE": "流程未完成"}


def _builtin(scope: str = "full") -> dict:
    return yaml.safe_load((files("preflight") / "data" / ("checklist_pdf.yaml" if scope == "pdf" else "checklist.yaml")).read_text(encoding="utf-8"))


def load_checklist(prj: Project) -> dict:
    p = prj.config.get("checklist")
    if not p:
        return _builtin(prj.scope)
    q = Path(str(p)).expanduser()
    return yaml.safe_load((q if q.is_absolute() else prj.workdir.parent / q).read_text(encoding="utf-8"))


def policy(prj: Project) -> dict:
    """放行规则本身。写进报告，签名绑定报告，所以规则一变，报告过期、签名失效。"""
    sha = lambda o: hashlib.sha256(json.dumps(o, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]  # noqa: E731
    led = Ledger(prj)
    return {"scope": prj.scope, "signers": signers(prj), "checklist": sha(load_checklist(prj)), "custom_checklist": str(prj.config.get("checklist") or ""),
            "roster": sha(led.roster) if led.strict else "", "mirror": bool(led.mirror)}


def signers(prj: Project) -> list[str]:
    """第一作者与导师两个签名是下限，配置里只能加、不能减。"""
    return list(dict.fromkeys(["first_author", "advisor", *(prj.config.get("signers") or [])]))


def check_sha(c: dict) -> str:
    """对“未执行/未完整执行”的放行只适用于当时那个原因。"""
    return hashlib.sha256(f"{c['status']}|{c['note']}".encode()).hexdigest()[:16]


def text_sha(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()[:16]


def checklist_floor(cl: dict, scope: str = "full") -> list[str]:
    """自定义清单可以加条目，但不能删掉或改写内置的红线项。"""
    have = {i["id"]: i for s in cl.get("sections", []) for i in s.get("items", [])}
    red = [i for s in _builtin(scope)["sections"] for i in s["items"] if i["level"] == "L0"]
    bad = [i["id"] for i in red if have.get(i["id"], {}).get("text") != i["text"] or have[i["id"]].get("level") != "L0"]
    lv = [t for t in ("standard", "full") if "L0" not in cl.get("tiers", {}).get(t, {}).get("levels", [])]
    return ([f"自定义清单缺少或改写了红线项：{'、'.join(bad)}"] if bad else []) + ([f"自定义清单的 {'、'.join(lv)} 级别没有包含红线项"] if lv else [])


def items_for(cl: dict, tier: str) -> list[dict]:
    lv = set(cl["tiers"][tier]["levels"])
    return [{**i, "section": s["name"]} for s in cl["sections"] for i in s["items"] if i["level"] in lv]


def report_digest(rep: dict) -> str:
    return hashlib.sha256(json.dumps({k: v for k, v in rep.items() if k != "sha"}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def checklist_digest(st: dict) -> str:
    return hashlib.sha256(json.dumps([st["tier"], st["answers"], st["ai_stages"], st["ai_note"]], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def evidence_sha(f: dict) -> str:
    """证据变了（例如命中了更多曲线），旧的说明与放行就不再适用。"""
    sev = (f.get("data") or {}).get("original_severity") or f["severity"]          # AI 复核的措辞每次不同，不算证据变化
    return hashlib.sha256(f"{sev}|{f['title']}|{f['evidence'].split(chr(10) + 'AI 复核：')[0]}".encode()).hexdigest()[:16]


def live(st: dict, checks: list[dict]) -> dict:
    """剔除针对旧证据的说明/放行；作者改写说明后，导师须重新放行。"""
    ev = {f["fingerprint"]: evidence_sha(f) for c in checks for f in c["findings"]} | {"check:" + c["check"]: check_sha(c) for c in checks}
    ex = {k: v for k, v in st["explain"].items() if v.get("evidence") == ev.get(k)}
    wv = {k: v for k, v in st["waive"].items() if v.get("evidence") == ev.get(k) and (k.startswith("check:") or k in ex and v.get("explain") == text_sha(ex[k]["text"]))}
    return {**st, "explain": ex, "waive": wv}


def related(item: dict, findings: list[dict]) -> list[dict]:
    return [f for f in findings if any(f["check"].startswith(a) for a in item.get("auto", []))]


def checklist_problems(cl, st) -> list[str]:
    out, blank = [], []
    for i in items_for(cl, st["tier"]):
        a = st["answers"].get(i["id"], {})
        v = a.get("value")
        if v is None:
            blank.append(i["id"])
        elif v == "no":
            out.append(f"{i['id']} 勾选为“否”：{i['text'][:40]}")
        elif v == "na" and i["level"] == "L0" and i["id"] not in ("E2", "C2") and not a.get("note", "").strip():
            out.append(f"{i['id']} 为红线项，选“不适用”必须写明理由")
        elif v == "na" and not a.get("note", "").strip():
            out.append(f"{i['id']} 选“不适用”但没有写理由")
        elif v == "yes" and i.get("evidence") and not a.get("note", "").strip():
            out.append(f"{i['id']} 缺少凭证：{i['evidence']}")
    if blank:
        out.insert(0, f"{len(blank)} 项未填写：{'、'.join(blank)}")
    if not st["ai_stages"]:
        out.append("未填写 AI 参与环节")
    elif "未使用 AI" in st["ai_stages"] and len(st["ai_stages"]) > 1:
        out.append("AI 参与环节自相矛盾：同时勾选了“未使用 AI”和具体环节")
    return out


def evaluate(prj: Project, report: dict | None) -> dict:
    led = Ledger(prj)
    st = led.state()
    cl = load_checklist(prj)
    block, inc, rev, notes = [], [], [], []
    inc += led.verify()
    findings = []
    inc += checklist_floor(cl, prj.scope)
    if prj.scope == "pdf":
        notes.append("本次只审了论文 PDF；代码、源数据和原始日志没有经过系统审核，由一作在自查清单中确认")
    if st["tier"] == "quick":
        inc.append("当前是“快速”清单，只用于内部草稿；正式投稿请改用标准或完整级别")
    if st["had_roster"] and not led.strict:
        inc.append("本项目曾启用成员名册（roster），现在的配置里没有了，不能改用无校验的签名")
    pol = policy(prj)
    if pol["custom_checklist"]:
        notes.append(f"使用自定义清单 {pol['custom_checklist']}（{pol['checklist']}）")
    if not report:
        inc.append("尚未运行自动审核（preflight audit）")
    else:
        now = input_digests(prj)
        names = {"pdf": "论文 PDF", "tex": "LaTeX 源码", "code": "代码", "data": "数据", "logs": "日志", "manifest": "归档清单"}
        ch = [names[k] for k in names if now.get(k) != report["inputs"].get(k)]
        if ch:
            inc.append(f"审核之后 {'、'.join(ch)} 又有改动，报告已过期，请重新运行 preflight audit（若审核时用了 --code 等参数，请改写进 preflight.yaml）")
        if {"scope": "full", **(report.get("policy") or {})} != pol:
            k = {"scope": "审核范围", "signers": "签名角色", "checklist": "清单内容", "custom_checklist": "清单文件", "roster": "成员名册", "mirror": "台账镜像"}
            inc.append(f"审核之后放行规则有改动（{'、'.join(k[x] for x in k if (report.get('policy') or {}).get(x, 'full' if x == 'scope' else None) != pol[x])}），请重新运行 preflight audit 并签名")
        if report_digest(report) != report.get("sha") or (st["audit"] or {}).get("report_sha") != report.get("sha"):
            inc.append("报告文件与台账登记的不一致（可能被改动），请重新运行 preflight audit")
        findings = [f for c in report["checks"] for f in c["findings"]]
        st = live(st, report["checks"])
        for c in report["checks"]:
            if c["status"] != "ok" and c["required"]:
                w = st["waive"].get("check:" + c["check"])
                if w:
                    notes.append(f"{c['name']} {ST[c['status']]}，{w['actor']} 已放行：{w['text']}")
                else:
                    inc.append(f"必需检查“{c['name']}”{ST[c['status']]}：{c['note']}")
        for f in findings:
            fp, s = f["fingerprint"], Severity[f["severity"]]
            ex, wv = st["explain"].get(fp), st["waive"].get(fp)
            lab = f"[{fp}] {f['title']}"
            if s >= Severity.HIGH:
                if not (ex and wv):
                    miss = "缺作者说明" if not ex else "待导师/审核人放行"
                    (block if s == Severity.BLOCKER else rev).append(f"{lab}（{miss}）")
                else:
                    notes.append(f"{lab}：{wv['actor']} 已放行")
            elif s == Severity.MEDIUM and not (ex or wv):
                rev.append(f"{lab}（缺作者说明）")
    cp = checklist_problems(cl, st)
    inc += [f"自查清单：{x}" for x in cp]
    # 勾选“是”但机器仍有未处理的底线/需解释项
    for i in items_for(cl, st["tier"]):
        if st["answers"].get(i["id"], {}).get("value") == "yes":
            bad = [f for f in related(i, findings) if Severity[f["severity"]] >= Severity.HIGH and not (f["fingerprint"] in st["explain"] and f["fingerprint"] in st["waive"])]
            if bad:
                rev.append(f"{i['id']} 勾选为“是”，但自动检查有 {len(bad)} 条相反证据（如 [{bad[0]['fingerprint']}]）")
    dig, pdf = checklist_digest(st), prj.paper.sha256
    need = pol["signers"]
    from .store import ROLES
    for r in need:
        s = [x for x in st["signs"] if x["role"] == r]
        ok = [x for x in s if x["pdf_sha256"] == pdf and x["checklist"] == dig and x.get("report_sha") == (report or {}).get("sha")]
        if not s:
            inc.append(f"缺少{ROLES[r]}签名")
        elif not ok:
            inc.append(f"{ROLES[r]}的签名已失效（签名后论文、清单或审核报告有改动），需要重新签名")
    names_ = {r: {x["actor"] for x in st["signs"] if x["role"] == r} for r in need}
    if len(need) > 1 and set.intersection(*names_.values()):
        inc.append("同一人不能同时以多个角色签名")
    self_w = [w for w in st["waive"].values() if any(x["actor"] == w["actor"] and x["role"] == "first_author" for x in st["signs"]) or w["role"] not in ("advisor", "auditor")]
    if self_w:
        inc.append("存在由第一作者本人放行的条目，须由导师或审核人放行")
    if not led.strict and prj.config.get("web"):
        notes.append("签名以网页登录账号为准")
    elif not led.strict:
        notes.append("未配置成员名册：签名仅凭姓名，无法防冒签（配置 roster 后启用 SSH 签名）")
    v = "BLOCK" if block else "INCOMPLETE" if inc else "REVIEW" if rev else "PASS"
    return {"verdict": v, "verdict_zh": ZH[v], "block": block, "incomplete": inc, "review": rev, "notes": notes, "pdf_sha256": pdf, "checklist": dig,
            "tier": st["tier"], "signers": [ROLES[r] for r in need], "roster": bool(pol["roster"]), "mirror": pol["mirror"]}
