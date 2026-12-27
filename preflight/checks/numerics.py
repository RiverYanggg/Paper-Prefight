"""表格与统计一致性：均值重算、概率和、重复/平移行、加粗、p 值重算、GRIM、摘要数字溯源。"""
from __future__ import annotations

import itertools
import math
import re

import numpy as np
from scipy import stats

from ..context import Project
from ..models import CheckResult, Finding, Severity
from ..registry import check
from ..tables import Cell, Table, all_tables

AVG = re.compile(r"(?i)(^|[\s(])(avg|average|averaged|mean|macro[- ]?avg|平均|均值)\.?($|[\s)↑↓])")
OURS = re.compile(r"(?i)\bours?\b|\(ours\)|本文")


def _loc(t: Table) -> str:
    return (f"p.{t.page + 1} " if t.page >= 0 else "") + (t.label or "表格")


def _row(cells) -> str:
    return " | ".join(c.text if c else "" for c in cells)


def _vals(cells, cols):
    out = []
    for j in cols:
        c = cells[j] if j < len(cells) else None
        if c is None or not c.is_num:
            return None
        out.append(c)
    return out


def _mean_ok(cs: list[Cell], avg: Cell) -> tuple[bool, float]:
    m = float(np.mean([c.val for c in cs]))
    tol = 0.5 * 10 ** -avg.dec + 0.5 * 10 ** -min(max(c.dec for c in cs), 6) + 1e-9
    return abs(m - avg.val) <= tol, m


def _spans(t: Table, J: int, avgcols: list[int]):
    """候选求均值的列集合：左侧连续、右侧连续；优先"自然组"（到上一个均值列为止）。"""
    prev = max([j for j in avgcols if j < J], default=-1)
    nxt = min([j for j in avgcols if j > J], default=t.ncol)
    left = [tuple(range(a, J)) for a in range(prev + 1, J - 1)]
    right = [tuple(range(J + 1, b)) for b in range(nxt, J + 2, -1)]
    allc = tuple(j for j in range(t.ncol) if j not in avgcols)
    seen, out = set(), []
    for s in left + right + [allc] + [tuple(j for j in allc if j < J)]:
        if len(s) >= 2 and s not in seen:
            seen.add(s)
            out.append(s)
    return out


@check("numeric.table_mean", "表格均值重算")
def table_mean(prj: Project, res: CheckResult):
    T = all_tables(prj)
    res.stats["tables"] = len(T)
    res.stats["avg_columns_checked"] = 0
    if not T:
        res.note = "未能抽取到表格；建议提供 LaTeX 源码（tex:）以便精确解析。"
        return
    done = set()
    for t in T:
        avgcols = [j for j in range(t.ncol) if any(AVG.search(h) for h in t.header[j][-2:])] if t.header else []
        for J in avgcols:
            _check_mean_axis(t, J, avgcols, t.rows, t.colname, res, done, "行")
        # 均值行：转置后同样处理
        ar = [i for i, (lab, _) in enumerate(t.rows) if AVG.search(lab) and len(lab) < 30]
        if ar and len(t.rows) >= 3 and t.ncol >= 2:
            tr = Table(t.page, t.label, [[lab] for lab, _ in t.rows], source=t.source)
            for j in range(t.ncol):
                tr.rows.append((t.colname(j), [r[1][j] if j < len(r[1]) else None for r in t.rows]))
            for J in ar:
                _check_mean_axis(tr, J, ar, tr.rows, tr.colname, res, done, "列")


def _check_mean_axis(t, J, avgcols, rows, name, res, done, axis):
    usable = []
    best = None
    for span in _spans(t, J, avgcols):
        ok, bad, seen = [], [], 0
        for i, (lab, cells) in enumerate(rows):
            cs = _vals(cells, span)
            a = cells[J] if J < len(cells) else None
            if cs is None or a is None or not a.is_num:
                continue
            seen += 1
            good, m = _mean_ok(cs, a)
            (ok if good else bad).append((i, lab, m, a, cs))
        if seen >= 2:
            usable.append((span, ok, bad))
            sc = (len(ok) / seen, len(ok), len(span))
            if best is None or sc > best[0]:
                best = (sc, span, ok, bad)
    if not best:
        return
    res.stats["avg_columns_checked"] += 1
    (frac, nok, _), span, ok, bad = best
    # 最佳拟合恰好比"自然组"少一列：均值漏算了该列
    left = usable[0][0]
    if len(left) - len(span) == 1 and set(span) < set(left) and nok >= 3 and frac >= 0.6 and not usable[0][1]:
        q = (set(left) - set(span)).pop()
        V = np.array([[c.val for c in _vals(cells, left)] for _, cells in rows if _vals(cells, left)])
        qi = left.index(q)
        oth = np.delete(V, qi, axis=1)
        comparable = 0.4 * oth.min() <= np.median(V[:, qi]) <= 1.6 * oth.max() and V[:, qi].std() > 0
        if comparable and not re.search(r"(?i)param|size|epoch|step|year|flops|#|shot|seed|time|layer|dim|token|cost|clean|origin|source|^id$|\bid\b|min|max|base", name(q)):
            df = [_vals(c, [J])[0].val - float(np.mean([x.val for x in _vals(c, left)])) for _, c in rows
                  if _vals(c, left) and _vals(c, [J])]
            res.findings.append(Finding(
                "numeric.table_mean", Severity.MEDIUM, f"{t.label or '表格'} 的均值列漏算了“{name(q)[-24:] or f'第{q + 1}列'}”",
                f"{nok}/{nok + len(bad)} {axis}的均值恰等于去掉该列后的结果；与同组完整均值相差 {min(df):+.2f} ~ {max(df):+.2f}。",
                location=_loc(t), benign="有意排除该列但未在表题说明。",
                action="修正均值，或在表题明确说明哪些列参与平均。", confidence=0.75, key=f"{t.label}|{name(J)}|omit"))
            return
    if any(re.search(r"(?i)\b(min|max|minimum|maximum|std|sd)\b", name(j)) for j in span):
        return
    cols = "、".join(name(j)[-24:] or f"第{j + 1}列" for j in span)
    # 与自然组不同的列集合需要更强的证据（避免多组候选里碰巧拟合）
    natural = set(span) in (set(left), set(usable[-1][0]))
    if nok >= (2 if natural else 4) and frac >= (0.5 if natural else 0.75) and bad:
        rowsout, worst, ours = [], 0.0, False
        for i, lab, m, a, cs in bad:
            d = a.val - m
            # 只差一个末位单位：四舍五入/先平均后舍入，忽略
            if abs(d) <= 1.6 * 10 ** -a.dec + 1e-9:
                continue
            k = (t.page, a.val, tuple(c.val for c in cs))
            if k in done:
                continue
            done.add(k)
            worst = max(worst, abs(d) / max(abs(m), 1e-9))
            isours = bool(OURS.search(lab)) or a.bold or i >= len(rows) - 2
            ours |= isours and abs(d) > 0.5 * 10 ** -a.dec
            omit = [name(span[q])[-24:] or f"第{span[q] + 1}列" for q in range(len(cs))
                    if len(cs) > 2 and _mean_ok(cs[:q] + cs[q + 1:], a)[0]]
            rowsout.append(f"{lab.strip() or f'第{i + 1}{axis}'}: 单元格 [{', '.join(c.text for c in cs)}] 的均值为 {m:.4g}，"
                           f"表中印的是 {a.text}（{d:+.3g}）" + (f"；恰等于去掉“{omit[0]}”后的均值" if len(omit) == 1 else ""))
        if not rowsout:
            return
        sev = Severity.HIGH if (frac >= 0.6 or ours) and worst > 0.004 else Severity.MEDIUM
        res.findings.append(Finding(
            "numeric.table_mean", sev, f"{t.label or '表格'} 有 {len(rowsout)} {axis}的均值与单元格不符"
            + ("（涉及加粗/本文方法行）" if ours else ""),
            f"同一均值列 {nok}/{nok + len(bad)} {axis}可由 [{cols}] 精确重算，以下不能：\n" + "\n".join(rowsout[:15]),
            location=_loc(t), benign="该行引自他文且原文用加权平均；录入时错位；多种子结果先平均后舍入。",
            action="用脚本从原始结果重新生成该列，并检查依赖该均值的结论（排名、提升幅度）是否仍成立。",
            confidence=0.9 if frac >= 0.75 else 0.7, data={"rows": rowsout}, key=f"{t.label}|{name(J)}|{axis}"))
        return
    # 所有行都不符合任何自然均值，但"去掉某一列"后几乎全部符合 → 漏算一列
    if nok <= 1:
        for span, _, _ in usable:
            if len(span) < 3:
                continue
            for q in span:
                if re.search(r"(?i)clean|origin|source|\bid\b|base|param", name(q)):
                    continue
                sub = tuple(j for j in span if j != q)
                if sub[0] != span[0] and len(sub) >= 2 and any(sub == s for s, _, _ in usable):
                    continue
                hit = tot = 0
                diffs = []
                for lab, cells in rows:
                    cs, a = _vals(cells, sub), cells[J] if J < len(cells) else None
                    full = _vals(cells, span)
                    if not cs or not full or not a or not a.is_num:
                        continue
                    tot += 1
                    good, _ = _mean_ok(cs, a)
                    hit += good
                    diffs.append(a.val - float(np.mean([c.val for c in full])))
                if tot >= 3 and hit >= 0.8 * tot:
                    k = (t.page, t.label, J, "omit")
                    if k in done:
                        return
                    done.add(k)
                    res.findings.append(Finding(
                        "numeric.table_mean", Severity.MEDIUM, f"{t.label or '表格'} 的均值列漏算了“{name(q)[-24:]}”",
                        f"{hit}/{tot} {axis}的均值恰等于去掉该列后的结果；与完整均值相差 {min(diffs):+.2f} ~ {max(diffs):+.2f}。",
                        location=_loc(t), benign="有意排除该列但未在表题说明。",
                        action="修正均值，或在表题明确说明哪些列参与平均。", confidence=0.9, key=f"{t.label}|{name(J)}|omit"))
                    return


@check("numeric.partition_sum", "比例/概率之和")
def partition_sum(prj: Project, res: CheckResult):
    for t in all_tables(prj):
        n = 0
        for a in range(t.ncol):
            for b in range(a + 3, min(t.ncol, a + 8) + 1):
                good, bad, target = [], [], None
                sums = []
                for lab, cells in t.rows:
                    cs = _vals(cells, range(a, b))
                    if cs and all(c.val >= 0 for c in cs) and max(c.dec for c in cs) > 0:
                        sums.append((lab, cs, sum(c.val for c in cs)))
                if len(sums) < 5:
                    continue
                for T0 in (1.0, 100.0):
                    ok = [s for s in sums if abs(s[2] - T0) <= 0.5 * 10 ** -max(c.dec for c in s[1]) * len(s[1]) + 1e-9]
                    if len(ok) >= 0.7 * len(sums) and len(ok) >= 4:
                        target, good, bad = T0, ok, [s for s in sums if s not in ok]
                if target and bad and not n:
                    n += 1
                    res.findings.append(Finding(
                        "numeric.partition_sum", Severity.MEDIUM, f"{t.label or '表格'} 有 {len(bad)} 行的比例之和不等于 {target:g}",
                        f"{len(good)}/{len(sums)} 行之和为 {target:g}，例外：\n" + "\n".join(
                            f"{lab or '(无行名)'}: {' + '.join(c.text for c in cs)} = {s:.4g}" for lab, cs, s in bad[:8]),
                        location=_loc(t), benign="录入笔误或类别不互斥。", action="对照原始统计重新填写。", confidence=0.85,
                        key=f"{t.label}|{a}-{b}"))


def _rows_flat(T):
    for ti, t in enumerate(T):
        for ri, (lab, cells) in enumerate(t.rows):
            v = [(j, c) for j, c in enumerate(cells) if c and c.is_num]
            if len(v) >= 4:
                yield ti, t, ri, lab, v


def _informative(cs) -> int:
    """有区分度的单元格数量：带小数、互不相同、不是 0/100。"""
    return len({c.val for c in cs if c.dec >= 1 and c.val not in (0, 100, 1)})


@check("numeric.row_reuse", "重复行 / 固定偏移行 / 只改均值不改方差")
def row_reuse(prj: Project, res: CheckResult):
    T = all_tables(prj)
    R = list(_rows_flat(T))[:600]
    res.stats["rows"] = len(R)
    ntest = max(1, len(R) * (len(R) - 1) / 2)
    out: dict[tuple, list] = {}
    for A, B in itertools.combinations(R, 2):
        ta, tb = A[1], B[1]
        same = A[0] == B[0]
        if not same and ta.page == tb.page and ta.label == tb.label:
            continue                       # 同一张表的重复抽取
        a, b = [c for _, c in A[4]], [c for _, c in B[4]]
        la, lb = _norm(A[3]), _norm(B[3])
        if len(a) != len(b) or len(a) < 5:
            continue
        va, vb = np.array([c.val for c in a]), np.array([c.val for c in b])
        d = va - vb
        if np.all(d == 0):
            if _informative(a) < 5:
                continue
            if same and (not la or not lb):
                continue                   # 分组表里重复列出的基线行 / 行名缺失
            if not same and (la == lb or not la or not lb or la in lb or lb in la):
                continue                   # 同一方法在两张表重复列出，属正常；行名缺失时无法判断
            out.setdefault((A[0], B[0], "same"), []).append((A, B, None))
            continue
        # 均值不同但全部 ± 相同
        ea, eb = [c.err for c in a if c.err is not None], [c.err for c in b if c.err is not None]
        if len(ea) == len(eb) >= 4 and ea == eb and len(set(ea) - {0.0}) >= 4 and la != lb:
            out.setdefault((A[0], B[0], "std"), []).append((A, B, None))
            continue
        # 逐格差为整数（末位小数全同）
        dec = [min(x.dec, y.dec) for x, y in zip(a, b)]
        use = [i for i in range(len(a)) if dec[i] >= 1 and a[i].val not in (0, 100)
               and a[i].text[:1] not in "+-−–" and b[i].text[:1] not in "+-−–" and (a[i].val % 1 or b[i].val % 1)]      # 两格都是 .0 说明不了什么
        if len(use) < 6 or _informative([a[i] for i in use]) < 5:
            continue
        # 小数部分本身要有区分度（全是 .0 / .5 的表没有意义）
        if len({round(abs(a[i].val) % 1, 6) for i in use}) < 4 or np.all(d[use] == 0):
            continue
        k = sum(abs(d[i] - round(d[i])) < 1e-6 for i in use)
        nz = sum(abs(d[i]) > 0.5 for i in use)
        p = float(stats.binom.sf(k - 1, len(use), 0.1)) * ntest
        const = np.ptp(np.round(d[use], 6)) < 1e-6
        if const or (p < 1e-3 and nz >= 3 and k >= 0.8 * len(use)):
            out.setdefault((A[0], B[0], "offset"), []).append((A, B, p))
    # 同一行在 ≥3 张表里出现：共用基线，合并成一条提示
    shared: dict[tuple, set] = {}
    for (i, j, kind), L in list(out.items()):
        if kind == "same" and i != j:
            for A, B, _ in L:
                shared.setdefault(tuple(c.val for _, c in A[4]), set()).update({(i, A[3]), (j, B[3])})
    common = {k: v for k, v in shared.items() if len({x[0] for x in v}) >= 3}
    for key in [k for k in out if k[2] == "same" and k[0] != k[1]]:
        out[key] = [x for x in out[key] if tuple(c.val for _, c in x[0][4]) not in common]
        if not out[key]:
            del out[key]
    for k, v in common.items():
        res.findings.append(Finding(
            "numeric.row_reuse", Severity.INFO, f"同一结果行出现在 {len({x[0] for x in v})} 张表中（疑为共用基线）",
            f"数值 {' | '.join(f'{x:g}' for x in k[:10])}；行名：" + "、".join(sorted({x[1] or '(无)' for x in v}))[:300],
            location="、".join(sorted({_loc(T[x[0]]) for x in v}))[:200], benign="多个消融表共用同一基线。",
            action="确认各表注明了该行是共用基线。", confidence=0.6, key="common|" + "|".join(f"{x:g}" for x in k[:6])))
    for (i, j, kind), L in sorted(out.items()):
        ta, tb = T[i], T[j]
        where = _loc(ta) if i == j else f"{_loc(ta)} 与 {_loc(tb)}"
        lines = []
        for A, B, _ in L[:6]:
            lines.append(f"「{A[3] or f'第{A[2] + 1}行'}」 {_row([c for _, c in A[4]])}\n「{B[3] or f'第{B[2] + 1}行'}」 {_row([c for _, c in B[4]])}")
        if kind == "same":
            L_ = [x for x in L if not all(re.search(r"(?i)\bours\b|\bfull\b|default|\bbase\)", y[3] or "") for y in x[:2])]      # 完整模型/默认配置在消融表里重复列出
            sev, title = (Severity.LOW if not L_ else Severity.HIGH if i == j and len(L_) <= 3 else Severity.MEDIUM), f"不同名称的 {len(L)} 对结果行数值完全相同"
            ben = "同一配置在消融表里换了名字（例如“完整模型”=“w/ all”），或基线沿用同一次运行。需在正文注明。"
        elif kind == "std":
            sev, title = Severity.HIGH, f"{len(L)} 对行均值不同但标准差逐格相同"
            ben = "极少有自然解释；常见于复制行后只改了均值。"
        else:
            cst = all(np.ptp([round(x[1].val - y[1].val, 6) for x, y in zip(A[4], B[4]) if min(x[1].dec, y[1].dec) >= 1]) < 1e-6 for A, B, _ in L)
            sev, title = Severity.HIGH, f"{len(L)} 对行之间逐格相差" + ("同一个常数" if cst else "整数（小数位相同）")
            ben = "两行本来就是由同一数据加减常数得到（例如归一化分数），需在正文说明。"
        res.findings.append(Finding("numeric.row_reuse", sev, title, "\n---\n".join(lines), location=where, benign=ben,
                                    action="逐行给出对应的原始日志，确认是独立运行；复用请注明。", confidence=0.85,
                                    data={"pairs": len(L), "kind": kind}, key=f"{ta.label}|{tb.label}|{kind}"))
    # 跨表短序列抄写：≥3 个连续且有效位数≥4 的数值在不同表、不同行名下重复
    seqs: dict[tuple, list] = {}
    for ti, t, ri, lab, v in R:
        cs = [c for _, c in v]
        for q in range(len(cs) - 2):
            tri = cs[q:q + 3]
            if all(c.dec >= 3 and abs(c.val) >= 0.1 for c in tri) and len({c.val for c in tri}) == 3:
                seqs.setdefault(tuple(c.val for c in tri), []).append((ti, ri, lab))
    hits: dict[tuple, list] = {}
    for tri, occ in seqs.items():
        tt = sorted({o[0] for o in occ})
        if len(tt) >= 2 and T[tt[0]].label != T[tt[1]].label and T[tt[0]].page >= 0:
            labs = {_norm(o[2]) for o in occ}
            if len(labs) >= 2 or labs == {""} or T[tt[0]].caption[:60] != T[tt[1]].caption[:60]:
                if (tt[0], tt[1], "same") not in out and not (len(labs) == 1 and labs != {""}):
                    hits.setdefault((tt[0], tt[1]), []).append(tri)
    for (i, j), tri in hits.items():
        res.findings.append(Finding(
            "numeric.row_reuse", Severity.MEDIUM, "两张不同的表出现相同的多位小数序列",
            "；".join(", ".join(f"{x:g}" for x in t) for t in tri[:5]), location=f"{_loc(T[i])} 与 {_loc(T[j])}",
            benign="两张表报告同一实验的同一指标。", action="核对两表题注描述的实验是否相同；若不同，检查是否误贴。",
            confidence=0.7, key=f"{T[i].label}|{T[j].label}|seq"))


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9一-鿿]+", "", s.lower())


@check("numeric.bold_best", "加粗与最优值一致性", required=False)
def bold_best(prj: Project, res: CheckResult):
    bad = []
    for t in all_tables(prj):
        cols = []
        for j in range(t.ncol):
            c = [(lab, r[j]) for lab, r in t.rows if j < len(r) and r[j] and r[j].is_num]
            b = [x for x in c if x[1].bold]
            if len(c) >= 4 and len(b) == 1:
                cols.append((j, c, b[0]))
        if len(cols) < 3:
            continue
        # 该表整体确实遵循"加粗=极值"
        ok = [abs(b[1].val - max(x[1].val for x in c)) < 1e-9 or abs(b[1].val - min(x[1].val for x in c)) < 1e-9
              for _, c, b in cols]
        if np.mean(ok) < 0.7:
            continue
        for (j, c, b), good in zip(cols, ok):
            if not good:
                hi = max(c, key=lambda x: x[1].val)
                lo = min(c, key=lambda x: x[1].val)
                bad.append((t, f"{_loc(t)} 列“{t.colname(j)[-30:]}”: 加粗 {b[0]}={b[1].text}，但最大为 {hi[0]}={hi[1].text}、最小为 {lo[0]}={lo[1].text}"))
    if bad:
        res.findings.append(Finding("numeric.bold_best", Severity.LOW, f"{len(bad)} 处加粗的不是最优值",
                                    "\n".join(b for _, b in bad[:12]), location=_loc(bad[0][0]),
                                    benign="加粗表示组内最优、显著性或本文方法。", action="核对加粗规则并在表题说明。", confidence=0.6,
                                    key="bold"))


# ------------------------------------------------------------------ 统计量
def recompute_p(kind: str, v: list[float]) -> float | None:
    if kind == "t":
        return 2 * stats.t.sf(abs(v[1]), v[0])
    if kind == "F":
        return float(stats.f.sf(v[2], v[0], v[1]))
    if kind == "chi2":
        return float(stats.chi2.sf(v[1], v[0]))
    if kind == "r":
        r, df = v[1], v[0]
        if abs(r) >= 1:
            return None
        return 2 * stats.t.sf(abs(r) * math.sqrt(df / (1 - r * r)), df)
    if kind == "z":
        return 2 * stats.norm.sf(abs(v[0]))
    return None


N = r"([−-]?\d*\.?\d+)"
P = r"\s*[,;，]?\s*(?:[^.;]{0,40}?[,;，]\s*)?[pP]\s*(=|<|>|≤|≥)\s*(\d*\.\d+(?:\s*[×x]\s*10\s*[−-]\s*\d+)?|\d+e[−-]\d+)"
STAT = [("t", re.compile(rf"\bt\s*\(\s*{N}\s*\)\s*=\s*{N}{P}")),
        ("F", re.compile(rf"\bF\s*\(\s*{N}\s*,\s*{N}\s*\)\s*=\s*{N}{P}")),
        ("chi2", re.compile(rf"(?:χ2|χ²|χ\s*2|chi2)\s*\(\s*{N}\s*(?:,\s*[Nn]\s*=\s*\d+)?\s*\)\s*=\s*{N}{P}")),
        ("r", re.compile(rf"\br\s*\(\s*{N}\s*\)\s*=\s*{N}{P}")),
        ("z", re.compile(rf"\b[zZ]\s*=\s*{N}{P}"))]


def _f(s: str) -> float:
    s = s.replace("−", "-").replace(" ", "")
    m = re.match(r"([\d.]+)[×x]10-(\d+)", s)
    return float(m.group(1)) * 10 ** -int(m.group(2)) if m else float(s)


@check("numeric.stat_recheck", "p 值重算与 GRIM", required=False)
def stat_recheck(prj: Project, res: CheckResult):
    txt = prj.paper.flat_text
    n, bad = 0, []
    for kind, pat in STAT:
        for m in pat.finditer(txt):
            g = m.groups()
            try:
                vals, op, p = [_f(x) for x in g[:-2]], g[-2], _f(g[-1])
            except ValueError:
                continue
            q = recompute_p(kind, vals)
            if q is None or not np.isfinite(q):
                continue
            n += 1
            dec = len(g[-1].split(".")[-1]) if "." in g[-1] and "×" not in g[-1] else 3
            # 统计量自身的舍入误差
            sdec = len(g[-3].split(".")[-1]) if "." in g[-3] else 0
            lo = recompute_p(kind, vals[:-1] + [abs(vals[-1]) + 0.5 * 10 ** -sdec])
            hi = recompute_p(kind, vals[:-1] + [max(abs(vals[-1]) - 0.5 * 10 ** -sdec, 0)])
            lo, hi = (lo if lo is not None else q) - 0.5 * 10 ** -dec, (hi if hi is not None else q) + 0.5 * 10 ** -dec
            ok = {"=": lo <= p <= hi or lo <= 2 * p <= hi or lo / 2 <= p <= hi / 2, "<": lo < p, "≤": lo <= p, ">": hi > p, "≥": hi >= p}[op]
            if not ok:
                flip = (q < 0.05) != (p < 0.05 or (op in "<≤" and p <= 0.05))
                at = next((i + 1 for i, t in enumerate(prj.paper.pages) if re.sub(r"\s+", "", m.group(0)) in re.sub(r"\s+", "", t)), None)
                bad.append((flip, f"原文「{m.group(0)}」；由统计量重算 p = {q:.4g}", m.group(0)[:60], at))
    for flip in (True, False):                     # 同一篇里的同类问题合并成一条
        L = [b for b in bad if b[0] == flip]
        if L:
            pg = sorted({b[3] for b in L if b[3]})
            res.findings.append(Finding(
                "numeric.stat_recheck", Severity.HIGH if flip else Severity.MEDIUM, f"{len(L)} 处 p 值与检验统计量不符" + ("，且改变显著性结论" if flip else ""),
                "\n".join(b[1] for b in L[:12]), location=", ".join(f"p.{p}" for p in pg[:6]), benign="使用了单侧检验或多重比较校正而未说明。",
                action="重新运行统计检验并给出脚本。", confidence=0.8, key="|".join(b[2] for b in L)[:200]))
    # GRIM：整数量表/计数数据的均值粒度
    G1 = r"\b[Mm](?:ean)?\s*=\s*(?P<m>\d+\.\d{2,3})\s*[,;]\s*(?:SD|sd|s\.d\.)\s*=\s*\d*\.?\d+[^.]{0,40}?\b[nN]\s*=\s*(?P<n>\d+)\b"
    G2 = r"\b[nN]\s*=\s*(?P<n>\d+)\b[^.]{0,80}?(?:integer|Likert|rating|score|scale|questionnaire|count)[^.]{0,60}?\b[Mm](?:ean)?\s*=\s*(?P<m>\d+\.\d{2,3})"
    for m in [*re.finditer(G1, txt), *re.finditer(G2, txt)]:
        mean, k = m.group("m"), int(m.group("n"))
        dec = len(mean.split(".")[1])
        if k < 10 ** dec / 2:
            n += 1
            if not grim_ok(float(mean), k, dec):
                res.findings.append(Finding(
                    "numeric.stat_recheck", Severity.MEDIUM, "均值与样本量不相容（GRIM）",
                    f"原文「{m.group(0)}」：若原始数据为整数，n={k} 时不可能得到均值 {mean}。",
                    benign="原始数据不是整数，或有缺失值导致有效样本量不同。", action="给出该均值的原始数据与有效样本量。",
                    confidence=0.6, key=m.group(0)[:60]))
    res.stats["statistics_rechecked"] = n


def grim_ok(mean: float, n: int, dec: int, items: int = 1) -> bool:
    k = n * items
    for c in (math.floor(mean * k), math.ceil(mean * k)):
        for v in (c / k,):
            if abs(round(v + 1e-12, dec) - mean) < 10 ** -dec * 1e-3 or abs(math.floor(v * 10 ** dec + 0.5) / 10 ** dec - mean) < 1e-9 \
                    or abs(v - mean) <= 0.5 * 10 ** -dec + 1e-12:
                return True
    return False


@check("numeric.abstract_trace", "摘要/结论中的数字能否在正文找到出处")
def abstract_trace(prj: Project, res: CheckResult):
    body = prj.paper.body_text
    flat = re.sub(r"\s+", " ", re.sub(r"-\n(?=[a-z])", "", body))
    m = re.search(r"(?i)\babstract\b", flat[:6000])
    i = re.search(r"(?i)\b(1|I)\.?\s*introduction\b|\bintroduction\b", flat[(m.end() if m else 0):])
    if not i:
        res.note = "未能定位摘要与引言边界。"
        return
    st = m.end() if m else 0
    ab = flat[st:st + i.start()][:4000]
    rest = flat[st + i.end():]
    nums = {n for n in re.findall(r"(?<![\w.])\d+\.\d+(?![\w]*\.\d)", ab)}
    res.stats["abstract_numbers"] = len(nums)
    tabvals = {c.val for t in all_tables(prj) for _, r in t.rows for c in r if c and c.is_num}
    miss = []
    for s in sorted(nums):
        v = float(s)
        d = len(s.split(".")[1])
        if re.search(rf"(?<![\d.]){re.escape(s)}(?!\d)", rest):
            continue
        if any(abs(round(x, d) - v) < 1e-9 or abs(round(x * 100, d) - v) < 1e-9 for x in tabvals):
            continue
        # 差值/比值型声明
        q = ab.find(s)
        ctx = ab[max(0, q - 80):q + 40]
        near = ab[max(0, q - 45):q] + " " + ab[q + len(s):q + 30]
        if len(re.findall(r"[A-Za-z]{2,}", near)) < 6 or re.search(r"(?i)doi|arxiv|isbn|license|version|https?:|v\d", ctx):
            continue                       # 首页插图里的数字、版权信息
        miss.append((s, ctx))
    # 可能由两个表值相减/相除得到，交给 LLM / 人工；这里只提示
    if miss:
        res.findings.append(Finding(
            "numeric.abstract_trace", Severity.MEDIUM if len(miss) >= 2 else Severity.LOW,
            f"摘要中有 {len(miss)} 个数字在正文和表格里找不到",
            "\n".join(f"{s}  ← …{c}…" for s, c in miss[:10]), location="摘要",
            benign="该数字是由表中两值计算得到的提升幅度，或以图片形式出现在正文。",
            action="在正文给出该数字的计算方式和对应表格位置。", confidence=0.6, key="abstract"))
