"""图中曲线 / 散点取证：伪随机数指纹、共享噪声、克隆曲线、键盘连号。"""
from __future__ import annotations

import itertools
import math

import numpy as np
from scipy import stats

from .. import prng
from ..context import Project
from ..figvec import PageVec, Series, calibrate_y, extract_page, regularize
from ..models import CheckResult, Finding, Severity
from ..registry import Skip, check

BENIGN_RNG = ("该图可能确为示意图或公开声明的仿真数据；也可能是绘图脚本里的占位数据忘了替换；"
              "若噪声是人为抖动（jitter），应只影响不承载信息的坐标轴。")
ILLUSTRATIVE = ("illustrat", "schematic", "simulat", "synthetic", "toy ", "conceptual", "示意", "仿真", "模拟")


def page_vectors(prj: Project) -> list[PageVec]:
    cache = prj.__dict__.get("_vec")
    if cache is None:
        cache = [extract_page(pg, i) for i, pg in enumerate(prj.paper.doc)]
        prj.__dict__["_vec"] = cache
    return cache


def _caption_text(prj: Project, s: Series) -> str:
    cap = prj.paper.nearest_caption(s.page, s.bbox)
    for c in prj.paper.captions():
        if c["page"] == s.page and f"{c['kind']} {c['num']}" == cap:
            return c["text"]
    return ""


def _curve_y(s: Series):
    reg = regularize(s)
    if reg:
        return reg[1]
    return s.pts[:, 1]


def series_templates(vecs: list[PageVec], cap_lines=260, cap_scatter=120):
    """为搜索准备模板。返回 (templates, 覆盖说明)。"""
    T, lines, scats = [], [], []
    for v in vecs:
        lines += v.lines
        scats += v.scatters
    seen = set()
    nl = ns = 0
    # 噪声多的曲线优先
    for s in sorted(lines, key=lambda s: -min(s.n, 300)):
        y = _curve_y(s)
        h = (len(y), round(float(np.std(prng.d2(y))), 6))
        if h in seen or len(y) < 16:
            continue
        seen.add(h)
        tt = prng.hp_templates(y, ("line", s.page, s.order))
        if tt:
            nl += 1
            if nl <= cap_lines:
                T += tt
    for s in sorted(scats, key=lambda s: -min(s.n, 300)):
        ref = ("scatter", s.page, s.order)
        x, y = s.pts[:, 0], s.pts[:, 1]
        # 等间距 x 的 marker 其实是带点折线
        if np.all(np.diff(x) > 0) and np.std(np.diff(x)) < 0.02 * np.mean(np.diff(x)):
            tt = prng.hp_templates(y, ref)
        else:
            tt = prng.raw_templates(x, ref, label="x:") + prng.raw_templates(y, ref, label="y:")
            if len(x) >= 12 and np.std(x) > 0:
                tt += prng.raw_templates(y - np.polyval(np.polyfit(x, y, 1), x), ref, label="y|x:")
        if tt:
            ns += 1
            if ns <= cap_scatter:
                T += tt
    # 同一面板里连续绘制的多条等长线（多随机种子）：减去各步均值后按绘制顺序拼接，
    # 可抓"均值线 + 一块 randn(seeds, steps)"再中心化的写法。单条太短、单独检验没有功效时尤其有用。
    nb = 0
    for v in vecs:
        L = sorted(v.lines, key=lambda s: s.order)
        i = 0
        while i < len(L):
            j = i + 1
            while (j < len(L) and L[j].n == L[i].n and _same_color(L[j].color, L[i].color)
                   and abs(L[j].width - L[i].width) < 1e-3 and np.allclose(L[j].pts[:, 0], L[i].pts[:, 0], atol=1e-2)):
                j += 1
            k, n = j - i, L[i].n
            if 3 <= k <= 40 and 8 <= n <= 400:
                M = np.stack([s.pts[:, 1] for s in L[i:j]])
                R = M - M.mean(0)
                if R.std() > 1e-3:
                    nb += 1
                    ref = ("line", v.page, L[i].order)
                    T += prng.raw_templates(R.reshape(-1), ref, label=f"stack{k}:")
                    T += prng.raw_templates(R.T.reshape(-1), ref, label=f"stackT{k}:")
                    # 每条线再各自平滑过的情形：在差分空间比较，拼接处置零
                    t = prng.d2(R.reshape(-1)[:n * max(3, min(k, 256 // n))])
                    for b in range(n, len(t) + 2, n):
                        t[b - 2:b] = 0
                    T.append(prng.Template(ref, t - t.mean(), 0, "hp", label=f"stack{k}:d2"))
            i = j
    return T, {"curves": nl, "seed_stacks": nb, "scatter_groups": ns, "curves_checked": min(nl, cap_lines),
               "scatter_checked": min(ns, cap_scatter)}


@check("randomness.prng_figure", "图中曲线/散点的伪随机数指纹")
def prng_figure(prj: Project, res: CheckResult):
    vecs = page_vectors(prj)
    T, st = series_templates(vecs)
    res.stats.update(st)
    if not T:
        res.note = "PDF 中没有可恢复坐标的矢量曲线/散点；若图为位图，请提供作图源数据（data:）由数据检查项覆盖。"
        return
    hits = prng.search(T)
    # 第二遍：只用已命中的种子放宽阈值，把同图其余曲线找全
    if hits:
        seeds = sorted({h.seed for h in hits})
        near = sorted({s + d for s in seeds for d in range(-3, 7) if s + d >= 0})
        have = {h.ref for h in hits}
        rest = [t for t in T if t.ref not in have]
        banks = [b for m in sorted({t.mode for t in rest}) for b in prng.default_banks(m, 16384, seeds=near)]
        if rest:
            hits += prng.search(rest, banks=banks, length=16384)
    byref: dict[tuple, prng.Hit] = {}
    for h in hits:
        if h.ref not in byref or h.logp < byref[h.ref].logp:
            byref[h.ref] = h
    index = {(k.kind, k.page, k.order): k for v in vecs for k in v.lines + v.scatters}
    figs: dict[tuple, list] = {}
    for ref, h in byref.items():
        s = index[ref]
        figs.setdefault((s.page, prj.paper.nearest_caption(s.page, s.bbox)), []).append((s, h))
    for (page, cap), lst in sorted(figs.items()):
        lst.sort(key=lambda sh: sh[1].logp)
        s, h = lst[0]
        npts = sum(x.n for x, _ in lst)
        # 同图统计
        total = sum(1 for v in vecs if v.page == page for k in v.lines + v.scatters
                    if prj.paper.nearest_caption(page, k.bbox) == cap)
        y = _curve_y(s) if s.kind == "line" else (s.pts[:, 0] if h.label.startswith("x:") else s.pts[:, 1])
        if h.label.startswith("stack"):
            L = sorted((q for v in vecs if v.page == page for q in v.lines), key=lambda q: q.order)
            i0 = next(i for i, q in enumerate(L) if q.order == s.order)
            k = int("".join(c for c in h.label.split(":")[0] if c.isdigit()))
            M = np.stack([q.pts[:, 1] for q in L[i0:i0 + k]])
            R = M - M.mean(0)
            y = (R.T if h.label.startswith("stackT") else R).reshape(-1)
            npts += y.size - s.n
        if h.label.startswith("y|x:"):
            y = s.pts[:, 1] - np.polyval(np.polyfit(s.pts[:, 0], s.pts[:, 1], 1), s.pts[:, 0])
        ctl = prng.verify_against_wrong_seeds(y, h)
        captxt = _caption_text(prj, s)
        illus = any(w in captxt.lower() for w in ILLUSTRATIVE)
        ax = {hh.label[:2] for _, hh in lst}
        only_jitter = all(k.kind == "scatter" for k, _ in lst) and (ax == {"x:"} or ax == {"y:"} and all(hh.dist == "uniform" for _, hh in lst))
        # 仅横向抖动命中：jitter 是合法画法，降级；其余为底线问题
        sev = Severity.MEDIUM if only_jitter else Severity.HIGH if illus else Severity.BLOCKER
        seeds = sorted({(hh.gen, hh.seed) for _, hh in lst})
        ev = [f"{len(lst)}/{total} 组曲线/散点（共 {npts} 个点）与伪随机数流吻合。",
              f"最强匹配：颜色 {s.hexcolor} 的{'多种子曲线组（减去均值后）' if h.label.startswith('stack') else '曲线' if s.kind == 'line' else '散点'}，{h.n} 点窗口，"
              f"对应 {h.desc}，从第 {h.offset} 个数开始；|r| = {abs(h.r):.6f}，"
              f"校正后 p ≈ 1e{h.logp:.0f}。",
              f"对照：换 {ctl['wrong_seed_n']} 个错误种子，同位置最大 |r| = {ctl['wrong_seed_max_r']:.2f}。",
              "涉及的生成器/种子：" + "、".join(f"{g}:{k}" for g, k in seeds[:12])]
        if illus:
            ev.append("图注含有示意/仿真类措辞，已由“底线”降为“需解释”，请确认正文没有把它当作实测结果解读。")
        if only_jitter:
            ev.append(f"仅{'横' if ax == {'x:'} else '纵'}坐标命中，可能只是 strip plot 为避免重叠加的抖动；请看该坐标轴是否承载数据。")
        res.findings.append(Finding(
            "randomness.prng_figure", sev,
            f"{cap or '图'} 的数据点可由常见种子的伪随机数复现",
            "\n".join(ev), location=f"p.{page + 1} {cap}".strip(), benign=BENIGN_RNG,
            action="提供该图的作图脚本与原始日志；若为占位图，用真实数据重画并复核正文中引用该图的所有结论。",
            confidence=0.99 if h.logp < -8 else 0.9,
            repro="import numpy as np\n" + prng.code_for(h.gen, h.dist, h.seed, len(y), max(h.offset, 0), h.stride)
                  + f"\n# 作者可能的平滑: {h.filt}；对图中数列与 z 同时做二阶差分(np.diff(.,2))后求相关",
            data={"page": page + 1, "seeds": [list(x) for x in seeds], "r": h.r, "log10p": h.logp,
                  "matched_series": len(lst), "total_series": total, "matched_points": npts},
            key=f"p{page + 1}|{cap}"))


def _pair_stats(a: np.ndarray, b: np.ndarray, maxlag=3):
    """二阶差分噪声的相关，返回最优 lag 下 (|r_pearson|, spearman, lag, n, log10p)。"""
    best = None
    for lag in range(-maxlag, maxlag + 1):
        x, y = (a[lag:], b) if lag >= 0 else (a, b[-lag:])
        n = min(len(x), len(y))
        if n < 50:
            continue
        u, v = prng.d2(x[:n]), prng.d2(y[:n])
        ok = (np.abs(u) > 1e-6) | (np.abs(v) > 1e-6)
        if ok.sum() < 28 or u[ok].std() < 1e-9 or v[ok].std() < 1e-9:
            continue
        # 缩尾，避免一两个尖峰（学习率切换、0→1 跳变）独自撑起相关
        cu, cv = (np.clip(z[ok], *(np.median(z[ok]) + np.array([-1, 1]) * 5 * stats.median_abs_deviation(z[ok], scale="normal")))
                  for z in (u, v))
        if cu.std() < 1e-9 or cv.std() < 1e-9:
            continue
        r = float(np.corrcoef(cu, cv)[0, 1])
        if best is None or abs(r) > abs(best[0]):
            rs = float(stats.spearmanr(u[ok], v[ok])[0])
            ca, cb = prng._autocorr(u, 20), prng._autocorr(v, 20)
            V = max(1.0, 1 + 2 * float(np.dot(ca[1:], cb[1:])))
            lp = float(prng._logp(np.array([r]), max(ok.sum() / V - 2, 1))[0])
            best = (r, rs, lag, int(ok.sum()), lp)
    return best


def _smoothed(a: np.ndarray, b: np.ndarray) -> bool:
    """b 是否就是 a 的指数滑动平均或滑动平均。"""
    v = float(np.var(np.diff(b))) or 1e-12
    X = np.stack([a[1:], b[:-1], np.ones(len(a) - 1)], 1)
    w, *_ = np.linalg.lstsq(X, b[1:], rcond=None)
    if 0.01 < w[0] < 0.95 and abs(w[0] + w[1] - 1) < 0.03 and np.var(X @ w - b[1:]) < 0.02 * v:
        return True
    for k in (3, 5, 7, 9, 10, 11, 15, 20, 21, 25, 50):
        if len(a) < 3 * k: break
        m = np.convolve(a, np.ones(k) / k, "valid")
        for off in {0, k // 2, k - 1}:
            if np.var(m - b[off:off + len(m)]) < 0.02 * v:
                return True
    return False


def _oscillating(y: np.ndarray) -> bool:
    """曲线本身在来回振荡（步长过大、周期信号）：任意两条都会高度相关，不能说明噪声相同。"""
    a = prng._autocorr(prng.d2(y), 20)
    return bool(a[3] < -0.15 and a[4] > 0.12 and a[5] < -0.1 and a[6] > 0.07 or np.abs(a[5:]).max() > 0.7)


@check("randomness.shared_noise", "不同曲线共享噪声 / 克隆曲线")
def shared_noise(prj: Project, res: CheckResult):
    vecs = page_vectors(prj)
    S = []
    for v in vecs:
        for s in v.lines:
            y = _curve_y(s)
            if len(y) < 40:
                continue
            dd = prng.d2(y)
            if np.mean(np.abs(dd) > 1e-4) < 0.5 or dd.std() < 0.02 * np.std(y):   # 太光滑/太多共线点，无噪声可比
                continue
            if _straight(s):                      # 画成直线的拟合线、参考线：起伏只是坐标取整的误差
                continue
            S.append((s, y))
    S = [x for x in S if x[0].color is None or min(x[0].color) < 0.95][:160]      # 白线是彩色曲线的描边，不是另一条数据
    res.stats["curves_compared"] = len(S)
    if len(S) < 2:
        res.note = "可比较的矢量曲线不足两条。"
        return
    ntests = len(S) * (len(S) - 1) / 2 * 7
    groups: dict[tuple, list] = {}
    for (s1, y1), (s2, y2) in itertools.combinations(S, 2):
        same_panel = s1.page == s2.page and _overlap(s1.bbox, s2.bbox) > 0.5
        samec = _same_color(s1.color, s2.color)
        if same_panel and samec and (abs(s1.width - s2.width) > 1e-3 or abs(s1.opacity - s2.opacity) > 1e-3):
            continue          # 同色不同粗细/透明度：原始线与平滑线、单种子与均值
        if len(y1) != len(y2) and same_panel:
            # 同一面板共享 x 轴，按 x 对齐
            al = _align_x(s1, s2)
            if al is None:
                continue
            a, b = al
        else:
            a, b = y1, y2
        st = _pair_stats(a, b)
        if not st:
            continue
        r, rs, lag, n, lp = st
        if same_panel and len(a) == len(b) and (_smoothed(a, b) or _smoothed(b, a)):
            continue          # 一条是另一条的平滑版（raw 与 EMA / 滑动平均），不是两次独立运行
        if lp + math.log10(ntests) > -6 or abs(r) < 0.7 or abs(rs) < 0.6:
            continue
        m = min(len(a), len(b)) - abs(lag)
        u, w = (a[lag:][:m], b[:m]) if lag >= 0 else (a[:m], b[-lag:][:m])
        k, c = np.polyfit(u, w, 1)
        resid = float(np.sqrt(np.mean((w - k * u - c) ** 2)) / max(np.std(w), 1e-9))
        ry = float(np.corrcoef(u, w)[0, 1])
        exact = resid < 2e-3
        o1, o2 = _oscillating(y1), _oscillating(y2)
        if not exact and abs(r) < 0.9995 and (o1 and o2 or (o1 or o2) and lag):          # 逐点完全同步（r=1）不可能只靠振荡
            continue
        if samec and not (same_panel and not exact) and (not exact or (lag == 0 and abs(k - 1) < 1e-3 and s1.page == s2.page)):
            continue          # 同一方法的不同指标本就相关；同一条线在同图重复展示
        caps = tuple(sorted({(s1.page, prj.paper.nearest_caption(s1.page, s1.bbox)),
                             (s2.page, prj.paper.nearest_caption(s2.page, s2.bbox))}))
        groups.setdefault((caps, exact, samec), []).append(
            dict(r=r, rs=rs, lag=lag, n=n, ry=ry, resid=resid, scale=k, same_panel=same_panel,
                 gray=samec and s1.color is not None and float(np.ptp(s1.color)) < 0.03, c1=s1.hexcolor, c2=s2.hexcolor, p1=s1.page + 1, p2=s2.page + 1,
                 dy=abs(s1.pts[0, 1] - s2.pts[0, 1])))
    groups = _merge(groups)
    for (caps, exact, samec), L in sorted(groups.items(), key=lambda kv: str(kv[0])):
        L.sort(key=lambda d: -abs(d["r"]))
        d = L[0]
        where = " 与 ".join(f"p.{p + 1} {c}".strip() for p, c in caps)
        if len(caps) > 2:
            where = "、".join(f"p.{p + 1} {c}".strip() for p, c in caps)
        samefig = len(caps) == 1
        if exact and not samefig and abs(d["lag"]) == 0:
            sev = Severity.INFO if samec else Severity.MEDIUM
            title = f"{where} 出现同一条曲线（线性变换后完全重合{'' if samec else '，但颜色/图例不同'}）"
            ben = "同一实验在正文与附录各画了一次属正常，但两处图注描述必须是同一实验、同一指标。"
        elif exact:
            sev = Severity.MEDIUM if all(x["gray"] for x in L) else Severity.HIGH          # 黑、灰线多是各子图里重复画的参考线
            title = f"{where} 中不同曲线是同一数据的{'平移' if d['lag'] else '缩放/复制'}"
            ben = "同一条曲线在两个子图中重复展示；或绘图脚本取错了列。"
        else:
            sev = Severity.HIGH if abs(d["r"]) > 0.8 or len(L) >= 3 else Severity.MEDIUM
            title = f"{where} 中不同方法/设置的曲线共享逐步噪声"
            ben = ("各方法使用同一数据顺序与同一评测批次时，批次难度会带来真实的相关波动；"
                   "一条线是另一条线的均值/平滑版本时也会相关。")
        rows = [f"{x['c1']} (p.{x['p1']}) ↔ {x['c2']} (p.{x['p2']}): 噪声 r={x['r']:+.4f}（秩相关 {x['rs']:+.2f}，n={x['n']}，"
                f"lag={x['lag']}），整体 r={x['ry']:+.3f}，线性拟合残差 {x['resid'] * 100:.2g}%" for x in L[:8]]
        res.findings.append(Finding(
            "randomness.shared_noise", sev, title,
            f"共 {len(L)} 对。二阶差分去趋势后比较：\n" + "\n".join(rows),
            location=where, benign=ben,
            action="给出每条曲线各自的原始日志（run id / wandb 链接 / 时间戳），证明来自独立运行；若为复用请在图注说明。",
            confidence=0.95 if exact else 0.75, data={"pairs": L[:20]}, key=f"{where}|{exact}|{samec}"))


def _straight(s) -> bool:
    """整条线几乎就是一条直线（残差不到高度的 0.5%）。"""
    x, y = s.pts[:, 0], s.pts[:, 1]
    h = np.ptp(y)
    if h < 1e-6 or np.ptp(x) < 1e-6:
        return True
    return float(np.std(y - np.polyval(np.polyfit(x, y, 1), x))) < 0.005 * h


def _merge(groups: dict) -> dict:
    """同一篇里多张图都出现起伏同步，通常是同一个原因（同一批评测数据，或同一份噪声）：合成一条，作者只需解释一次。"""
    soft = [k for k in groups if not k[1]]
    if len(soft) < 3:
        return groups
    caps = tuple(sorted({c for k in soft for c in k[0]}))
    out = {k: v for k, v in groups.items() if k[1]}
    out[(caps, False, all(k[2] for k in soft))] = [d for k in soft for d in groups[k]]
    return out


def _overlap(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    return max(0.0, w) / max(min(a[2] - a[0], b[2] - b[0]), 1e-6) if min(a[3], b[3]) - max(a[1], b[1]) > -60 else 0.0


def _same_color(a, b) -> bool:
    """同色或同色系浅色版（半透明原始线常被直接画成浅色）。"""
    if a is None or b is None:
        return a == b
    a, b = np.array(a[:3] if len(a) >= 3 else [a[0]] * 3), np.array(b[:3] if len(b) >= 3 else [b[0]] * 3)
    if np.abs(a - b).max() < 0.02:
        return True
    ta, tb = 1 - a, 1 - b           # 与白色的混合方向
    na, nb = np.linalg.norm(ta), np.linalg.norm(tb)
    if na < 0.05 or nb < 0.05:
        return False
    # 灰色系没有色相信息，不能当作同色
    if np.ptp(a) < 0.03 or np.ptp(b) < 0.03:
        return False
    return float(ta @ tb / na / nb) > 0.995


def _align_x(s1: Series, s2: Series):
    r1, r2 = regularize(s1), regularize(s2)
    if not r1 or not r2:
        return None
    dx1 = np.ptp(s1.pts[:, 0]) / max(r1[0][-1], 1)
    dx2 = np.ptp(s2.pts[:, 0]) / max(r2[0][-1], 1)
    if abs(dx1 - dx2) > 0.02 * dx1:
        return None
    shift = int(round((s2.pts[0, 0] - s1.pts[0, 0]) / dx1))
    a, b = (r1[1][shift:], r2[1]) if shift >= 0 else (r1[1], r2[1][-shift:])
    m = min(len(a), len(b))
    return (a[:m], b[:m]) if m >= 40 else None


SEQS = {s[i:i + 3] for s in ("01234567890", "09876543210") for i in range(len(s) - 2)} | {str(d) * 3 for d in range(10)}


@check("randomness.typed_digits", "曲线数值的手工键入痕迹（键盘连号）")
def typed_digits(prj: Project, res: CheckResult):
    vecs = page_vectors(prj)
    ncal = 0
    for v in vecs:
        page = prj.paper.doc[v.page]
        for s in v.lines + v.scatters:
            if s.n < 8 or s.n > 5000:
                continue
            cal = calibrate_y(page, v, s)
            if not cal:
                continue
            a, b, _ = cal
            val = a * s.pts[:, 1] + b
            prec = abs(a) * 4e-5                      # PDF 坐标量化对应的数值误差
            ncal += 1
            for dec in (5, 4, 3):
                if prec > 0.25 * 10 ** -dec:
                    continue
                q = np.round(val, dec)
                on = np.abs(val - q) < max(2.5 * prec, 0.02 * 10 ** -dec)
                chance = min(1.0, 2 * max(2.5 * prec, 0.02 * 10 ** -dec) * 10 ** dec)
                if chance > 0.5:
                    continue
                # 找最长的"落在 dec 位小数网格上"的连续段
                run = best = end = 0
                for i, f in enumerate(on):
                    run = run + 1 if f else 0
                    if run > best:
                        best, end = run, i + 1
                if best < 8:
                    continue
                digs = [f"{abs(x):.{dec}f}"[-3:] for x in q[end - best:end]]
                # 末三位必须非退化（排除本来就只有两位小数的数据）
                if sum(d.endswith("0") for d in digs) > 0.5 * len(digs):
                    continue
                k = sum(d in SEQS for d in digs)
                p = float(stats.binom.sf(k - 1, len(digs), len(SEQS) / 1000))
                if k >= 4 and p < 1e-7:
                    cap = prj.paper.nearest_caption(v.page, s.bbox)
                    res.findings.append(Finding(
                        "randomness.typed_digits", Severity.BLOCKER,
                        f"{cap or '图'} 的数值末位呈键盘连号",
                        f"由坐标轴刻度反算 {s.hexcolor} 曲线，第 {end - best + 1}–{end} 点恰为 {dec} 位小数，"
                        f"末三位依次为 {'/'.join(digs[:20])}；其中 {k}/{len(digs)} 个是连号或叠号，"
                        f"随机出现的概率约 {p:.1e}。\n还原数值：{', '.join(f'{x:.{dec}f}' for x in q[end - best:end][:12])}",
                        location=f"p.{v.page + 1} {cap}", benign="几乎没有常见的无辜解释；请核对该段是否为手工填入的占位值。",
                        action="提供该曲线的原始训练日志。", confidence=0.95, data={"digits": digs},
                        key=f"p{v.page + 1}|{cap}|{s.hexcolor}"))
                    break
    res.stats["series_calibrated"] = ncal
