"""结果可追溯性：论文表格中的数字能否在归档的日志/结果文件里找到。"""
from __future__ import annotations

import re
from collections import defaultdict

from ..context import Project, walk_files
from ..models import CheckResult, Finding, Severity
from ..registry import Skip, check
from ..tables import all_tables, pdf_not_in_tex

LOGEXT = {".log", ".txt", ".out", ".err", ".json", ".jsonl", ".csv", ".tsv", ".yaml", ".yml", ".xlsx"}      # 不含 .md：手写笔记不能当作数字来源
NUM = re.compile(r"(?<![\w.])[+-]?\d+\.\d+(?:[eE][+-]?\d+)?(?![\w.]*\d)|(?<![\w.])\d+(?=\s*(?:%|\b))")
OURS = re.compile(r"(?i)\bours?\b|本文")


def numbers_in(prj: Project, cap=3_000_000, lost: list | None = None) -> tuple[dict[float, set], int]:
    """所有归档数值 → 出处文件；没读完的文件写入 lost。"""
    lost = [] if lost is None else lost
    idx: dict[float, set] = defaultdict(set)
    nf = n = 0
    for root in list(prj.logs) + list(prj.data):
        for f in walk_files(root, LOGEXT, 300 << 20, skipped=(sk := [])):
            nf += 1
            if f.suffix.lower() == ".xlsx":
                from .data_forensics import load_columns
                try:
                    vals = [x for c in load_columns(f)[0] for x in c.vals]
                except Exception as e:
                    lost.append(f"{f.name}（{type(e).__name__}）")
                    continue
            else:
                vals = []
                with open(f, errors="replace") as fh:
                    for line in fh:
                        for m in NUM.findall(line):
                            try:
                                vals.append(float(m))
                            except ValueError:
                                pass
                        if len(vals) > cap:
                            lost.append(f"{f.name}（数字过多，只读了前面部分）")
                            break
            for v in vals:
                n += 1
                idx[v].add(f.name)
        lost += [f"{p.name}（{w}）" for p, w in sk]
    return idx, nf


def _dedupe(T):
    """同一张表可能被两种版面算法各抽一次，保留数字更多的那份。"""
    best = {}
    for t in T:
        k = (t.label, t.page) if t.label else id(t)
        n = sum(1 for _, cs in t.rows for c in cs if c and c.is_num)
        if k not in best or n > best[k][0]:
            best[k] = (n, t)
    return [t for _, t in best.values()]


@check("trace.numbers", "表格数字 ↔ 原始日志")
def trace_numbers(prj: Project, res: CheckResult):
    if not prj.logs:
        raise Skip("未提供评测原始日志（logs:），无法核对论文数字的来源")
    T = _dedupe(all_tables(prj))
    if not T:
        raise Skip("未能从论文抽取表格；请提供 LaTeX 源码（tex:）")
    idx, nf = numbers_in(prj, lost=(lost := []))
    if not nf:
        raise Skip("logs: 目录中没有可读的日志文件")
    # 按 1~4 位小数建立舍入表（含 ×100 的百分比换算）
    look: dict[tuple[int, float], set] = {}
    for v, fs in idx.items():
        for x in (v, v * 100):
            if abs(x) > 1e7:
                continue
            for d in (1, 2, 3, 4):
                s = look.setdefault((d, round(x, d)), set())
                if len(s) < 4:
                    s.update(list(fs)[:4])
                # 银行家舍入/向下截断的容差
                y = int(x * 10 ** d + (0.5 if x >= 0 else -0.5)) / 10 ** d
                if y != round(x, d):
                    look.setdefault((d, y), set()).update(list(fs)[:4])
    tot = hit = 0
    miss_by_table = []
    for t in T:
        m, k = [], 0
        for lab, cells in t.rows:
            for j, c in enumerate(cells):
                if not c or not c.is_num or c.dec == 0:
                    continue
                k += 1
                f = look.get((min(c.dec, 4), round(c.val, min(c.dec, 4))))
                if f:
                    hit += 1
                else:
                    m.append((lab, t.colname(j), c.text, bool(OURS.search(lab)) or c.bold))
        tot += k
        if m and k:
            miss_by_table.append((t, m, k))
    res.stats.update(log_files=nf, table_numbers=tot, traced=hit)
    res.note = f"论文表格共 {tot} 个带小数的数字，{hit} 个能在 {nf} 个归档文件中找到。" + (f"{len(lost)} 个日志没有读全：{'、'.join(lost[:5])}" if lost else "")
    if lost:
        res.status = "partial"
    for t, m, k in miss_by_table:
        ours = [x for x in m if x[3]]
        show = ours or m
        sev = Severity.HIGH if ours and len(ours) >= 1 else Severity.MEDIUM if len(m) > 0.5 * k else Severity.LOW
        loc = (f"p.{t.page + 1} " if t.page >= 0 else "") + t.label
        res.findings.append(Finding(
            "trace.numbers", sev, f"{t.label or '表格'} 有 {len(m)}/{k} 个数字在归档日志中找不到" + (f"（其中 {len(ours)} 个属于本文方法/加粗）" if ours else ""),
            "\n".join(f"{lab or '(无行名)'} / {col[-40:] or '?'}: {txt}" for lab, col, txt, _ in show[:15]), location=loc,
            benign="基线数字引自他人论文（请在表中加引用）；数字由多个日志求均值得到（请归档汇总脚本的输出）。",
            action="为每个数字补充来源：日志文件路径 + 行，或汇总脚本；引用他文的数字标注出处。", confidence=0.7, key=f"{t.label}"))


@check("trace.log_quality", "日志是否像真实运行产物", required=False)
def log_quality(prj: Project, res: CheckResult):
    if not prj.logs:
        raise Skip("未提供评测原始日志（logs:）")
    n = nots = 0
    ts = re.compile(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d|\d\d:\d\d:\d\d|\"(timestamp|_timestamp|time|date|created)\"")
    files = [f for r in prj.logs for f in walk_files(r, {".log", ".out", ".err", ".txt", ".jsonl", ".json"}, 300 * 1024 * 1024)]
    empt = []
    for f in files[:500]:
        n += 1
        head = f.read_bytes()[:200000].decode("utf-8", "replace")
        if not ts.search(head):
            nots += 1
        if f.stat().st_size < 50:
            empt.append(f.name)
    res.stats.update(files=n, without_timestamp=nots)
    if n and nots == n:
        res.findings.append(Finding(
            "trace.log_quality", Severity.MEDIUM, "所有日志都没有时间戳，难以证明是运行时产生的", f"共 {n} 个文件，例：{', '.join(f.name for f in files[:5])}",
            location="logs/", benign="日志格式未配置时间戳。", action="补充带时间戳的原始日志、wandb/tensorboard 记录或调度系统作业号。", confidence=0.6, key="ts"))
    if empt:
        res.findings.append(Finding("trace.log_quality", Severity.LOW, f"{len(empt)} 个日志几乎为空", ", ".join(empt[:10]), location="logs/",
                                    benign="", action="确认归档完整。", confidence=0.7, key="empty"))


@check("trace.source_match", "LaTeX 源码 ↔ 投稿 PDF")
def source_match(prj: Project, res: CheckResult):
    """表格与引用优先从源码解析，所以必须先确认源码就是这份 PDF 的源码。"""
    if not prj.paper.tex:
        res.note = "没有提供 LaTeX 源码，各项检查直接读 PDF。"
        return
    if not prj.paper.tex_files:
        raise Skip("tex: 目录中没有 .tex 文件")
    T = pdf_not_in_tex(prj)
    res.stats.update(pdf_tables=len(T), numbers=sum(n for *_, n in T), missing=sum(len(m) for _, m, _ in T))
    for t, m, n in T:
        if not m:
            continue
        res.findings.append(Finding(
            "trace.source_match", Severity.HIGH if len(m) >= 3 and len(m) > 0.1 * n else Severity.LOW, f"PDF 的 {t.label} 有 {len(m)}/{n} 个数字在 LaTeX 源码中不存在",
            "\n".join(f"{a or '(无行名)'} / {b[-40:] or '?'}: {x}" for a, b, x in m[:15]), location=f"p.{t.page + 1} {t.label}",
            benign="源码不是最新版本；数字由宏计算得到；PDF 抽取时把相邻内容粘在了一起。", action="重新编译 PDF，保证提交的 PDF 与源码一致。", confidence=0.75, key=f"num|{t.label}"))
    if prj.paper.bib_files:
        from .citations import get_refs
        R = get_refs(prj)[0]
        ex = [r for r in R if r.pdf_only]
        if ex:
            res.findings.append(Finding(
                "trace.source_match", Severity.HIGH if len(ex) > 0.3 * len(R) else Severity.LOW, f"PDF 里有 {len(ex)} 条参考文献与 .bib 对不上", "\n".join(r.raw[:160] for r in ex[:10]), location="参考文献",
                benign="PDF 抽取断行造成的不匹配；.bib 不是最新版本。", action="重新编译 PDF；这些条目已按 PDF 中的文字单独核验。", confidence=0.6, key="refs"))


@check("trace.archive", "原始数据只读归档", required=False)
def archive(prj: Project, res: CheckResult):
    import json
    import os

    from ..context import sha256_file
    from ..store import Ledger, rel_key
    if not (prj.data or prj.logs):
        raise Skip("未提供源数据/日志")
    mf = prj.workdir / "archive_manifest.json"
    ev = Ledger(prj).state()["archives"]
    if not mf.exists():
        res.findings.append(Finding("trace.archive", Severity.HIGH if ev else Severity.MEDIUM, "归档清单被删除" if ev else "原始数据/日志还没有归档清单", "缺少 .preflight/archive_manifest.json",
                                    location="data/, logs/", benign="已在别处归档（请在自查清单 A1 填写位置）。", action="运行 preflight archive --readonly 生成 SHA256 清单并去掉写权限。",
                                    confidence=0.9, key="nomanifest"))
        return
    m = json.loads(mf.read_text(encoding="utf-8"))
    if not ev or ev[-1]["manifest"] != sha256_file(mf):
        res.findings.append(Finding("trace.archive", Severity.HIGH, "归档清单与台账登记的不一致", "archive_manifest.json 不是由最近一次 preflight archive 生成的内容", location="归档清单",
                                    benign="从旧版本升级，清单尚未登记。", action="说明原因后重新运行 preflight archive。", confidence=0.95, key="manifest"))
    base = prj.workdir.resolve().parent
    gone, chg, wr = [], [], []
    for k, i in m["files"].items():
        f = os.path.join(base, k)
        if not os.path.exists(f):
            gone.append(k)
        elif os.path.getsize(f) != i["size"] or sha256_file(f) != i["sha256"]:
            chg.append(k)
        elif os.stat(f).st_mode & 0o222:
            wr.append(k)
    new = [k for r in list(prj.data) + list(prj.logs) for f in walk_files(r) if (k := rel_key(prj, f)) not in m["files"]]
    res.stats.update(files=len(m["files"]), changed=len(chg), missing=len(gone), writable=len(wr), unlisted=len(new))
    hist = [f"{e['ts'][:16]} 重新归档：改动 {x}" for e in ev for x in e["changed"]] + [f"{e['ts'][:16]} 重新归档：移除 {x}" for e in ev for x in e["removed"]]
    if hist:
        res.findings.append(Finding("trace.archive", Severity.HIGH, f"重新归档时有 {len(hist)} 个原始文件与上一版不同", "\n".join(hist[:15]), location="归档清单",
                                    benign="重新跑了实验并覆盖了旧日志。", action="说明每个文件为什么变化；旧版本应另存而不是覆盖。", confidence=0.95, key="history"))
    if chg or gone:
        res.findings.append(Finding("trace.archive", Severity.HIGH, f"归档后有 {len(chg)} 个文件被改动、{len(gone)} 个丢失", "\n".join((chg + gone)[:15]), location="归档清单",
                                    benign="重新跑了实验并更新日志。", action="说明改动原因；恢复原始文件，或把新结果作为新版本归档。", confidence=0.95, key="changed"))
    if wr:
        res.findings.append(Finding("trace.archive", Severity.LOW, f"{len(wr)} 个归档文件仍可写", "\n".join(wr[:8]), location="归档清单", benign="", action="preflight archive --readonly",
                                    confidence=0.9, key="writable"))
    if new:
        res.findings.append(Finding("trace.archive", Severity.LOW, f"{len(new)} 个数据/日志文件不在归档清单中", "\n".join(new[:8]), location="归档清单", benign="新增实验。",
                                    action="重新生成清单。", confidence=0.9, key="unlisted"))
