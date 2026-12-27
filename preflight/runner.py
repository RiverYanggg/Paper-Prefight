"""执行检查项并汇总。"""
from __future__ import annotations

import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from pymupdf import Rect as fitz_rect

from .context import Project
from .models import CheckResult
from .registry import Skip, in_scope, load_all


def _no_text(prj) -> str:
    """整页图片或文字转曲的 PDF 抽不出文字，查了等于没查。"""
    P = prj.paper.pages
    n = sum(len(p.strip()) for p in P)
    return f"PDF 几乎没有可抽取的文字（{len(P)} 页共 {n} 字符），请导出带文字层的版本" if len(P) >= 1 and n < 120 * len(P) else ""


def _image_pages(prj) -> list[int]:
    c = prj.__dict__.get("_imgpages")
    if c is None:
        c = [i + 1 for i, t in enumerate(prj.paper.pages) if len(t.strip()) < 50 and
             any(abs((r := fitz_rect(x["bbox"])).width * r.height) > 0.7 * abs(prj.paper.doc[i].rect.width * prj.paper.doc[i].rect.height) for x in prj.paper.doc[i].get_image_info())]
        prj.__dict__["_imgpages"] = c
    return c


def run_checks(prj: Project, only: list[str] | None = None, exclude: list[str] | None = None,
               progress=lambda *_: None) -> list[CheckResult]:
    checks = load_all()
    bad = [o for o in (only or []) + (exclude or []) if not any(c.startswith(o) for c in checks)]
    if bad:                     # 写错检查名不能悄悄变成"什么都没查"
        raise ValueError(f"没有名为 {'、'.join(bad)} 的检查；可用类别：{'、'.join(sorted({c.split('.')[0] for c in checks}))}")
    sel = [c for c in checks.values()
           if in_scope(c.id, prj.scope) and (not only or any(c.id.startswith(o) for o in only))
           and not (exclude and any(c.id.startswith(o) for o in exclude))]

    def run(c):
        r = CheckResult(c.id, c.name, "ok", required=c.required)
        t = time.time()
        try:
            if c.network and prj.offline and not c.offline_ok:
                raise Skip("离线模式，未联网核验")
            if c.llm and prj.llm in ("", "none"):
                raise Skip("未启用 LLM 审读（--llm claude|codex|deepseek|anthropic|openai）")
            if c.id.startswith(("text.", "citation.")) and (why := _no_text(prj)):
                raise Skip(why)
            c.func(prj, r)
            if c.id.startswith("text.") and (pg := _image_pages(prj)):
                r.status, r.note = "partial", (r.note + "；" if r.note else "") + f"第 {'、'.join(map(str, pg[:12]))} 页是整页图片，没有可查的文字"
        except Skip as e:
            r.status, r.note = "skipped", str(e)
        except Exception as e:  # 单项失败不能拖垮整体，但必须如实记录
            r.status, r.note = "error", f"{type(e).__name__}: {e}"
            r.stats["traceback"] = traceback.format_exc()[-3000:]
        r.seconds = time.time() - t
        r.findings.sort(key=lambda f: (-f.severity, -f.confidence))
        seen: dict[str, str] = {}                     # 编号必须唯一，否则说明/放行会对不上
        uniq = []
        for f in r.findings:
            base, k = f.key or f.location + "|" + f.title, 1
            while f.fingerprint in seen and seen[f.fingerprint] != f.evidence:
                k += 1
                f.key = f"{base}#{k}"
            if f.fingerprint not in seen:
                seen[f.fingerprint] = f.evidence
                uniq.append(f)
        r.findings = uniq
        progress(c, r)
        return r

    # MuPDF 非线程安全：本地检查串行；网络 / LLM 检查只用已缓存的文本，可并行
    local = [c for c in sel if not (c.network or c.llm)]
    remote = [c for c in sel if c.network or c.llm]
    _warmup(prj, remote)
    out = {}
    with ThreadPoolExecutor(4) as ex:
        fut = {c.id: ex.submit(run, c) for c in remote}
        for c in local:
            out[c.id] = run(c)
        for k, f in fut.items():
            out[k] = f.result()
    return [out[c.id] for c in sel]


def _warmup(prj: Project, remote):
    """在主线程里备好所有需要 MuPDF 的内容，供联网/LLM 线程使用。"""
    from .checks.citations import get_refs
    from .checks.llm_review import figure_pages
    _ = prj.paper.pages, prj.paper.text, prj.paper.body_text, prj.paper.captions(), prj.paper.sha256
    if any(c.network for c in remote):
        try:
            get_refs(prj)
        except Exception:                       # 真正的错误由对应检查项如实上报
            pass
    if prj.llm not in ("", "none") and any(c.id == "logic.figure_review" for c in remote):
        figure_pages(prj)
