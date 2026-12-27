"""报告生成：report.json（机读）、report.md（可贴进群/PR）、report.html（自包含，可离线打开）。"""
from __future__ import annotations

import base64
import json
import re
import time
from importlib.resources import files

from . import __version__
from .context import Project
from .gate import evaluate, live, load_checklist, policy, report_digest
from .models import CATEGORIES, CheckResult, Severity
from .store import ROLES, Ledger, input_digests

SEV = {s.name: s.zh for s in Severity}


def build(prj: Project, results: list[CheckResult], inputs: dict | None = None) -> dict:
    """inputs 应是检查开始前的摘要：检查过程中文件若被改动，报告才会显示为过期。"""
    d = {"version": __version__, "created": time.strftime("%Y-%m-%d %H:%M:%S %z"), "pdf": prj.paper.pdf.name, "title": title(prj), "inputs": inputs or input_digests(prj), "policy": policy(prj),
         "llm": "" if prj.llm in ("", "none") else f"{prj.llm}{':' + prj.llm_model if prj.llm_model else ''}", "offline": prj.offline,
         "checks": [r.to_dict() for r in results]}
    root = str(prj.workdir.resolve().parent) + "/"
    d = json.loads(json.dumps(d, ensure_ascii=False).replace(json.dumps(root, ensure_ascii=False)[1:-1], ""))      # 报告里只留相对路径
    d["sha"] = report_digest(d)
    return d


def register(prj: Project, rep: dict) -> dict:
    """写入报告并在台账登记（含当时的放行规则），返回最新视图。"""
    write(prj, rep)
    fs = [f["severity"] for c in rep["checks"] for f in c["findings"]]
    Ledger(prj).append("audit", {"report_sha": rep["sha"], "inputs": rep["inputs"], "policy": rep["policy"], "counts": {s: fs.count(s) for s in SEV}})
    return write(prj)


def title(prj: Project) -> str:
    """取首页最大字号的连续文本作为标题。"""
    try:
        spans = [(round(s["size"], 1), s["text"]) for b in prj.paper.doc[0].get_text("dict")["blocks"] for ln in b.get("lines", []) if abs(ln["dir"][1]) < 0.1 for s in ln["spans"] if s["text"].strip()]
        m = max(z for z, t in spans if len(t.strip()) > 3)
        t = re.sub(r"\s+", " ", " ".join(t for z, t in spans if z >= m - 0.6)).strip()
        if 8 <= len(t) <= 300:
            return t
    except Exception:
        pass
    return prj.paper.pdf.stem


def load(prj: Project) -> dict | None:
    p = prj.workdir / "report.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def page_images(prj: Project, rep: dict | None, cap=16) -> dict[str, str]:
    pages = []
    for c in (rep or {}).get("checks", []):
        for f in c["findings"]:
            if Severity[f["severity"]] >= Severity.MEDIUM:
                for m in re.findall(r"p\.(\d+)", f["location"]):
                    pages.append((-Severity[f["severity"]], int(m)))
    out = {}
    for _, p in sorted(set(pages)):
        if str(p) in out or len(out) >= cap or not 1 <= p <= len(prj.paper.doc):
            continue
        out[str(p)] = "data:image/jpeg;base64," + base64.b64encode(prj.paper.doc[p - 1].get_pixmap(dpi=100).tobytes("jpeg", jpg_quality=72)).decode()
    return out


def view(prj: Project, interactive=False, token="", pages: dict | None = None) -> dict:
    rep = load(prj)
    led = Ledger(prj)
    return {"title": (rep or {}).get("title") or title(prj), "file": str(prj.paper.pdf) if interactive else prj.paper.pdf.name, "report": rep, "state": live(led.state(), (rep or {"checks": []})["checks"]), "checklist": load_checklist(prj), "gate": evaluate(prj, rep),
            "categories": CATEGORIES, "sev": SEV, "roles": ROLES, "strict": led.strict, "interactive": interactive, "token": token,
            "pages": page_images(prj, rep) if pages is None else pages}


def html(data: dict) -> str:
    j = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return (files("preflight") / "templates" / "app.html").read_text(encoding="utf-8").replace("__DATA__", j, 1)


def markdown(v: dict) -> str:
    g, r = v["gate"], v["report"]
    L = [f"# 投稿前审核：{v['title']}", "", f"**结论：{g['verdict_zh']}（{g['verdict']}）**", ""]
    for name, k in (("底线问题", "block"), ("未完成", "incomplete"), ("待说明/待放行", "review"), ("备注", "notes")):
        if g[k]:
            L += [f"## {name}", *[f"- {x}" for x in g[k]], ""]
    if r:
        L += ["## 发现明细", ""]
        fs = sorted((f for c in r["checks"] for f in c["findings"]), key=lambda f: -Severity[f["severity"]])
        for f in fs:
            ev = f["evidence"].replace("\n", "\n  > ")
            L += [f"- **[{f['severity_zh']}] {f['title']}**（{f['location'] or '—'}，`{f['fingerprint']}`）", f"  > {ev}" if ev else "", f"  处理：{f['action']}" if f["action"] else ""]
        L += ["", "## 未执行或没有查全的检查", *[f"- {c['name']}：{c['note']}" for c in r["checks"] if c["status"] != "ok"], "", f"论文 SHA256 `{r['inputs']['pdf']}`，{r['created']}，v{r['version']}"]
    return "\n".join(x for x in L if x is not None) + "\n"


def write(prj: Project, rep: dict | None = None):
    prj.workdir.mkdir(parents=True, exist_ok=True)
    if rep is not None:
        (prj.workdir / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    v = view(prj)
    (prj.workdir / "report.html").write_text(html(v), encoding="utf-8")
    (prj.workdir / "report.md").write_text(markdown(v), encoding="utf-8")
    return v
