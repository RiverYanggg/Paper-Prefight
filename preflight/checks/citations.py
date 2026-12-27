"""参考文献真实性、元数据一致性、撤稿筛查。"""
from __future__ import annotations

import re
from pathlib import Path
import threading
from concurrent.futures import ThreadPoolExecutor

from .. import retraction
from ..biblio import Biblio, Rec, SourceDown, title_diff, title_flip, title_sim
from ..context import Project
from ..models import CheckResult, Finding, Severity
from ..refs import Ref, coverage, extract_refs, norm
from ..registry import Skip, check

PLACEHOLDER = [
    (r"\b(?:John|Jane)\s+(?:Doe|Smith)\b.*\b(?:Jane|John)\s+(?:Doe|Smith)\b|\b(?:John|Jane)\s+Doe\b|\bDoe,\s*J(?:ohn|ane|\.)", "占位人名"),
    (r"(?i)\bfirst\s*name\b|\blast\s*name\b|\bauthor\s*(?:one|two|name|1|2|a|b)\b(?!s| (?:disambig|ambigu))|\bauthors?\s+(?:unknown|tbd)\b", "占位作者"),
    (r"(?i)\b\d{4}\.x{4,5}\b|arxiv[:\s]*(?:\d{2})?x{2,}|\bdoi[:\s]*(?:10\.)?x{3,}|10\.\d{4,5}/x{3,}|\bx{4,}\b", "占位编号"),
    (r"\bTODO\b|(?i:\b(?:TBD|FIXME|citation needed|placeholder|insert (?:reference|citation)|to be added)\b)|\?\?\?", "待填内容"),
    (r"(?:(?<=(?i:arxiv)\.)|(?<=abs/)|(?<=pdf/)|(?<![\w./]))(?:1234\.5678\d?|\d{4}\.(?:12345|00000|99999))\b", "疑似占位 arXiv 编号"),
    (r"(?i)\burl\s+to\s+be\b|example\.com", "占位链接"),
]


def get_refs(prj: Project) -> tuple[list[Ref], str]:
    c = prj.__dict__.get("_refs")
    if c is None:
        c = prj.__dict__["_refs"] = extract_refs(prj.paper)
    return c


def _covered(prj, res, src):
    """条目没切全时必须说出来，否则“只核了三条”也会显示成已执行。"""
    if src == "pdf" and (g := coverage(prj.paper))[1] >= 3:
        res.status, res.note = "partial", res.note + f"参考文献版式没有完全切开：约 {g[1]} 条粘连在一起未核验（已核 {g[0]} 条），请提供 .bib（tex:）"


def _loc(r: Ref) -> str:
    return f"参考文献 {r.label}" + (f" (p.{r.page + 1})" if r.page >= 0 else "")


@check("citation.placeholder", "参考文献占位符")
def placeholder(prj: Project, res: CheckResult):
    refs, src = get_refs(prj)
    res.stats.update(references=len(refs), source=src)
    if not refs:
        raise Skip("未能从 PDF 中切分出参考文献；请提供 .bib（tex:）")
    for r in refs:
        for pat, name in PLACEHOLDER:
            m = re.search(pat, r.raw)
            if m and not (name == "占位编号" and "xxx" in m.group(0).lower() and re.search(r"(?i)\bXXXX\b(?=.{0,3}(challenge|dataset))", r.raw)):
                res.findings.append(Finding(
                    "citation.placeholder", Severity.BLOCKER, f"参考文献含{name}“{m.group(0)[:40]}”", r.raw[:400], location=_loc(r),
                    benign="极少数情况下真实作者确叫该名字。", action="找到真实文献并从出版方页面重新导出 BibTeX；找不到则删除引用及依赖它的论断。",
                    confidence=0.95, key=r.title[:60] or r.raw[:60]))
                break


def _in_raw(r: Ref, c: Rec) -> bool:
    """数据库题名完整出现在条目原文里（弥补题名切分错误）；太短的泛题名（如 "Pre-trained Language Models"）不算。"""
    nt = norm(c.title)
    return len(nt.split()) >= 4 and nt in norm(r.raw) and len(nt) >= 0.6 * len(norm(r.title))


def _first_ok(a: str, toks: set) -> bool:
    return a.split()[-1] in toks


def author_overlap(r: Ref, c: Rec) -> tuple[float, list[str]]:
    """参考文献所列作者中，有多少能在真实作者表中找到。"""
    if not r.authors or not c.authors:
        return 1.0, []
    full = {norm(n) for n in c.names} | set(c.authors)
    toks = set(" ".join(full).split())
    cj = {x.replace(" ", "") for x in full}
    miss = []
    au = [a for a in r.authors if len(a.split()) <= 5] or r.authors      # 换页时混进来的页眉，不是人名
    inc = len(c.authors) <= 2 and len(au) >= 3 and _first_ok(au[0], toks)       # 数据库只收了第一作者：无从比对其余人
    if inc or len(au) <= 2 and re.search(rf"\b{re.escape(au[0].split()[-1])}\b", norm(c.title)) and not re.search(rf"\b{re.escape(au[0].split()[-1])}\b", norm(r.title)):
        return 1.0, []                                                           # 后者：命中的是该书的书评条目，题名里带着原作者
    for a in au:
        w = a.split()
        ok = a in full or a.replace(" ", "") in cj or w[-1] in toks or all(x in toks for x in w) or \
            any(len(a) > 4 and (a.replace(" ", "") in t or (len(t) > 4 and _close(a, t))) for t in toks)
        if not ok:
            miss.append(a)
    if miss:                      # "Jiang Kaiyuan" 之类姓在前、无逗号：改为反查真实姓氏是否都写在条目里
        raw = set(norm(r.author_text).split())
        if sum(all(w in raw for w in s.split()) for s in set(c.authors)) >= len(au):
            return 1.0, []
    return 1 - len(miss) / len(au), miss


def _close(a: str, b: str) -> bool:
    from rapidfuzz.distance import Levenshtein
    return Levenshtein.distance(a.replace(" ", ""), b) <= (1 if len(b) < 7 else 2)


def _near(a: str, b: str) -> bool:
    """姓氏拼写接近（含相邻字母互换）。"""
    from rapidfuzz.distance import DamerauLevenshtein as D
    return a != b and len(a) > 2 and D.distance(a, b) <= (1 if len(a) < 6 else 2)


_KNOWN = None


def _known(r: Ref) -> str:
    """真实但数据库常不收录的高频文献（课程讲义、技术报告、研讨会）。"""
    global _KNOWN
    if _KNOWN is None:
        t = (Path(__file__).parent.parent / "data/known_unindexed.tsv").read_text(encoding="utf-8")
        _KNOWN = [ln.split("\t") for ln in t.splitlines() if ln.strip() and not ln.startswith("#")]
    for a, title, note in _KNOWN:
        if r.authors and a in r.authors[0].split() and title_sim(r.title, title) >= 92:
            return note
    return ""


_ORG = re.compile(r"\b(team|developers?|collaboration|consortium|group|foundation|openai|computer|inc|google|meta|microsoft|ai|centers? for|ministry|institute|association|society|committee|organi[sz]ation|department|agency|council|federation)\b")
# 收录近乎完整的出处：在这些地方"查无此文"才是强证据。地区性期刊、译名题目常不登记 DOI，只能请作者核对
_COVERED = re.compile(r"(?i)\b(arxiv|corr|icml|iclr|neurips|nips|cvpr|iccv|eccv|acl|emnlp|naacl|coling|aaai|ijcai|kdd|sigir|www|jmlr|tmlr|tacl|icra|iros|corl|colm|interspeech|icassp|miccai|ieee|acm|usenix|lncs|"
                      r"nature|science|cell|pnas|plos|lancet|elife|frontiers|sensors|bioinformatics|neurocomputing|neural networks|pattern recognition)\b|"
                      r"neural information processing|machine learning|computer vision|computational linguistics|artificial intelligence|learning representations|knowledge discovery|language processing|proceedings of the national academy")
# “城市: 出版机构; 年份” 或出版社字样：书籍、政府报告、机构出版物，学术库多半不收录
_PRESS = re.compile(r"\b[A-Z][\w.'’-]+(?: [A-Z][\w.'’-]+)?(?:, [A-Z]{2})?: ?(?!.{0,60}\b(?:IEEE|ACM|Springer|ACL|PMLR))[A-Z][^:]{3,110}?[;,] ?(?:19|20)\d\d|: ?(?:Elsevier|Springer|Wiley|Routledge|Sage)[;,] ?(?:19|20)\d\d|(?i:\buniversity press\b|\bpublish(?:er|ing)\b|\bpress\b(?! release))|\bEds?\.|\beditors?\b")
_BADTITLE = re.compile(r"(?i)^\W*(doi\b|https?:|www\.|org/|arxiv\s*:|pmid|[\d\W]+$)|\bPMID\b|^[\w .&]{2,40},?\s*\d+\s*(\(\d+\))?\s*:\s*\d+")
_GREY = re.compile(r"(?i)\bnews\b|\btimes\b|magazine|press release|anonymous|workshop|lecture|tech(nical|\.)? ?rep|report|national conference|summer school|working paper|thesis|submitted to|under review|manuscript|in preparation|forthcoming|to appear")


def _misspelt(r: Ref, c: Rec) -> list[str]:
    """姓氏与真实作者只差一两个字母（对得上人，但写错了）。"""
    toks = set(" ".join({norm(n) for n in c.names} | set(c.authors)).split())
    joined = {norm(n).replace(" ", "") for n in c.names} | {x.replace(" ", "") for x in c.authors}
    bad = []
    for a in r.authors:
        w = a.split()[-1]
        if len(w) >= 5 and w not in toks and a.replace(" ", "") not in joined and not any(w in j for j in joined):
            hit = [t for t in toks if len(t) >= 5 and _near(w, t)]
            if hit:
                bad.append(f"{w}→{hit[0]}")
    return bad


def _verify(r: Ref, bib: Biblio, ax: dict, down: set) -> dict:
    """返回 verdict: ok | authors | altered | missing | wrong_id | web | unverified"""
    out = {"ref": r, "cands": [], "tried": [], "id_rec": None, "id_issue": ""}
    if _BADTITLE.search(r.title):                  # 物理类文献常不写题名，解析到的其实是编号、网址或卷页
        r.title = ""
    cands: list[Rec] = []

    def attempt(name, fn, *a):
        try:
            v = fn(*a)
            out["tried"].append(name)
            return v
        except SourceDown as e:
            down.add(str(e).split(":")[0])
        except (KeyError, ValueError, TypeError) as e:
            down.add(f"{name}({type(e).__name__})")
        return None

    out["id_unchecked"] = bool(r.arxiv and r.arxiv not in ax)
    if r.arxiv and r.arxiv in ax:
        rec = ax[r.arxiv]
        out["id_kind"] = f"arXiv:{r.arxiv}"
        if rec is None:
            out["id_issue"] = "编号不存在"
        else:
            out["id_rec"] = rec
            if r.title and title_sim(r.title, rec.title) < 70 and norm(rec.title)[:40] not in norm(r.raw):
                if r.authors and author_overlap(r, rec)[0] >= 0.6:
                    out["renamed"] = rec           # 作者一致、题名不同：多为预印本改过名
                    cands.append(rec)
                else:
                    out["id_issue"] = "编号指向另一篇论文"
            else:
                cands.append(rec)
    if r.doi:
        n0 = len(out["tried"])
        rec = attempt("DOI", bib.doi, r.doi)
        if len(out["tried"]) > n0:
            if rec is None and re.search(re.escape(r.doi) + r"[.\s]\s?[a-z0-9]", r.raw.lower()):
                pass                               # DOI 在 PDF 换行处被截断，不能据此下结论
            elif rec is None:
                out["id_issue"] = out["id_issue"] or "DOI 不存在"
                out["id_kind"] = f"doi:{r.doi}"
            elif rec.title and r.title:
                if r.title and title_sim(r.title, rec.title) < 65 and norm(rec.title)[:40] not in norm(r.raw):
                    out["id_issue"] = out["id_issue"] or "DOI 指向另一篇论文"
                    out["id_kind"], out["id_rec"] = f"doi:{r.doi}", rec
                else:
                    cands.append(rec)
            elif rec is not None:                  # 编号有效，但题名无从比对：看作者是否对得上
                out["doi_ok"] = not rec.names or not r.authors or any(len(a) > 2 and a in norm(r.raw) for a in rec.authors)
                if out["doi_ok"]:
                    out["id_rec"] = rec

    def good():
        g = [c for c in cands if title_sim(r.title, c.title) >= 90 or _in_raw(r, c)]
        return any(author_overlap(r, c)[0] >= 0.75 for c in g)

    # 没写出处、但明显是论文（多位作者 + 长题名）：仍按论文核验
    paperlike = r.kind == "misc" and len(r.authors) >= 2 and len(norm(r.title).split()) >= 5
    if len(norm(r.title).split()) >= 2 and not good():
        # 本地 DBLP 最快且不外发；其余按覆盖面与限额排序
        plan = [("DBLP", bib.dblp, r.title), ("Crossref", bib.crossref, r.raw if len(r.raw) < 400 else r.title),
                ("arXiv", lambda t: bib.arxiv_title(t, r.authors[0].split()[-1] if r.authors else ""), r.title), ("OpenReview", bib.openreview, r.title),
                ("OpenAlex", bib.openalex, r.title), ("SemanticScholar", bib.s2, r.title)]
        for name, fn, arg in plan:
            titled = any(title_sim(r.title, c.title) >= 90 for c in cands)
            if titled and name in ("OpenReview", "OpenAlex", "SemanticScholar") and len(out["tried"]) >= 3:
                break                              # 题名已确认存在，只是作者不符，三个源足够
            if (r.kind in ("web", "software") or r.kind == "misc" and not paperlike) and name in ("OpenReview", "OpenAlex", "SemanticScholar"):
                break
            v = attempt(name, fn, arg)
            if v:
                cands += v
                if good():
                    break
    if out["tried"] and not any(title_sim(r.title, c.title) >= 90 for c in cands) and "Crossref" in out["tried"] and len(r.raw) < 400 \
            and not (r.kind in ("web", "software") or r.kind == "misc" and not paperlike):
        cands += attempt("Crossref", bib.crossref, r.title) or []      # 整条检索没中，再按题名查一次，避免误判
    out["tried"] = list(dict.fromkeys(out["tried"]))
    cands = [c for c in cands if c.names or c is out.get("id_rec")]     # 论文集条目没有作者，不参与比对
    out["cands"] = cands
    # 选最佳
    best, bs = None, (-1.0, -1.0)
    for c in cands:
        s = title_sim(r.title, c.title)
        ov = author_overlap(r, c)[0]
        nt = norm(c.title)
        if _in_raw(r, c) or nt in norm(r.raw) and len(nt) >= 8 and ov >= 0.75 and r.authors:
            s = max(s, 97.0)
        k = (float(s >= 90) * 100 + float(s >= 90) * ov * 10 + s / 100, ov)
        if k > bs:
            best, bs = c, k
            out["sim"], out["ov"] = s, ov
    out["best"] = best
    s, ov = out.get("sim", 0), out.get("ov", 0)
    T = set(out["tried"])
    # "查无此文"必须建立在足够覆盖面上：综合库（Crossref/OpenAlex/S2）+ 计算机/预印本库（DBLP/arXiv/OpenReview）
    enough = bool(T & {"Crossref", "OpenAlex", "SemanticScholar"}) and len(T & {"DBLP", "arXiv", "OpenReview"}) >= 1 and \
        len(T & {"Crossref", "OpenAlex", "SemanticScholar", "DBLP", "arXiv", "OpenReview"}) >= 3
    def tsim(c):          # 与上面同一口径：题名完整出现在条目原文里也算吻合
        return 97.0 if _in_raw(r, c) else title_sim(r.title, c.title)

    if "Crossref" not in T and not r.arxiv and not _COVERED.search(r.raw.replace(r.title, " ")):
        enough = False                             # 期刊文章以 Crossref 收录最全，它没响应时不能说“查无此文”
    known = _known(r)
    if out.get("doi_ok") and (not r.title or not (best and s >= 90)):
        out["verdict"] = "ok"
    elif not r.title and not out["id_issue"]:
        out["verdict"] = "unparsed"
    elif known:
        out["verdict"], out["known"], out["best"] = "ok", known, None
    elif not out["tried"] and not best and not out["id_issue"]:
        out["verdict"] = "unparsed" if r.kind not in ("web", "software") else "web"
    elif best and s >= 90 and not (ov < 0.5 and r.authors and s < 97 and title_diff(r.title, best.title)):
        org = len(best.names) == 1 and (_ORG.search(norm(best.names[0])) or len(norm(best.names[0]).split()) >= 4 or norm(best.names[0]) in norm(best.title))
        out["verdict"] = "ok" if ov >= 0.5 or not r.authors or org else "authors"      # 数据库只登记了机构作者，无从比对
        # 列出的作者大多对，但混入多个不存在的人
        miss = author_overlap(r, best)[1]
        if out["verdict"] == "ok" and len(miss) >= 2 and ov < 0.75:
            out["verdict"] = "authors_partial"
        out["miss"] = miss
        if out["verdict"] == "ok":
            same = [c for c in cands if tsim(c) >= 90]
            out["diff"] = min((title_diff(r.title, c.title) for c in same), key=len, default=[])
            full = [c for c in same if len(c.names) >= len(r.authors)]          # 数据库作者表至少和引用一样长才可比
            one = min((author_overlap(r, c)[1] for c in full), key=len, default=[])
            flips = [title_flip(r.title, c.title) for c in same]
            out["flip"] = "" if not all(flips) else min(flips, key=len, default="")
            if out["diff"] and s < 97 or out["flip"]:
                out["verdict"] = "altered"
            elif one:
                names = [x for c in full for x in c.authors]
                typo = all(any(_near(a.split()[-1], n) for n in names) for a in one)
                out["verdict"], out["miss"] = ("typo" if typo else "authors_partial"), one
            else:
                near = min((_misspelt(r, c) for c in full), key=len, default=[])
                if near:
                    out["verdict"], out["miss"] = "typo", near
    elif (r.kind in ("web", "software") or r.kind == "misc" and not paperlike) and not r.arxiv and not out["id_issue"]:
        out["verdict"] = "web"
    elif any(c is out.get("id_rec") for c in cands) and title_sim(r.title, out["id_rec"].title) >= 80:
        # 编号对得上、题名只差个别词：文献存在，是题名写错，不能说“检索不到”
        out["verdict"], out["best"], out["sim"] = "altered", out["id_rec"], title_sim(r.title, out["id_rec"].title)
        out["diff"] = title_diff(r.title, out["id_rec"].title)
    elif out.get("renamed"):
        out["verdict"], out["best"], out["sim"] = "altered", out["renamed"], title_sim(r.title, out["renamed"].title)
        out["diff"] = title_diff(r.title, out["renamed"].title)
    elif not enough:
        out["verdict"] = "unverified"
    elif best and (s >= 72 and ov >= 0.5 or s >= 50 and ov >= 0.75 and len(r.authors) >= 3 and len(best.names) <= 3 * len(r.authors)):
        out["verdict"] = "altered"
        out["diff"] = title_diff(r.title, best.title)
    else:
        out["verdict"] = "missing"
    if r.doi and "DOI" not in T and out["verdict"] in ("missing", "authors"):
        out["verdict"] = "unverified"              # 条目带 DOI，但 DOI 服务当时没响应
    elif out["verdict"] == "authors" and len(norm(best.title)) > 1.4 * len(norm(r.title)) and not r.arxiv:
        out["verdict"], out["loose"] = ("missing" if enough else "unverified"), True      # 只是题名开头相同的另一篇
    return out


_LOCK = threading.Lock()


def verify_all(prj: Project, res: CheckResult):
    with _LOCK:                         # 两个检查共用一次核验
        return _verify_all(prj)


def _bib(prj) -> Biblio:
    return Biblio(Path(prj.config["cache_db"]) if prj.config.get("cache_db") else prj.workdir / "biblio_cache.sqlite")


def _verify_all(prj: Project):
    c = prj.__dict__.get("_verified")
    if c is not None:
        return c
    refs, _ = get_refs(prj)
    bib = _bib(prj)
    down: set = set()
    ax: dict = {}
    ids = [r.arxiv for r in refs if r.arxiv]
    if ids:
        try:
            ax = bib.arxiv_ids(ids)
        except SourceDown as e:
            down.add(str(e).split(":")[0])
    with ThreadPoolExecutor(6) as ex:
        out = list(ex.map(lambda r: _verify(r, bib, ax, down), refs))
    prj.__dict__["_verified"] = (out, down)
    return out, down


@check("citation.verify", "参考文献联网核验", network=True)
def verify(prj: Project, res: CheckResult):
    refs, src = get_refs(prj)
    if not refs:
        raise Skip("未能从 PDF 中切分出参考文献；请提供 .bib（tex:）")
    out, down = verify_all(prj, res)
    cnt: dict[str, int] = {}
    _covered(prj, res, src)
    for o in out:
        r, v, b = o["ref"], o["verdict"], o.get("best")
        cnt[v] = cnt.get(v, 0) + 1
        ph = any(re.search(p, r.raw) for p, _ in PLACEHOLDER)
        merged = len(re.findall(r"[.;,] \(?(?:19|20)\d\d[a-z]?\)?\. ", r.raw)) >= 2       # 两条文献粘在一起：解析不可靠
        nm = f"：{r.title[:48]}{'…' if len(r.title) > 48 else ''}" if r.title else ""
        near = f"\n最接近的真实文献：{b.title}（{', '.join(b.names[:4])}{' 等' if len(b.names) > 4 else ''}，{b.year}，{b.source}）{b.url}" if b and b.title and o.get("sim", 0) > 55 else ""
        idtxt = ""
        if o["id_issue"]:
            idtxt = f"\n{o.get('id_kind', '')} {o['id_issue']}" + (f"：《{o['id_rec'].title}》" if o["id_rec"] else "")
        parsed_ok = len(norm(r.title).split()) >= 3 and len(r.raw) < 900 and not merged
        if v == "missing":
            bookish = r.kind == "book" or bool(_PRESS.search(r.raw)) and not _COVERED.search(re.sub(_PRESS, " ", r.raw.replace(r.title, " ")))
            wrongid = bool(o["id_issue"])
            sev = Severity.MEDIUM if o.get("loose") and not wrongid else Severity.BLOCKER if wrongid and parsed_ok and not bookish and len(norm(r.title).split()) >= 5 else Severity.MEDIUM if wrongid and parsed_ok and not bookish else Severity.MEDIUM if r.kind == "misc" or parsed_ok and not bookish and (_GREY.search(r.raw) or (r.year or 2020) < 1995) else Severity.LOW if bookish or not parsed_ok else \
                Severity.BLOCKER if (_COVERED.search(r.raw.replace(r.title, " ")) and not re.search(r"\[Internet\]|Available from", r.raw)) or r.arxiv or r.doi else Severity.MEDIUM
            res.findings.append(Finding(
                "citation.verify", sev, "检索不到该文献" + ("，且编号对不上" if wrongid else "") + nm,
                f"{r.raw[:380]}\n已查：{'、'.join(o['tried'])}；题名“{r.title[:120]}”无匹配。{idtxt}{near}", location=_loc(r),
                benign="书籍、技术报告、非英文期刊（题名为译名）或极新的文献可能未被收录；PDF 断行也可能导致题名解析错误。",
                action="打开出版方页面确认文献存在并附链接；确认不存在则删除，并检查依赖它的论断。",
                confidence=0.9 if wrongid else 0.75 if parsed_ok else 0.4, key=r.title[:60] or r.raw[:60],
                data={"verdict": v, "raw": r.raw[:500], "placeholder": ph}))
        elif v in ("authors", "authors_partial"):
            full = v == "authors"
            # 题名很短（易重名）、书籍/研讨会/90 年代以前/机构作者：只能说"没对上"，不足以判断作者造假
            weak = len(norm(r.title).split()) <= 4 or r.kind in ("book", "software", "misc") or bool(_GREY.search(r.raw)) or \
                (r.year or 2020) < 1995 or bool(_ORG.search(" ".join(r.authors)))
            enough = (len(r.authors) >= 2 or not r.etal) and not weak and not merged
            book = r.kind == "book" or bool(_PRESS.search(r.raw)) or full and len(norm(r.title).split()) <= 3      # 书籍，或 “Q-learning” 这类必然重名的短题名
            short = not full and r.doi and b.source == "Crossref" and r.doi.lower() in (b.url or "").lower() and len(b.names) < len(r.authors)      # DOI 对得上，只是登记的作者没列全
            res.findings.append(Finding(
                "citation.verify", Severity.LOW if r.kind == "web" or book or short else Severity.BLOCKER if full and enough else Severity.MEDIUM,
                "题名真实，但作者" + ("对不上" if full else "名单有出入") + nm,
                f"{r.raw[:380]}\n在真实作者表中找不到：{', '.join(o['miss'][:10])}{near}{idtxt}", location=_loc(r),
                benign="同名文献；数据库作者表不全；预印本与正式版作者有变动。", action="从出版方页面重新导出 BibTeX。",
                confidence=0.85 if full else 0.65, key=r.title[:60], data={"verdict": v, "raw": r.raw[:500]}))
        elif v == "typo":
            res.findings.append(Finding(
                "citation.verify", Severity.LOW, f"作者姓名疑似拼写错误：{', '.join(o['miss'][:4])}", f"{r.raw[:300]}{near}", location=_loc(r),
                benign="录入笔误；姓名转写差异。", action="从出版方页面重新导出 BibTeX。", confidence=0.6, key=r.title[:60], data={"verdict": v, "raw": r.raw[:500]}))
        elif v == "altered":
            res.findings.append(Finding(
                "citation.verify", Severity.LOW if (same_id := o.get("renamed") or bool(r.doi and b and r.doi.lower() in (b.url or "").lower() and o.get("ov", 0) >= .75)) else Severity.MEDIUM, ("题名与登记的不同，编号和作者都对" if same_id else "题名与真实文献有出入") + nm,
                f"{r.raw[:380]}\n引用的题名：{r.title[:160]}{'；真实题名中没有：' + '、'.join(o['diff'][:6]) if o.get('diff') else ''}{'；' + o['flip'] if o.get('flip') else ''}{near}{idtxt}", location=_loc(r),
                benign="预印本改名、副标题省略、排版断词。", action="核对并更正题名。", confidence=0.6, key=r.title[:60],
                data={"verdict": v, "raw": r.raw[:500], "sim": o.get("sim")}))
        elif o["id_issue"]:
            cnt["wrong_id"] = cnt.get("wrong_id", 0) + 1
            res.findings.append(Finding(
                "citation.verify", Severity.BLOCKER if o.get("id_rec") else Severity.MEDIUM, ("文献存在，但编号指向另一篇论文" if o.get("id_rec") else "文献存在，但 DOI/arXiv 编号是错的") + nm, f"{r.raw[:380]}{idtxt}{near}", location=_loc(r),
                benign="手工录入编号时笔误。", action="更正编号。", confidence=0.85, key=r.title[:60], data={"verdict": "wrong_id", "raw": r.raw[:500]}))
        elif v == "ok" and b and r.year and b.year and abs(r.year - b.year) > 3 and len(o["cands"]) and \
                min((abs(r.year - c.year) for c in o["cands"] if title_sim(c.title, r.title) >= 90 and c.year), default=0) > 3:
            res.findings.append(Finding(
                "citation.verify", Severity.LOW, f"年份相差较大：引用写 {r.year}，数据库为 {b.year}", r.raw[:300] + near, location=_loc(r),
                benign="再版或后续收录。", action="核对年份。", confidence=0.6, key=r.title[:60]))
    res.stats.update(references=len(refs), source=src, verdicts=cnt, sources_down=sorted(down))
    nu = cnt.get("unverified", 0)
    if cnt.get("unparsed"):
        res.note += f"{cnt['unparsed']} 条未能解析出题名，请人工核对。"
    if nu:
        res.note += f"{nu}/{len(refs)} 条因数据源不可用未能核验（{'、'.join(sorted(down)) or '限流'}），请稍后重跑。"
        if nu > 0.1 * len(refs):
            res.status = "error"
    miss = sum(bool(o.get("id_unchecked")) for o in out)
    if miss:                                       # 文献本身能从别的库确认，但编号有没有张冠李戴没查，不能算查过
        res.note += f"arXiv 当时没有响应，{miss} 条文献的 arXiv 编号没有核对，请稍后重跑。"
        if miss > 0.1 * len(refs) and res.status == "ok":
            res.status = "partial"


_JOURNAL = re.compile(r"(?i)journal|\bj\.|trans(actions|\.)|letters|access|science|review|\d+\s*\(\d+\)\s*[:,]|vol\b|sensors|electronics|computing|medicine|\d+\s*:\s*\d+")
_RETRACTED = re.compile(r"(?i)^\W*(retraction note( to)?|retraction|retracted( article| paper)?)\s*[:.]\s*")


@check("citation.retracted", "引用已撤稿文献", network=True, offline_ok=True)
def retracted(prj: Project, res: CheckResult):
    refs, _ = get_refs(prj)
    if not refs:
        raise Skip("未能从 PDF 中切分出参考文献；请提供 .bib（tex:）")
    res.stats["retraction_index"] = retraction.size()
    if not res.stats["retraction_index"]:
        raise Skip("撤稿索引缺失，请运行 `preflight update-db`")
    if prj.offline:
        out = [{"ref": r} for r in refs]
        res.note = "离线模式：只按参考文献自带的 DOI 与题名比对撤稿库。"
    else:
        out, _ = verify_all(prj, res)
    _covered(prj, res, get_refs(prj)[1])
    if not prj.offline:                  # DBLP 先命中时不会再查 Crossref，而撤稿通告只有 Crossref 有：期刊文章补查一次
        bib, dead = _bib(prj), []
        todo = [o for o in out if o.get("best") and "Crossref" not in o["tried"] and "DOI" not in o["tried"] and _JOURNAL.search(o["ref"].raw)]

        def more(o):
            try:
                o["cands"] = o["cands"] + bib.crossref(o["ref"].title)
            except (SourceDown, KeyError, ValueError):
                dead.append(1)
        with ThreadPoolExecutor(4) as ex:
            list(ex.map(more, todo))
        res.stats["crossref_extra"] = len(todo)
        if dead:
            res.note += f"{len(dead)} 条期刊文献因 Crossref 不可用，只比对了本地撤稿库。"
    for o in out:
        r, b = o["ref"], o.get("best")
        hit = retraction.lookup(r.doi) if r.doi else None
        if not hit and b and o.get("sim", 0) >= 90 and o.get("ov", 0) >= 0.5:
            for c in [b] + [c for c in o["cands"] if title_sim(c.title, r.title) >= 95 and author_overlap(r, c)[0] >= 0.5]:
                hit = hit or (retraction.lookup(c.doi) if c.doi else None)
        if not hit and r.title:
            h = retraction.lookup(title=r.title)
            hit = h if h and (not r.year or r.year <= int(h["date"].split("/")[-1])) else None
        if not hit:                      # 撤稿库尚未收录，但出版方已发撤稿通告（题名带 Retraction Note / RETRACTED 前缀）
            for c in o.get("cands", []):
                t = _RETRACTED.sub("", c.title)
                if t != c.title and title_sim(t, r.title) >= 95 and author_overlap(r, c)[0] >= 0.5 and "retract" not in r.raw.lower():
                    hit = {"nature": "Retraction", "date": str(c.year or ""), "reason": f"出版方题名为《{c.title[:120]}》", "notice": c.doi, "matched_by": "撤稿通告题名"}
                    break
        if hit and hit["nature"] != "Correction":
            ret = hit["nature"] == "Retraction"
            # 引用时已知其撤稿并讨论的情形
            aware = bool(re.search(r"(?i)retract", r.raw))
            notice = bool(re.match(r"(?i)\W*(notice of )?retract", r.title or ""))      # 出版方把题名改成了“Notice of Retraction: …”，多半是从检索网站照抄，不代表作者知情
            res.findings.append(Finding(
                "citation.retracted", Severity.MEDIUM if aware and notice else Severity.LOW if aware else Severity.HIGH if ret else Severity.MEDIUM,
                "引用了已撤稿的文献" if ret else "引用的文献附有关注声明（Expression of Concern）",
                f"{r.raw[:350]}\n{hit['nature']}：{hit['date']}；原因：{hit['reason']}；通告 doi:{hit['notice'] or '—'}（按{hit['matched_by']}匹配）",
                location=_loc(r), benign="论文正是在讨论该撤稿事件；或撤稿原因与所引内容无关。",
                action="删除或替换该引用；若必须保留，在正文注明其已撤稿，并确认结论不依赖它。",
                confidence=0.95 if hit["matched_by"] == "DOI" else 0.75, key=r.title[:60] or r.doi))
