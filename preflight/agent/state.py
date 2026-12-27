"""一次 Agent 审核的共享状态：论文 + 固定检查结果 + Agent 提交的发现、复核意见和必查清单。

Agent 只能通过这里的方法写入；引文核对、严重程度上限、清单是否交代完整，都由程序把关。
"""
from __future__ import annotations

import ast
import json
import math
import operator
import os
import re
import statistics
from pathlib import Path

from rapidfuzz import fuzz

from ..checks.llm_review import KIND as _K, _norm, quote_found
from ..context import Project
from ..models import CheckResult, Finding, Severity

KIND = _K | {"calc_error": "计算错误", "total_error": "合计/平均/样本数不符", "claim_conflict": "文字结论与数据相反", "wrong_citation": "引错文献", "citation_issue": "参考文献问题", "data_anomaly": "数据异常", "design_flaw": "实验设计或评测有硬伤", "overclaim": "结论超出了证据"}
CAT = {"wrong_citation": "citation", "citation_issue": "citation", "stray_text": "text", "figure_anomaly": "figure", "data_anomaly": "numeric"}      # 其余归入 logic
SEV = {"low": Severity.LOW, "medium": Severity.MEDIUM, "high": Severity.HIGH}
CAN_HIGH = {"number_conflict", "stat_error", "figure_anomaly", "calc_error", "total_error", "claim_conflict", "data_anomaly"}      # 其余类型改正即可，最高“需核对”
HARD = {"number_conflict", "setup_conflict", "claim_conflict", "calc_error", "total_error", "unit_error", "formula_error", "caption_mismatch", "figure_anomaly", "data_anomaly", "stat_error"}      # 有对错可言的类型
NEED_B = {"number_conflict", "setup_conflict", "claim_conflict", "wrong_citation"}
FORCE = {"wrong_citation": Severity.BLOCKER}      # 级别由程序定死，Agent 不能自己选低
MISCITED = re.compile(r"误引|引错|错引|引作|引成|引到|归于|归给|归为|出处应|标注为\s*\[|\]\s*(?:其?实为|实际是|是(?!同一|重复))|应(?:为|引|改引|是)\s*(?:文献\s*)?\[")      # 标题在说“引用指向了别的文献”
WRONG_REF = {"missing", "authors", "wrong_id"}    # 程序对文献的这几种判断一旦复核成立，就是引错文献

# 必查清单：每一项都要交代查了什么；没有交代的，结果显示“没有查全”
ITEMS = {
    "numbers": "摘要、引言、结论里的每个数字，回到表格或正文逐个对上",
    "calc": "每一处提升幅度、倍数、百分比、差值，用 calc 重算",
    "tables": "每张结果表：合计/平均重算；有没有成串相同的行；文字说的“最好/第二/所有数据集”是否属实",
    "setup": "种子数、轮数、批大小、学习率、样本数、数据集与模型规模，全文各处（含附录、图表注）是否一致",
    "formulas": "公式和算法：符号、方向、求和范围、下标与维度、归一化、量纲，与文字定义、伪代码和上下文是否一致",
    "design": "评测是否站得住：训练/测试重叠或泄漏、在测试集上做选择、基线与自己的条件不同、指标用错；摘要和结论里的强断言，正文是否真的做了、结果是否支持",
    "stats": "p 值、置信区间、误差棒、显著性的说法是否自洽",
    "figures": "逐页看过所有含图页面：图注、正文与图中的高低关系、坐标、图例是否一致，有无重复或异常的图",
    "references": "正文每一处“名称或作者 + 引用”，对到文献表那一条：作者、题名是不是它说的那篇；同一方法或数据集在各处引的是不是同一条",
    "text": "混入正文的 AI 对话、写作提示、留言、待办；单位与数量级",
    "machine": "程序已发现的“需核对”及以上问题，逐条给出复核意见",
}
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos, ast.Mod: operator.mod}


def _fn():
    from scipy import stats as s
    return {"sum": lambda *a: math.fsum(a), "mean": lambda *a: statistics.fmean(a), "sd": lambda *a: statistics.stdev(a), "min": min, "max": max, "round": lambda x, n=0: round(x, int(n)), "abs": abs, "sqrt": math.sqrt, "log": math.log, "exp": math.exp,
            "pct": lambda a, b: (b - a) / a * 100, "p_t": lambda t, df: float(2 * s.t.sf(abs(t), df)), "p_z": lambda z: float(2 * s.norm.sf(abs(z))), "p_f": lambda f, a, b: float(s.f.sf(f, a, b)),
            "p_chi2": lambda x, df: float(s.chi2.sf(x, df)), "p_r": lambda r, n: float(2 * s.t.sf(abs(r) * math.sqrt((n - 2) / (1 - r * r)), n - 2))}


def calc(expr: str) -> float:
    """只接受算术和白名单函数，不执行任意代码。"""
    F = _fn()

    def ev(n):
        if isinstance(n, ast.Expression): return ev(n.body)
        if isinstance(n, ast.Constant) and type(n.value) in (int, float): return n.value
        if isinstance(n, ast.UnaryOp) and type(n.op) in OPS: return OPS[type(n.op)](ev(n.operand))
        if isinstance(n, ast.BinOp) and type(n.op) in OPS:
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Pow) and (abs(b) > 64 or abs(a) > 1e6): raise ValueError("指数过大")
            return OPS[type(n.op)](a, b)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in F and not n.keywords:
            a = [ev(x) for x in n.args]
            return F[n.func.id](*a)
        raise ValueError("只支持数字、+ - * / ** % 和函数 " + "、".join(F))
    if len(expr) > 2000: raise ValueError("算式过长")
    return ev(ast.parse(expr.strip().replace("^", "**").replace("×", "*").replace("−", "-"), mode="eval"))


def suspect(f: dict) -> bool:
    return f["check"] == "citation.verify" and (f.get("data") or {}).get("verdict") in WRONG_REF


class Audit:
    def __init__(self, prj: Project, fixed: list[dict], out: Path):
        self.prj, self.fixed, self.out = prj, fixed, Path(out)
        self.pages = prj.paper.pages
        self.npages = [_norm(t) for t in self.pages]
        self.hay = _norm(prj.paper.text)
        self.issues: list[dict] = []
        self.rejected: list[dict] = []          # 引文对不上而被退回的，留档
        self.reviews: dict[str, dict] = {}
        self.items: dict[str, dict] = {}
        self.viewed: set[int] = set()
        self.leads: list[dict] = []             # 预读疑点：Agent 逐条核实后才进报告
        self.finished = False
        self.load_fixed(fixed)
        if self.out.exists():                   # 接着上次的会话继续（对话框、断点续跑）
            s = json.loads(self.out.read_text())
            self.issues, self.rejected, self.reviews, self.items, self.viewed, self.finished = s["issues"], s["rejected"], s["reviews"], s["items"], set(s["viewed"]), s["finished"]
            self.leads = s.get("leads", [])

    def load_fixed(self, fixed: list[dict]):
        self.fixed = fixed
        self.machine = {f["fingerprint"]: f for c in fixed for f in c["findings"] if Severity[f["severity"]] >= Severity.MEDIUM or suspect(f)}      # 文献对不上的，级别再低也要复核

    def save(self):
        t = self.out.with_suffix(".tmp")
        t.write_text(json.dumps(dict(issues=self.issues, rejected=self.rejected, reviews=self.reviews, items=self.items, viewed=sorted(self.viewed), finished=self.finished, leads=self.leads), ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(t, self.out)

    def figure_pages(self) -> list[int]:
        return sorted({c["page"] + 1 for c in self.prj.paper.captions() if c["kind"] == "Figure"})

    def report(self, kind, severity, title, quote_a, quote_b, explanation, innocent, action, calculation="") -> str:
        if kind not in KIND: return f"没有提交：kind 只能是 {'、'.join(KIND)}"
        if severity not in SEV: return "没有提交：severity 只能是 low、medium、high"
        qa, qb = (re.sub(r"\s+", " ", q or "").strip() for q in (quote_a, quote_b))
        bad = [n for n, q, need in (("quote_a", qa, True), ("quote_b", qb, kind in NEED_B)) if (need or q) and not quote_found(q, self.hay)]
        if bad:
            self.rejected.append(dict(kind=kind, title=title, quote_a=qa, quote_b=qb, why=bad)); self.save()
            return f"没有提交：{'、'.join(bad)} 在论文里找不到。请用 find_text 或 read_pages 找到原文，逐字复制一段连续文字（不少于 15 个字符）再提交" + ("；这类问题必须给出互相矛盾的两处原文" if "quote_b" in bad else "") + "。"
        if kind == "citation_issue" and severity == "low" and MISCITED.search(title):
            return "没有提交：标题说的是引用指向了别的文献，这不能算轻微。看过文献表原条目、能确定引错的，改用 wrong_citation，quote_b 抄文献表里那一条；所引文献是否也算合适来源、你拿不准的，用 citation_issue 并把 severity 写成 medium。"
        note = ""
        if calculation.strip():
            try:
                note = f"{calculation.strip()} = {calc(calculation):.6g}"
            except Exception as e:
                return f"没有提交：算式无法计算（{e}）。calculation 只写算式本身，例如 pct(35.2, 41.0)。"
        sev = FORCE.get(kind) or min(SEV[severity], Severity.HIGH if kind in CAN_HIGH else Severity.MEDIUM)
        for i in self.issues:
            if i["kind"] == kind and fuzz.ratio(i["quote_a"], qa) > 92 and fuzz.ratio(i["quote_b"], qb) > 92 and fuzz.ratio(i["title"], title) > 60:
                return f"第 {i['id']} 条已经是同一个问题，没有重复提交。"
        pg = next((i + 1 for i, t in enumerate(self.npages) if quote_found(qa, t)), None)
        self.issues.append(dict(id=len(self.issues) + 1, kind=kind, severity=sev.name, title=title.strip(), quote_a=qa, quote_b=qb, page=pg, explanation=explanation.strip(), innocent=innocent.strip(), action=action.strip(), calculation=note, withdrawn=""))
        self.save()
        return f"已记录第 {len(self.issues)} 条（第 {pg or '?'} 页，{sev.zh}）。" + (f"程序算得 {note}。" if note else "")

    def withdraw(self, id: int, reason: str) -> str:
        i = next((x for x in self.issues if x["id"] == id), None)
        if not i or not reason.strip(): return "没有这一条，或没有写理由。"
        i["withdrawn"] = reason.strip(); self.save()
        return f"第 {id} 条已撤回，理由会留档。"

    def review(self, fingerprint, verdict, reason, basis="", quote="") -> str:
        if fingerprint not in self.machine: return "没有这个编号；编号见 fixed_results。"
        if verdict not in ("confirmed", "false_alarm", "unsure") or len(reason.strip()) < 6: return "verdict 只能是 confirmed、false_alarm、unsure，并且要写明理由。"
        if verdict == "false_alarm":            # 误报要有依据：要么程序读错了，要么论文自己写明了；凭推测只能算无法判断
            pg = self.machine[fingerprint]["location"]
            if basis == "misread":
                if (p := {int(x) for x in re.findall(r"p\.(\d+)", pg)}) and not p & self.viewed: return f"没有记录：说程序读错了，请先用 view_page 看过原图（{pg}）。"
            elif basis == "stated":
                if not quote_found(re.sub(r"\s+", " ", quote or "").strip(), self.hay): return "没有记录：quote 在论文里找不到。请逐字复制论文里直接说明这一点的原文（至少 15 个字符）；如果论文没有写明，只是你的推测，请改用 unsure。"
            elif basis != "database":
                return "没有记录：判为 false_alarm 时 basis 必须是 misread（程序把图表或文字读错了）、stated（论文里已直接写明，quote 给出原文）或 database（文献真实存在，只是数据库没收录或记录不全）。只是觉得有合理解释、论文没写明的，用 unsure。"
            elif not self.machine[fingerprint]["check"].startswith("citation"): return "没有记录：database 只用于参考文献类发现。"
        self.reviews[fingerprint] = dict(verdict=verdict, reason=reason.strip()) | (dict(basis=basis) if basis else {}) | (dict(quote=quote.strip()) if quote and basis == "stated" else {}); self.save()
        left = [k for k in self.machine if k not in self.reviews]
        return "已记录。" + (f"还有 {len(left)} 条待复核。" if left else "程序发现已全部复核。")

    def todo(self) -> list[int]:
        return [x["id"] for x in self.leads if not x.get("verdict")]

    def check_lead(self, id: int, verdict: str, reason: str, quote: str = "", issue: int = 0) -> str:
        x = next((x for x in self.leads if x["id"] == id), None)
        if not x: return "没有这个编号；编号见 leads。"
        if verdict not in ("reported", "dismissed", "unsure"): return "verdict 只能是 reported、dismissed、unsure。"
        if verdict == "reported" and not any(i["id"] == issue and not i["withdrawn"] for i in self.issues): return "没有记录：请先用 report_issue 提交，再在 issue 里写明是第几条。"
        if verdict != "reported" and len(reason.strip()) < 8: return "没有记录：reason 要写明看了哪里、依据是什么。"
        if verdict == "dismissed" and quote.strip() and not quote_found(re.sub(r"\s+", " ", quote).strip(), self.hay): return "没有记录：quote 在论文里找不到。请逐字复制原文；论文没有直接说明的就不填 quote，在 reason 里写清核对过程。"
        x |= dict(verdict=verdict, reason=reason.strip()) | (dict(issue=issue) if verdict == "reported" else {}) | (dict(basis=quote.strip()) if quote.strip() else {})
        i = next((i for i in self.issues if i["id"] == issue), None) if verdict == "reported" else None
        if i and i["severity"] == "LOW" and i["kind"] in HARD and x["strength"] == "strong": i["severity"] = "MEDIUM"      # 两边独立都认为能直接证明，至少“需核对”
        self.save()
        return "已记录。"

    def close(self, item, status, checked) -> str:
        if item not in ITEMS: return f"item 只能是 {'、'.join(ITEMS)}"
        if status not in ("done", "partial", "not_applicable") or len(checked.strip()) < 10: return "status 只能是 done、partial、not_applicable，并在 checked 里写清具体查了哪些地方。"
        if item == "machine" and status == "done" and (left := [k for k in self.machine if k not in self.reviews]): return f"还有 {len(left)} 条程序发现没有复核：{'、'.join(left[:12])}"
        if item == "figures" and status == "done" and (left := [p for p in self.figure_pages() if p not in self.viewed]): return f"第 {'、'.join(map(str, left))} 页有图但还没有用 view_page 看过。"
        self.items[item] = dict(status=status, checked=checked.strip()); self.save()
        return "已记录。" + (f"还剩：{'、'.join(k for k in ITEMS if k not in self.items)}" if len(self.items) < len(ITEMS) else "清单已全部交代，可以 finish。")

    def finish(self) -> str:
        if left := [k for k in ITEMS if k not in self.items]:
            return "还不能结束，以下各项没有交代：\n" + "\n".join(f"- {k}：{ITEMS[k]}" for k in left)
        if n := self.todo(): return f"还不能结束，预读疑点还有 {len(n)} 条没有核实：{'、'.join(map(str, n[:40]))}。用 leads 查看，核实后用 check_leads 交代。"
        self.finished = True; self.save()
        return "审核已结束。"


def issue_finding(i: dict) -> Finding:
    return Finding(f"{CAT.get(i['kind'], 'logic')}.agent", Severity[i["severity"]], f"{KIND[i['kind']]}：{i['title']}",
                   f"原文「{i['quote_a']}」" + (f"\n对照「{i['quote_b']}」" if i["quote_b"] else "") + (f"\n重算：{i['calculation']}" if i["calculation"] else "") + f"\n{i['explanation']}",
                   location=f"p.{i['page']}" if i["page"] else "", benign=i["innocent"], action=i["action"] or "核对两处原文与原始数据，改正错误或补充说明。", confidence=0.75, key=_norm(i["quote_a"] + "|" + i["quote_b"])[:160])


def to_results(a: Audit, stats: dict, note="") -> list[CheckResult]:
    """合并成和固定工作流一样的报告结构，网页、清单、签名流程可以照旧使用。"""
    out = []
    for c in a.fixed:
        r = CheckResult(c["check"], c["name"], c["status"], note=c["note"], seconds=c["seconds"], stats=c["stats"], required=c["required"])
        for f in c["findings"]:
            g = Finding(**{k: f[k] for k in ("check", "title", "evidence", "location", "benign", "action", "confidence", "repro", "data", "key")}, severity=Severity[f["severity"]])
            if v := a.reviews.get(g.fingerprint):
                zh = {"confirmed": "成立", "false_alarm": "可能是误报", "unsure": "无法判断"}[v["verdict"]]
                g.evidence += f"\nAI 复核：{zh}。{v['reason']}"
                g.data = g.data | {"review": v, "original_severity": g.severity.name}
                if v["verdict"] == "false_alarm":      # 只降级、不删除；底线与“需解释”仍须人来确认，论文里的隐藏指令也骗不走
                    g.severity = Severity.MEDIUM if g.severity >= Severity.HIGH else Severity.LOW
                elif suspect(f):                       # 查无此文、作者对不上、编号指向别的论文：成立就是底线，拿不准至少要作者核对
                    g.severity = Severity.BLOCKER if v["verdict"] == "confirmed" else max(g.severity, Severity.MEDIUM)
            r.findings.append(g)
        out.append(r)
    left = [ITEMS[k] for k in ITEMS if k not in a.items]
    part = [f"{ITEMS[k]}（{v['checked']}）" for k, v in a.items.items() if v["status"] == "partial"]
    ok = a.finished and not left and not part
    r = CheckResult("logic.agent", "AI 通读复核", "ok" if ok else "partial", required=True, stats=stats | dict(checklist=a.items, submitted=len(a.issues), quote_rejected=len(a.rejected), withdrawn=[i for i in a.issues if i["withdrawn"]], leads=a.leads),
                    note="；".join(x for x in (note, "没有查全：" + "；".join(left) if left else "", "只查了一部分：" + "；".join(part) if part else "") if x))
    for i in a.issues:
        if i["withdrawn"]: continue
        r.findings.append(issue_finding(i))
    return out + [r]
