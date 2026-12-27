"""LLM 审读：模型只负责"提出"，代码负责"核验"。

1. 提出：模型返回的每条问题必须附论文/代码的逐字引用；
2. 引文核验：引用在原文中找不到的，直接丢弃（并计数公开）；
3. 反驳：第二轮让模型站在作者一方逐条反驳，只有反驳不成立的才保留为"需核对/需解释"。
LLM 的发现永远不会单独触发"底线"级拦截。
"""
from __future__ import annotations

import re
import tempfile
from pathlib import Path

from rapidfuzz import fuzz

from ..context import Project
from ..llm import LLM
from ..models import CheckResult, Finding, Severity
from ..registry import Skip, check
from .text_risk import RESIDUE

_S = {"type": "string"}


def _obj(**p):
    return {"type": "object", "properties": p, "required": list(p), "additionalProperties": False}


ISSUES = _obj(issues={"type": "array", "items": _obj(
    kind={"type": "string", "enum": ["number_conflict", "unit_error", "formula_error", "claim_unsupported", "setup_conflict", "stat_error", "caption_mismatch",
                                     "figure_anomaly", "code_mismatch", "stray_text", "other"]},
    severity={"type": "string", "enum": ["low", "medium", "high"]}, title=_S, quote_a=_S, quote_b=_S, explanation=_S, innocent_explanation=_S)})
VERDICTS = _obj(verdicts={"type": "array", "items": _obj(id={"type": "integer"}, verdict={"type": "string", "enum": ["stands", "refuted", "uncertain"]}, reason=_S)})
KIND = {"number_conflict": "数字前后矛盾", "unit_error": "单位错误", "formula_error": "公式错误", "claim_unsupported": "结论缺少数据支撑", "setup_conflict": "实验设置前后矛盾",
        "stat_error": "统计错误", "caption_mismatch": "图注/正文与图不符", "figure_anomaly": "图像异常", "code_mismatch": "代码与论文不一致", "stray_text": "混入了不属于论文的文字", "other": "其他"}

P_LOGIC = """下面是一篇即将投稿的论文全文（由 PDF 抽取，表格可能错位，注意区分“抽取错位”和“真实矛盾”）。
请找出**论文内部的客观矛盾和低级错误**：
- 摘要、引言、正文、表格、图注、结论之间同一数字/单位/数据集规模/模型规模/超参数不一致；
- 由表中数字可以直接算出来、但与文中声称不符的提升幅度、倍数、百分比（必须自己重算并写出算式）；
- 表格里的平均/合计列请逐行重算；留意不同实验、不同模型的行或表之间成串相同的数值（疑似照抄或误贴）；
- 公式量纲、符号、求和范围、归一化等低级错误；
- 混入正文、不属于论文的句子（AI 对话回复、写作提示、给合作者的留言、待办事项），kind 填 stray_text，severity 填 medium；
- 文字声称“所有数据集上都最优/显著优于”，但表格数字不支持；统计检验、误差棒、种子数的说法前后冲突。
不要报告：写作风格、创新性、缺少实验、格式问题、参考文献问题、四舍五入误差。
每条必须给出 quote_a（逐字摘录，一段连续原文，不少于 15 个字符，不要省略号）；矛盾类问题还要给 quote_b（与之冲突的另一处逐字摘录），否则 quote_b 填空串。
severity 严格按此定义：high = 摘要/结论/主表的核心数字或结论方向因此不成立，或不同样本/实验疑似共用同一数据、同一图像；medium = 确有矛盾但不影响主要结论；low = 笔误或表述不清。拿不准就降一级。
explanation 用中文写清矛盾和算式；innocent_explanation 写最可能的无辜解释。最多 15 条，按重要性排序。

<paper>
{text}
</paper>"""

P_CODE = """下面是论文全文与配套代码。请找出**论文描述与代码实现不一致**之处，例如：损失函数/公式不同、评测指标算法不同、数据划分不同、
论文没说明的过滤/后处理/重试、超参数不同、基线设置被削弱、测试集信息被用于训练或选模型、论文声称的模块在代码里不存在。
quote_a 必须是论文的逐字摘录，quote_b 必须是代码的逐字摘录（一行或连续几行）。只因代码未包含某模块（可能未上传）时 severity 用 low。severity 严格按此定义：high = 摘要/结论/主表的核心数字或结论方向因此不成立，或不同样本/实验疑似共用同一数据、同一图像；medium = 确有矛盾但不影响主要结论；low = 笔误或表述不清。拿不准就降一级。最多 12 条，explanation 用中文。

<paper>
{text}
</paper>

<code>
{code}
</code>"""

P_FIG = """这些图片依次是论文的以下页面：{pages}。请只检查**图**（不检查文字排版）：
- 坐标轴名称、单位、刻度、比例尺、图例与图注/正文描述是否一致；图注说的面板或曲线是否真的存在；
- 图中曲线/柱子的高低关系是否与图注、正文结论相反；柱状图数值标注与柱高是否不符；误差棒是否恒定得不自然；
- 不同子图是否出现同一张照片/显微图/条带的重复使用；
- 图中文字是否有乱码、不成词、错误拼写（AI 生成插图的特征），是否有 AI 工具水印。
quote_a 填图注或正文的逐字摘录（从下面的页面文字中复制）；quote_b 填空串；title 里写明图号；explanation 用中文说明你在图中具体看到了什么。看不清就不要报。出版方加的水印（如 RETRACTED）不要报。severity 严格按此定义：high = 摘要/结论/主表的核心数字或结论方向因此不成立，或不同样本/实验疑似共用同一数据、同一图像；medium = 确有矛盾但不影响主要结论；low = 笔误或表述不清。拿不准就降一级。最多 10 条。

<page_text>
{text}
</page_text>"""

P_REFUTE = """下面是另一位审核员对论文提出的问题。请你站在作者一方，回到原文逐条**尝试反驳**：数字是否其实指不同对象/不同设置/不同划分？算式是否算错？
是否只是 PDF 抽取错位或四舍五入？原文别处是否已有说明？
- refuted：能找到合理依据说明不成立；- stands：反驳失败，矛盾客观存在；- uncertain：无法判断。
每条给出中文 reason。

<issues>
{issues}
</issues>

<source>
{text}
</source>"""


def _norm(s: str) -> str:
    s = s.replace("ﬁ", "fi").replace("ﬂ", "fl").replace("−", "-").replace("–", "-").replace("—", "-")
    return re.sub(r"[\s\-]+", "", s).lower()


def quote_found(q: str, hay_norm: str) -> bool:
    n = _norm(q)
    if len(n) < 8:
        return False
    return n in hay_norm or (len(n) >= 25 and fuzz.partial_ratio(n, hay_norm, score_cutoff=93) >= 93)


def _client(prj: Project) -> LLM:
    return LLM(prj.llm, prj.llm_model)


def _chunks(t: str, size=900_000) -> list[str]:
    return [t] if len(t) <= size else [t[i:i + size] for i in range(0, len(t), size - 20000)]


def _process(prj, res, llm, issues, hay: dict[str, str], src: str, need_b=(), images=()):
    keep, drop = [], 0
    nh = {k: _norm(v) for k, v in hay.items()}
    for x in issues:
        x["quote_a"], x["quote_b"] = (re.sub(r"\s+", " ", x[k]).strip() for k in ("quote_a", "quote_b"))
        if x["kind"] == "stray_text" and any(re.search(p, x["quote_a"]) for p, _ in RESIDUE):
            continue                                   # “LLM 对话残留”检查已经报过
        okb = not x["quote_b"].strip() and x["kind"] not in need_b or quote_found(x["quote_b"], nh["b"])
        if quote_found(x["quote_a"], nh["a"]) and okb:
            keep.append(x)
        else:
            drop += 1
    ver = {}
    if keep:
        body = "\n".join(f"[{i}] {x['title']}\n  原文A：{x['quote_a']}\n  原文B：{x['quote_b']}\n  理由：{x['explanation']}" for i, x in enumerate(keep))
        ver = {v["id"]: v for v in llm.ask(P_REFUTE.format(issues=body, text=src), VERDICTS, images)["verdicts"]}
    ref = 0
    for i, x in enumerate(keep):
        v = ver.get(i, {"verdict": "uncertain", "reason": "未给出复核结论"})
        if v["verdict"] == "refuted":
            ref += 1
            continue
        sev = {"low": Severity.LOW, "medium": Severity.MEDIUM, "high": Severity.HIGH}[x["severity"]]
        if x["kind"] not in ("number_conflict", "stat_error", "figure_anomaly", "code_mismatch"):
            sev = min(sev, Severity.MEDIUM)            # 公式/措辞/设置类问题改正即可，不需要导师豁免
        if v["verdict"] == "uncertain":
            sev = min(sev, Severity.LOW)
        pg = next((i + 1 for i, t in enumerate(prj.paper.pages) if quote_found(x["quote_a"], _norm(t))), None)
        res.findings.append(Finding(
            res.check, sev, f"{KIND[x['kind']]}：{x['title']}",
            f"原文「{x['quote_a'].strip()}」" + (f"\n对照「{x['quote_b'].strip()}」" if x["quote_b"].strip() else "") + f"\n{x['explanation']}\n复核意见：{v['reason']}",
            location=f"p.{pg}" if pg else "", benign=x["innocent_explanation"], action="核对两处原文与原始数据，改正错误或补充说明。",
            confidence=0.75 if v["verdict"] == "stands" else 0.4, key=_norm(x["quote_a"])[:80]))      # 模型每次措辞不同，按所指原文认同一条
    res.stats.update(model=llm.label, tokens=dict(llm.usage), proposed=len(issues), quote_not_found=drop, refuted=ref, kept=len(keep) - ref)


@check("logic.consistency", "全文自洽性（数字/单位/公式/结论）", llm=True)
def consistency(prj: Project, res: CheckResult):
    llm = _client(prj)
    t = prj.paper.text
    if len(t) < 1500:
        raise Skip("PDF 几乎没有可抽取的文字（扫描件？）")
    issues = []
    for c in _chunks(t):
        issues += llm.ask(P_LOGIC.format(text=c), ISSUES)["issues"]
    _process(prj, res, llm, issues, {"a": t, "b": t}, t[:900_000], ("number_conflict", "setup_conflict"))


@check("logic.code_match", "论文描述与代码实现的一致性", llm=True)
def code_match(prj: Project, res: CheckResult):
    from .code_audit import sources
    S = [s for s in sources(prj) if s.path.suffix in {".py", ".ipynb", ".m", ".r", ".R", ".jl", ".sh", ".yaml", ".yml"} and not s.testy]
    S.sort(key=lambda s: (not re.search(r"(?i)train|eval|metric|loss|main|run|model|config|data|plot", s.rel), len(s.text)))
    parts, size, left = [], 0, []
    for s in S:
        if size + len(s.text) > 500_000:
            left.append(s.rel)
            continue
        size += len(s.text)
        parts.append(f"### {s.rel}\n{s.text}")
    code = "\n\n".join(parts)
    llm = _client(prj)
    t = prj.paper.body_text
    r = llm.ask(P_CODE.format(text=t, code=code), ISSUES)["issues"]
    _process(prj, res, llm, r, {"a": prj.paper.text, "b": code}, t + "\n\n<code>\n" + code, ("code_mismatch",))
    if left:
        res.note = f"代码过大，{len(left)} 个文件未送审：{', '.join(left[:8])}"


def figure_pages(prj: Project, cap=24) -> tuple[dict[int, bytes], int]:
    """渲染含图页面（须在主线程调用）。返回 {页码: PNG}, 含图页总数。"""
    c = prj.__dict__.get("_figpages")
    if c is None:
        pages = sorted({c["page"] for c in prj.paper.captions() if c["kind"] == "Figure"})
        c = prj.__dict__["_figpages"] = ({p: prj.paper.doc[p].get_pixmap(dpi=130).tobytes("png") for p in pages[:cap]}, len(pages))
    return c


@check("logic.figure_review", "图与图注/正文的一致性（视觉）", llm=True, required=False)
def figure_review(prj: Project, res: CheckResult):
    imgs, total = figure_pages(prj)
    if not imgs:
        raise Skip("没有识别到图注")
    if total > len(imgs):
        res.note = f"共 {total} 个含图页面，只送审前 {len(imgs)} 页。"
    pages = list(imgs)
    llm = _client(prj)
    tot = []
    with tempfile.TemporaryDirectory() as td:
        files = []
        for p in pages:
            f = Path(td) / f"p{p + 1:03d}.png"
            f.write_bytes(imgs[p])
            files.append(f)
        for i in range(0, len(pages), 8):
            pp, ff = pages[i:i + 8], files[i:i + 8]
            text = "\n\n".join(f"[第 {p + 1} 页]\n{prj.paper.pages[p]}" for p in pp)
            sub = CheckResult(res.check, res.name, "ok")
            iss = llm.ask(P_FIG.format(pages="、".join(f"第 {p + 1} 页" for p in pp), text=text), ISSUES, ff)["issues"]
            _process(prj, sub, llm, iss, {"a": prj.paper.text, "b": prj.paper.text}, text, (), ff)
            res.findings += sub.findings
            tot.append(sub.stats)
    res.stats.update(model=llm.label, tokens=dict(llm.usage), pages=len(pages), **{k: sum(s.get(k, 0) for s in tot) for k in ("proposed", "quote_not_found", "refuted", "kept")})
