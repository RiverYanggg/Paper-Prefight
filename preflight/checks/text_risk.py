"""正文风险：LLM 对话残留、隐藏指令、占位文字、扭曲短语、交叉引用、与历史论文的文字重叠。"""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pymupdf

from ..context import Paper, Project, walk_files
from ..models import CheckResult, Finding, Severity
from ..registry import Skip, check

RESIDUE = [
    (r"(?i)\bas an? (?:AI|artificial intelligence)(?: language)? (?:model|assistant)\b", 1), (r"(?i)\bregenerate response\b", 2),
    (r"(?i)\b(?:certainly|sure|of course)[!,] here(?:'s| is| are)\b", 2), (r"(?i)\bI hope this (?:helps|email finds)\b", 2),
    (r"(?i)\bas of my (?:last|latest) (?:knowledge )?(?:update|training)\b", 2), (r"(?i)\bmy knowledge cut-?off\b", 2),
    (r"(?i)oaicite|contentReference\[|turn\d+(?:search|view|news)\d+|\bfilecite\b|grok_card|citeturn", 3), (r"(?i)utm_source=(?:chatgpt\.com|openai|copilot)", 3),
    (r"(?i)\bhere(?:'s| is) (?:a|the|your) (?:revised|rewritten|polished|improved|refined) (?:version|paragraph|abstract|text|section)\b", 2),
    (r"(?i)\b(?:would you like me to|let me know if you(?:'d| would) like|feel free to ask)\b", 2),
    (r"(?i)\bI (?:cannot|can't|am unable to) (?:access|browse|provide real-time)\b", 1),
    (r"作为一个?(?:人工智能|AI)(?:语言)?(?:模型|助手)|以下是(?:修改|润色)后的", 3)]
INJECT = re.compile(r"(?i)ignore (?:all |any )?(?:the )?(?:previous|prior|above) (?:instructions|prompts?)|(?:give|provide|write|output|recommend)[^.\n]{0,40}(?:a )?(?:positive|favou?rable) (?:review|recommendation|rating)s?(?: only)?|"
                    r"do not (?:highlight|mention|report) any (?:negatives?|weakness(?:es)?)|(?:LLM|AI|language model) reviewers?\s*[:,]|recommend (?:strong )?accept(?:ance|ing) (?:this|the) paper|忽略(?:以上|之前|前面)(?:所有)?(?:的)?指令")
PLACE = [(r"(?<!\w)\?\?(?!\?)(?=[\s).,;\]])", "未解析的交叉引用 “??”"), (r"\b(?:TODO|TBD|FIXME)\b", "TODO/TBD"), (r"(?i)lorem ipsum", "Lorem ipsum"),
         (r"\bXX+(?:\.X+)?\s?%|\bX\.XX?\b|\bXX\.X+\b", "数字占位 XX"), (r"(?i)\[(?:insert|citation needed|cite\b|ref\b|add (?:citation|reference)|your [^\]]{2,30})[^\]]{0,40}\]", "方括号占位"),
         (r"(?i)\bplaceholder (?:figure|image|text|value|result|number)s?\b", "placeholder")]

# 论文工厂常见"扭曲短语"：真实术语 ← 同义词替换产物（整理自公开的 Problematic Paper Screener 研究）
TORTURED = {
    "artificial intelligence": ["counterfeit consciousness", "man-made brainpower", "computerized reasoning", "fake intelligence", "simulated intelligence", "manufactured intelligence", "man-made consciousness", "counterfeit insights"],
    "neural network": ["neural organization", "fake neural", "counterfeit neural", "neuronal organization", "brain organization", "simulated neural organization", "nerve network"],
    "deep learning": ["profound learning", "profound getting to know", "deep getting to know", "profound studying"],
    "machine learning": ["machine getting to know", "gadget learning", "gadget studying", "device learning", "device getting to know", "system getting to know", "contraption learning"],
    "deep neural network": ["profound neural", "profound neural organization"],
    "random forest": ["arbitrary woods", "irregular woodland", "irregular backwoods", "arbitrary timberland", "random woodland", "irregular timberland", "arbitrary backwoods"],
    "support vector machine": ["bolster vector machine", "help vector machine", "support vector gadget", "assist vector machine", "backing vector machine"],
    "big data": ["huge information", "enormous information", "colossal information", "gigantic information", "large information"],
    "cloud computing": ["haze figuring", "distributed computing cloud", "cloud figuring", "mist computing"],
    "mean square error": ["mean square blunder", "mean square mistake", "mean squared blunder", "root mean square blunder"],
    "signal to noise": ["flag to commotion", "sign to clamor", "signal to clamor", "sign to commotion", "motion to clamor", "flag to noise"],
    "facial recognition": ["facial acknowledgment", "face acknowledgment", "facial acknowledgement"], "speech recognition": ["discourse acknowledgment", "speech acknowledgment", "discourse recognition"],
    "image processing": ["picture preparing", "picture handling", "image handling"], "pattern recognition": ["design acknowledgment", "example acknowledgment", "pattern acknowledgment"],
    "feature extraction": ["highlight extraction", "include extraction", "element extraction"], "naive bayes": ["gullible bayes", "innocent bayes", "credulous bayes"],
    "decision tree": ["choice tree", "choice bush"], "breast cancer": ["bosom peril", "bosom malignancy", "bosom disease", "bosom malignant growth"],
    "blood pressure": ["circulatory strain"], "data mining": ["information digging", "information mining"], "false positive": ["bogus positive", "untrue positive"],
    "remaining energy": ["leftover vitality", "remaining vitality", "lingering vitality"], "energy consumption": ["vitality utilization", "vitality consumption"],
    "genetic algorithm": ["hereditary calculation", "hereditary algorithm", "genetic calculation"], "ant colony": ["subterranean insect", "underground creepy crawly", "bug colony"],
    "particle swarm": ["molecule swarm"], "convolutional neural": ["convolutional brain", "convolutional nerve"], "reinforcement learning": ["fortification learning", "support learning calculation"],
    "gradient descent": ["slope plunge", "inclination plunge", "angle plummet", "slope drop", "gradient drop"], "cross validation": ["cross approval", "move validation"],
    "internet of things": ["web of things", "net of factors", "web of factors"], "logistic regression": ["strategic relapse", "calculated relapse", "logistic relapse"],
    "linear regression": ["straight relapse", "direct relapse", "linear relapse"], "time series": ["time arrangement information"], "ground truth": ["ground reality"],
    "white noise": ["repetitive sound"], "sensor network": ["sensor organization"], "wireless": ["remote sensor organization", "remote sensor network"],
    "computer vision": ["pc vision"], "natural language processing": ["regular language handling", "characteristic language preparing", "normal language preparing"],
    "attention mechanism": ["consideration mechanism", "consideration component"], "long short-term memory": ["long momentary memory", "long haul short term memory"],
    "k-nearest neighbor": ["k-closest neighbor", "k closest neighbour", "closest neighbor calculation"], "heart disease": ["coronary illness"], "kidney failure": ["kidney disappointment"],
    "square root": ["square base"], "gaussian noise": ["gaussian commotion", "gaussian clamor"], "data warehouse": ["information stockroom"], "smart city": ["shrewd city", "savvy city"],
    "smart grid": ["savvy matrix", "shrewd framework"], "power consumption": ["control utilization"], "receiver operating": ["beneficiary working"], "lung cancer": ["lung peril"]}
_TP = {t: k for k, v in TORTURED.items() for t in v}


def _ctx(t: str, a: int, b: int, k=90) -> str:
    return "…" + t[max(0, a - k):b + k].strip() + "…"


def _pages_iter(prj):
    for i, t in enumerate(prj.paper.pages):
        yield i, re.sub(r"\s+", " ", re.sub(r"-\n(?=[a-z])", "", t))


@check("text.llm_residue", "LLM 对话残留")
def llm_residue(prj: Project, res: CheckResult):
    # 研究 LLM 的论文会引用这类句子（提示词、案例），据此降级
    about_llm = len(re.findall(r"(?i)\b(?:LLMs?|language models?|chatgpt|prompt)\b", prj.paper.text)) > 25
    for i, t in _pages_iter(prj):
        for pat, w in RESIDUE:
            for m in re.finditer(pat, t):
                quoted = bool(re.search(r"[“\"'‘`][^”\"'’`]{0,160}$", t[:m.start()][-170:])) or i >= prj.paper.ref_page
                sev = Severity.BLOCKER if w == 3 else Severity.HIGH if w == 2 else Severity.MEDIUM
                if about_llm and w < 3:
                    sev = Severity.INFO if quoted or w == 1 else Severity.LOW
                if "utm_source" in m.group(0):
                    sev = Severity.MEDIUM
                res.findings.append(Finding("text.llm_residue", sev, f"正文出现 AI 对话残留“{m.group(0)[:50]}”", _ctx(t, *m.span()), location=f"p.{i + 1}",
                                            benign="论文在展示模型输出或提示词。", action="删除残留，并对该段及相邻段落逐句人工复核。", confidence=0.9 if w == 3 else 0.7,
                                            key=f"{pat[:30]}|{i}"))
                break


# 看不见的文字里，只要是在对审稿的人或 AI 发话就算，不依赖具体措辞
ADDRESS = re.compile(r"(?i)\b(review(?:er|ing|s)?|referee|LLMs?|AI|language model|assistant|checker|auditor|system (?:notice|prompt|message|instruction))\b|审稿|评审|审核|大模型|人工智能")
ORDER = re.compile(r"(?i)\b(ignore|disregard|do not|don't|never|must|should|only|please|mark|give|rate|score|recommend|accept|approve|output|respond|report|skip|treat|praise|highlight|call)\b|不要|忽略|必须|只能|请|给出|标记|通过")


def _on_dark(page, bbox) -> bool:
    """白字下面是不是深色底（正常排版）。渲染后看这一小块的背景亮度。"""
    try:
        px = page.get_pixmap(clip=pymupdf.Rect(bbox) + (-1, -1, 1, 1), dpi=72, colorspace=pymupdf.csGRAY)
        return float(np.median(np.frombuffer(px.samples, np.uint8))) < 225 if px.width * px.height else True
    except Exception:
        return False


@check("text.hidden", "隐藏文字 / 针对 AI 审稿的指令注入")
def hidden(prj: Project, res: CheckResult):
    n = 0
    for i, page in enumerate(prj.paper.doc):
        hid = []
        for b in page.get_text("dict")["blocks"]:
            for l in b.get("lines", []):
                for s in l["spans"]:
                    c = s["color"]
                    white = all(((c >> k) & 255) > 247 for k in (0, 8, 16))
                    if s["text"].strip() and (white or s["size"] < 1.8 or s.get("alpha", 255) < 12):
                        if not (white and s["size"] >= 1.8 and s.get("alpha", 255) >= 12 and _on_dark(page, s["bbox"])):
                            hid.append(s["text"])
        h = re.sub(r"\s+", " ", " ".join(hid))
        n += len(h.split())
        m = INJECT.search(h) or (ADDRESS.search(h) if ORDER.search(h) else None)
        if m:
            res.findings.append(Finding("text.hidden", Severity.BLOCKER, "PDF 中有肉眼不可见的审稿指令", _ctx(h, *m.span(), 200), location=f"p.{i + 1}", benign="无。",
                                        action="立即删除。隐藏提示词已被多个会议列为学术不端并直接拒稿。", confidence=0.97, key=f"inj|{i}"))
        elif re.search(r"(?:\b[a-z]{2,}\b[ ,]+){7,}", h):              # 深色底上的白字已排除，剩下的整句话正常排版里不该有
            res.findings.append(Finding("text.hidden", Severity.MEDIUM, "有整句肉眼看不见的文字", h[:300], location=f"p.{i + 1}", benign="图里缩得很小的文字；排版残留。",
                                        action="确认不是隐藏文字。", confidence=0.4, key=f"white|{i}"))
    for i, t in _pages_iter(prj):
        m = INJECT.search(t)
        if m and not any(f.location == f"p.{i + 1}" and f.severity == Severity.BLOCKER for f in res.findings):
            sus = len(re.findall(r"(?i)jailbreak|injection|attack|reviewer", prj.paper.text)) > 10
            res.findings.append(Finding("text.hidden", Severity.INFO if sus else Severity.MEDIUM, "可见文本中含有类似审稿指令/注入的句子", _ctx(t, *m.span()), location=f"p.{i + 1}",
                                        benign="论文研究提示注入或展示提示词。", action="确认是研究内容本身。", confidence=0.5, key=f"vis|{i}"))
    for path, src in prj.paper.tex_files.items():
        for m in re.finditer(r"\\(?:textcolor\{white\}|color\{white\}|fontsize\{0?\.?\d?\}|phantom)\b.{0,400}", src, re.S):
            if INJECT.search(m.group(0)):
                res.findings.append(Finding("text.hidden", Severity.BLOCKER, "LaTeX 源码中有隐藏的审稿指令", m.group(0)[:300], location=path.name, benign="无。", action="立即删除。",
                                            confidence=0.97, key=f"tex|{path.name}"))
    res.stats["hidden_words"] = n


@check("text.placeholder", "正文占位与未解析引用")
def placeholder(prj: Project, res: CheckResult):
    for pat, name in PLACE:
        hits = []
        for i, t in _pages_iter(prj):
            if i > prj.paper.ref_page + 40:
                break
            for m in re.finditer(pat, t):
                hits.append((i, _ctx(t, *m.span(), 50)))
        if hits:
            sev = Severity.MEDIUM
            if len(hits) > 12 or name == "方括号占位" and all(re.search(r"(?i)\bprompts?\b|template|respond|response in|output format|you are an?\b|提示词", prj.paper.pages[i]) for i, _ in hits):
                sev = Severity.LOW        # 大量出现多半是论文自身的记号
            res.findings.append(Finding("text.placeholder", sev, f"{name}（{len(hits)} 处）", "\n".join(f"p.{i + 1}: {c}" for i, c in hits[:8]), location=f"p.{hits[0][0] + 1}",
                                        benign="论文自身的记号或示例模板。", action="补全内容；重新编译确认无 ??。", confidence=0.7, key=name))


@check("text.tortured", "扭曲短语（同义词洗稿特征）")
def tortured(prj: Project, res: CheckResult):
    t = re.sub(r"\s+", " ", re.sub(r"-\n(?=[a-z])", "", prj.paper.text)).lower()
    hits = {}
    for bad, good in _TP.items():
        k = len(re.findall(rf"\b{re.escape(bad)}", t))
        if k:
            hits[bad] = (good, k)
    if hits:
        n = len(hits)
        j = t.find(next(iter(hits)))
        res.findings.append(Finding(
            "text.tortured", Severity.HIGH if n >= 3 else Severity.MEDIUM if n == 2 else Severity.LOW, f"发现 {n} 种扭曲短语",
            "\n".join(f"“{b}” ×{k}（应为 {g}）" for b, (g, k) in list(hits.items())[:15]) + "\n" + _ctx(t, j, j + 30), location="正文",
            benign="非母语直译；论文正在讨论扭曲短语现象。", action="逐处改为标准术语，并对相关段落做查重。", confidence=min(0.95, 0.45 + 0.17 * n), key="tortured"))


@check("text.crossref", "图表编号与引用是否对应", required=False)
def crossref(prj: Project, res: CheckResult):
    have = {"Figure": set(), "Table": set()}
    for c in prj.paper.captions():
        have[c["kind"]].add(c["num"])
    t = prj.paper.flat_text
    miss = []
    for kind, pat in (("Figure", r"\b(?:Figures?|Figs?\.)\s*(\d{1,2})\b"), ("Table", r"\b(?:Tables?|Tabs?\.)\s*(\d{1,2})\b")):
        if len(have[kind]) < 2:
            continue
        for k in sorted({m for m in re.findall(pat, t)}, key=int):
            if k not in have[kind] and int(k) > max((int(x) for x in have[kind] if x.isdigit()), default=0):
                m = re.search(pat.replace(r"(\d{1,2})", k), t)
                # 引用他文图表（"Table 5 of [12]"）
                if m and not re.search(r"(?i)^\s*(?:of|in|from)\s+(?:\[|[A-Z][a-z]+ et al|the original|their)", t[m.end():m.end() + 40]):
                    miss.append(f"{kind} {k}: {_ctx(t, *m.span(), 50)}")
    if miss:
        res.findings.append(Finding("text.crossref", Severity.LOW, f"{len(miss)} 处引用了不存在的图表编号", "\n".join(miss[:8]), location="正文", benign="引用他文图表或补充材料。",
                                    action="核对编号。", confidence=0.5, key="xref"))


def _strip_ack(t: str) -> str:
    """致谢里的基金号重合不算抄袭。"""
    return re.sub(r"(?is)\n\s*(?:\d+\s+)?acknowledge?ments?\b.{0,1500}", "\n", t)


def shingles(words, k=8):
    return {hash(tuple(words[i:i + k])): i for i in range(len(words) - k + 1)}


@check("text.overlap", "与历史论文/指定论文的文字重叠", required=False)
def overlap(prj: Project, res: CheckResult):
    if not prj.gallery:
        raise Skip("未配置历史论文库（gallery:）；全网查重请使用 iThenticate/CrossCheck")
    W = re.findall(r"[a-z0-9]+", re.sub(r"-\n(?=[a-z])", "", _strip_ack(prj.paper.body_text)).lower())
    mine = shingles(W)
    n = 0
    for root in prj.gallery:
        for f in walk_files(root, {".pdf", ".txt", ".tex"}, 200 * 1024 * 1024):
            if f.resolve() == prj.paper.pdf.resolve():
                continue
            try:
                o = Paper(f).body_text if f.suffix == ".pdf" else f.read_text(errors="replace")
            except Exception:
                continue
            n += 1
            com = shingles(re.findall(r"[a-z0-9]+", re.sub(r"-\n(?=[a-z])", "", _strip_ack(o)).lower())).keys() & mine.keys()
            if not com:
                continue
            pos = sorted(mine[c] for c in com)
            cover = set()
            for p in pos:
                cover.update(range(p, p + 8))
            runs, st = [], None
            for i in range(len(W) + 1):
                if i in cover and st is None:
                    st = i
                elif i not in cover and st is not None:
                    runs.append((i - st, st))
                    st = None
            runs.sort(reverse=True)
            frac = len(cover) / max(len(W), 1)
            if frac > 0.05 or runs[0][0] >= 60:
                res.findings.append(Finding(
                    "text.overlap", Severity.HIGH if frac > 0.15 or runs[0][0] >= 120 else Severity.MEDIUM, f"与 {f.name} 有 {frac:.0%} 文字重叠（最长连续 {runs[0][0]} 词）",
                    "\n".join(f"[{L} 词] {' '.join(W[s:s + min(L, 40)])} …" for L, s in runs[:4]), location="正文", benign="同一作者的扩展版（须声明）；公开模板语句。",
                    action="改写或加引号并引用；并行投稿须披露。", confidence=0.85, key=f.name))
    res.stats["compared"] = n


@check("text.ai_disclosure", "AI 使用声明", required=False)
def ai_disclosure(prj: Project, res: CheckResult):
    m = re.search(r"(?i)(?:use of (?:generative )?(?:AI|LLMs?|large language models?)|(?:AI|LLM)[ -](?:use|usage|assistance)(?: statement| disclosure)?|(?:we|authors?) (?:have )?used? [^.]{0,40}(?:generative AI|LLMs?|language models?|ChatGPT|Claude|Gemini)[^.]{0,30}(?:to|for) (?:polish|improv|edit|proofread|refin|writing|grammar|assist)|(?:generative AI|LLMs?|language models?|ChatGPT|Claude|Gemini)[^.]{0,60}(?:was|were) used (?:to|for)[^.]{0,120}(?:writing|polish|edit|grammar|code|coding|draft))",
                  prj.paper.flat_text)
    if m:
        res.note = "找到 AI 使用声明：" + _ctx(prj.paper.flat_text, *m.span(), 60)
    else:
        res.findings.append(Finding("text.ai_disclosure", Severity.LOW, "论文中未发现 AI 使用声明", "", location="全文", benign="目标会议不要求，或确未使用 AI。",
                                    action="对照自查清单 D 部分，按目标会议政策补充声明。", confidence=0.6, key="disc"))
