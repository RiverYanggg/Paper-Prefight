"""MCP 工具服务。

后台审核：python -m preflight.agent.server <论文.pdf> <固定检查结果.json> <状态.json> [引用缓存.sqlite]
自己在 Claude Code / Codex 里用：preflight mcp（不带论文，由 Agent 调用 open_paper 打开）

任何支持 MCP 的 Agent 都能用。只提供看论文、查文献、计算和提交结果；没有命令行、没有写文件，也不提供签名与放行。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path


CHAT_TOOLS = ("overview", "read_pages", "view_page", "find_text", "calc", "fixed_results", "check_reference")      # 对话时只能看和算，不能改审核结果
PLAIN = ("read_pages", "view_page", "find_text", "calc", "report_issue")          # 评测对照组只给这些通用工具


HOME = Path(os.environ.get("PREFLIGHT_HOME", Path.home() / ".cache" / "preflight")) / "agent"


def workdir(pdf: Path) -> Path:
    from ..context import sha256_file
    return HOME / sha256_file(pdf)[:16]


def build(pdf: Path | None = None, fixed: Path | None = None, state: Path | None = None, cache: str = "", mode: str = ""):
    import pymupdf
    from mcp.server.mcpserver import Image, MCPServer

    from ..context import Paper, Project
    from ..models import Severity
    from .state import ITEMS, KIND, Audit, calc as _calc
    prj = A = job = None
    if pdf:
        prj = Project(Paper(pdf), workdir=state.parent, config={"cache_db": cache}, scope="pdf")
        A = Audit(prj, json.loads(fixed.read_text()), state)
        if mode == "chat": A.save = lambda: None                  # 对话只读，不碰审核记录
    lock = threading.RLock()                        # MuPDF 不是线程安全的，工具调用逐个执行
    m = MCPServer("preflight")

    def tool(f):
        import functools
        if mode and f.__name__ not in {"plain": PLAIN, "chat": CHAT_TOOLS}[mode]: return f

        @functools.wraps(f)
        def g(*a, **k):
            nonlocal job
            with lock:
                if prj is None and f.__name__ != "open_paper": return "请先用 open_paper 打开论文 PDF。"
                try:
                    if job and job[0].poll() is not None:                 # 后台的固定检查跑完了，并入
                        if job[1].exists(): A.load_fixed(json.loads(job[1].read_text()))
                        else: return f"程序的固定检查没有跑成：{job[2].read_text()[-400:]}"
                        job = None
                    return f(*a, **k)
                except Exception as e:              # 出错要让 Agent 看得懂并能继续
                    return f"工具出错：{type(e).__name__}: {e}"
        return m.tool()(g)

    if not pdf:
        @tool
        def open_paper(path: str):
            """打开一篇论文 PDF（绝对路径）。程序的固定检查（联网查文献、曲线指纹、图像重复、表格重算等）会在后台开始，通常要 1 到 5 分钟；不用等，可以先读论文。同一份 PDF 再次打开会接着上次的进度。"""
            nonlocal prj, A, job
            q = Path(path).expanduser().resolve()
            if q.suffix.lower() != ".pdf" or not q.is_file(): return "找不到这个 PDF 文件，请给出绝对路径。"
            paper = Paper(q); n = len(paper.pages); w = workdir(q); w.mkdir(parents=True, exist_ok=True)
            prj, fx, job = Project(paper, workdir=w, scope="pdf"), w / "fixed.json", None
            A = Audit(prj, json.loads(fx.read_text()) if fx.exists() else [], w / "state.json")
            if not fx.exists():
                log = open(w / "fixed.log", "w")
                job = (subprocess.Popen([sys.executable, "-m", "preflight.agent.server", "--fixed", str(q), str(fx)], stdout=log, stderr=log, stdin=subprocess.DEVNULL, env=os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[2])}), fx, w / "fixed.log")
            return f"已打开 {q.name}，共 {n} 页。" + ("固定检查正在后台运行，先调用 overview 并开始读论文。" if job else f"固定检查已完成；上次已提交 {len(A.issues)} 条，清单已交代 {len(A.items)} 项。")

    @tool
    def overview():
        """先调用这个：论文页数、图表清单、程序已做的固定检查、必查清单。"""
        cap = [f"第 {c['page'] + 1} 页 {c['kind']} {c['num']}：{c['text'][:140]}" for c in prj.paper.captions()]
        ck = [f"{c['name']}：{'已执行' if c['status'] == 'ok' else '没有完整执行 ' + c['note']}，{sum(Severity[f['severity']] >= 2 for f in c['findings'])} 条需核对" for c in A.fixed]
        return "\n".join([f"共 {len(A.pages)} 页；参考文献从第 {prj.paper.ref_page + 1} 页开始；含图页面：{'、'.join(map(str, A.figure_pages())) or '无'}", "", "【图表】", *cap, "", "【程序已做的固定检查】（详情用 fixed_results）", *ck, "", "【必查清单】（每项查完用 close_item 交代）",
                          *(f"- {k}：{v}" for k, v in ITEMS.items())])

    @tool
    def read_pages(start: int, end: int):
        """读第 start 到 end 页的文字（一次最多 12 页）。表格在文字里可能错位，拿不准就用 view_page 看原图。"""
        start, end = max(1, start), min(len(A.pages), end, start + 11)
        return "\n\n".join(f"===== 第 {i} 页 =====\n{A.pages[i - 1]}" for i in range(start, end + 1)) or "没有这一页"

    @tool
    def view_page(page: int, part: str = "full"):
        """看某一页的原图，用来核对表格、公式和图。part 取 full、top、middle、bottom、left、right，后几种会放大局部。"""
        if not 1 <= page <= len(A.pages): return "没有这一页"
        p = prj.paper.doc[page - 1]; r = p.rect; w, h = r.width, r.height
        c = {"top": (0, 0, w, h * .42), "middle": (0, h * .3, w, h * .72), "bottom": (0, h * .58, w, h), "left": (0, 0, w * .53, h), "right": (w * .47, 0, w, h)}.get(part)
        px = p.get_pixmap(dpi=120 if c is None else 190, clip=pymupdf.Rect(*c) + (r.x0, r.y0, r.x0, r.y0) if c else None)
        A.viewed.add(page); A.save()
        return [f"第 {page} 页（{part}）", Image(data=px.tobytes("png"), format="png")]

    @tool
    def find_text(query: str):
        """在全文找一个词、数字或短语，返回每一处的页码和上下文。核对同一个数字或设置在各处是否一致时很有用。"""
        q = re.sub(r"\s+", " ", query).strip()
        if len(q) < 1: return "请给出要找的内容"
        pat = r"\s*".join(re.escape(x) for x in q.split(" ")); pat = (r"(?<![\d.])" if q[0].isdigit() else "") + pat + (r"(?!\d|\.\d)" if q[-1].isdigit() else "")
        out = []
        for i, t in enumerate(A.pages):
            t = re.sub(r"\s+", " ", re.sub(r"-\n(?=[a-z])", "", t))
            out += [f"第 {i + 1} 页：…{t[max(0, x.start() - 130):x.end() + 130]}…" for x in re.finditer(pat, t, re.I)]
        return f"共 {len(out)} 处\n" + "\n".join(out[:40]) if out else "全文没有找到（换行、连字符或特殊符号可能影响匹配，可以换短一点的词）"

    @tool
    def calc(expressions: list[str]):
        """精确计算，一次可以给多个算式。支持 + - * / **、sum、mean、sd、min、max、round、sqrt、log、exp；
        pct(旧值, 新值) 求相对提升百分比；p_t(t, df)、p_z(z)、p_f(F, df1, df2)、p_chi2(x, df)、p_r(r, n) 求双侧 p 值。"""
        out = []
        for e in expressions[:80]:
            try:
                out.append(f"{e} = {_calc(e):.8g}")
            except Exception as x:
                out.append(f"{e} 无法计算：{x}")
        return "\n".join(out)

    @tool
    def fixed_results(min_severity: str = "MEDIUM"):
        """程序固定检查的发现（引用核验、撤稿、随机数指纹、图像重复、表格均值、p 值等），带编号、证据和复现办法。min_severity 取 LOW、MEDIUM、HIGH、BLOCKER。"""
        if job: return "固定检查还在后台运行，请先继续读论文、查清单上的其他项，过一会儿再来。"
        lv = Severity[min_severity]
        out = [f"[{f['fingerprint']}] {f['severity_zh']} {f['title']}（{f['location']}）\n{f['evidence'][:1500]}\n常见的无辜原因：{f['benign']}" + (f"\n已复核：{A.reviews[f['fingerprint']]['verdict']}" if f["fingerprint"] in A.reviews else "")
               for c in A.fixed for f in c["findings"] if Severity[f["severity"]] >= lv or f["fingerprint"] in A.machine]
        return "\n\n".join(out) or "没有这个级别以上的发现"

    @tool
    def leads():
        """四位同事分头预读后列出的疑点（没有核实过，有对有错）。自己通读完全文、提交完自己的发现之后再看，然后逐条核实，用 check_leads 交代。"""
        return "\n\n".join(f"[{x['id']}] 第 {x['page']} 页｜{x['title']}\n原文：{x['quote'][:400]}\n理由：{x['why'][:900]}" + (f"\n已核实：{x['verdict']}" if x.get("verdict") else "") for x in A.leads) or "没有预读疑点，跳过这一步。"

    @tool
    def check_leads(results: list[dict]):
        """交代预读疑点的核实结果，一次可以交代多条。每条是 {"id": 疑点编号, "verdict": ..., "reason": ..., "issue": 第几条, "quote": 原文}。
        verdict：reported 成立，issue 写它对应你提交的第几条（必须先 report_issue，而且那一条里要写到这个疑点说的位置和数值，没写到就另外提交一条）；
        dismissed 不成立，reason 写清回到哪一页核对、为什么不是错，论文里有直接说明的用 quote 逐字给出那句；unsure 查过仍不能确定。"""
        out = [f"[{r.get('id')}] " + A.check_lead(int(r.get("id") or 0), str(r.get("verdict") or ""), str(r.get("reason") or ""), str(r.get("quote") or ""), int(r.get("issue") or 0)) for r in results[:40]]
        n = A.todo()
        return "\n".join(x for x in out if not x.endswith("已记录。")) + f"\n共记录 {sum(x.endswith('已记录。') for x in out)} 条。" + (f"还没有核实的：{'、'.join(map(str, n))}" if n else "疑点已全部核实。")

    @tool
    def check_reference(numbers: list[int]):
        """联网核对参考文献，numbers 是文献表里的第几条（从 1 数）。返回原文条目和各文献库查到的记录；一次最多 8 条。固定检查已经查过全部文献，这里用于复核个别条目。"""
        from ..checks.citations import _bib, _verify, get_refs
        refs, _ = get_refs(prj); bib, out = _bib(prj), []
        for n in numbers[:8]:
            if not 1 <= n <= len(refs): out.append(f"第 {n} 条不存在，共 {len(refs)} 条"); continue
            r, down = refs[n - 1], set()
            v = _verify(r, bib, bib.arxiv_ids([r.arxiv]) if r.arxiv else {}, down)
            c = "\n".join(f"  - {x.title} | {', '.join(x.names[:8])}" for x in v["cands"][:5]) or "  没有查到"
            out.append(f"第 {n} 条原文：{r.raw[:500]}\n查过：{'、'.join(v['tried'])}{'；没有响应：' + '、'.join(sorted(down)) if down else ''}\n查到：\n{c}\n编号问题：{v['id_issue'] or '无'}")
        return "\n\n".join(out)

    @tool
    def report_issue(kind: str, severity: str, title: str, quote_a: str, explanation: str, innocent_explanation: str, quote_b: str = "", action: str = "", calculation: str = ""):
        return A.report(kind, severity, title, quote_a, quote_b, explanation, innocent_explanation, action, calculation)

    @tool
    def withdraw_issue(id: int, reason: str):
        """撤回自己提交过的一条（复核后发现不成立）。理由会留档。"""
        return A.withdraw(id, reason)

    @tool
    def review_fixed(fingerprint: str, verdict: str, reason: str, basis: str = "", quote: str = ""):
        """对程序的一条发现给出复核意见。verdict：confirmed 成立、false_alarm 误报、unsure 无法判断。reason 写明你看了哪里、依据是什么。
        判 false_alarm 必须给 basis：misread 程序把图表或文字读错了（须先看过原图）；stated 论文已直接写明（quote 逐字给出那句原文）；database 文献真实存在，只是数据库没收录或记录不全。
        能想出合理解释、但论文没有写明的，一律用 unsure，由作者说明。"""
        return A.review(fingerprint, verdict, reason, basis, quote)

    @tool
    def close_item(item: str, status: str, checked: str):
        """交代必查清单的一项。status：done、partial（没查完或查不了）、not_applicable（论文没有这类内容）。checked 写清查了哪些表、哪些页、重算了什么。"""
        if item == "machine" and job: return "固定检查还在后台运行，这一项请稍后再交代。"
        return A.close(item, status, checked)

    @tool
    def finish():
        """全部查完后调用；清单没有交代完会被退回。"""
        if job: return "固定检查还在后台运行，请等它完成、复核后再结束。"
        r = A.finish()
        if A.finished and not pdf:
            from .. import report
            from .state import to_results
            report.register(prj, report.build(prj, to_results(A, {"harness": "interactive"})))
            r += f"报告在 {prj.workdir}/report.html 和 report.md。"
        return r

    # 问题类型较多，说明由代码生成，避免和校验规则不一致
    if mode == "chat": return m, A
    t = m._tool_manager.get_tool("report_issue")
    t.description = ("提交一条问题；发现一条就提交一条，每个独立的错误单独提交。kind：" + "、".join(f"{k}（{v}）" for k, v in KIND.items()) +
                     "。severity：high 摘要/结论/主表的核心数字或结论方向因此不成立；medium 确有矛盾或算错，作者必须改；low 笔误或表述不清。"
                     "wrong_citation 只用于引到了另一篇文献、或文献表那一条不是真实文献，一律定为底线，severity 填 high 即可；quote_a 抄正文引用处，quote_b 抄文献表里那一条。人名拼写、年份卷期、重复条目用 citation_issue。"
                     "quote_a、quote_b 从论文逐字复制（至少 15 个字符的连续原文），矛盾类必须给两处；程序会核对，找不到就退回。calculation 只写算式，由程序计算。innocent_explanation 写最可能的无辜解释。")
    return m, A


def fixed_job(pdf: Path, out: Path):
    from ..context import Paper, Project
    from ..runner import run_checks
    r = run_checks(Project(Paper(pdf), workdir=out.parent, scope="pdf"), exclude=["logic."])
    t = out.with_suffix(".tmp"); t.write_text(json.dumps([x.to_dict() for x in r], ensure_ascii=False), encoding="utf-8"); os.replace(t, out)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fixed"]:
        fixed_job(Path(sys.argv[2]), Path(sys.argv[3])); sys.exit()
    if len(sys.argv) == 1:
        build()[0].run(); sys.exit()
    build(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4] if len(sys.argv) > 4 else "", sys.argv[5] if len(sys.argv) > 5 else "")[0].run()
