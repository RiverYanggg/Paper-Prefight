"""从 PDF 矢量图中恢复曲线 / 散点坐标。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np


@dataclass
class Series:
    page: int
    kind: str                 # line | scatter
    pts: np.ndarray           # n×2，PDF 坐标，y 已翻转为向上
    color: tuple | None
    width: float = 0.0
    opacity: float = 1.0
    order: int = 0            # 绘制顺序
    bbox: tuple = (0, 0, 0, 0)
    key: str = ""

    @property
    def n(self) -> int:
        return len(self.pts)

    @property
    def hexcolor(self) -> str:
        if not self.color:
            return "?"
        return "#" + "".join(f"{int(round(max(0, min(1, c)) * 255)):02x}" for c in self.color[:3])


@dataclass
class PageVec:
    page: int
    lines: list[Series] = field(default_factory=list)
    scatters: list[Series] = field(default_factory=list)
    ticks: list[tuple] = field(default_factory=list)      # 短刻度线 (x0,y0,x1,y1)


def _rgb(c):
    if c is None:
        return None
    return tuple(round(float(v), 4) for v in c)


def extract_page(page, pno: int, max_items: int = 60000) -> PageVec:
    out = PageVec(pno)
    H = page.rect.height
    dr = page.get_drawings()
    if len(dr) > max_items:
        dr = dr[:max_items]
    groups: dict[tuple, list] = {}
    for oi, d in enumerate(dr):
        items = d["items"]
        r = d["rect"]
        stroke, fill = _rgb(d.get("color")), _rgb(d.get("fill"))
        op = d.get("stroke_opacity")
        op = 1.0 if op is None else float(op)
        fop = d.get("fill_opacity")
        fop = 1.0 if fop is None else float(fop)
        # 刻度线
        if len(items) == 1 and items[0][0] == "l":
            a, b = items[0][1], items[0][2]
            if (abs(a.x - b.x) < 0.01) != (abs(a.y - b.y) < 0.01) and 1 < abs(a.x - b.x) + abs(a.y - b.y) < 9:
                out.ticks.append((a.x, H - a.y, b.x, H - b.y))
        # 散点 marker
        if 0.3 < r.width < 14 and 0.3 < r.height < 14 and len(items) >= 1:
            kinds = "".join(i[0][0] for i in items[:12])
            k = (round(r.width, 1), round(r.height, 1), fill, stroke, kinds)
            groups.setdefault(k, []).append((oi, (r.x0 + r.x1) / 2, H - (r.y0 + r.y1) / 2, fop if fill else op))
            continue
        if d["type"] == "f":
            continue
        # 折线
        cur: list[tuple] = []

        def flush():
            if len(cur) >= 12:
                p = np.array(cur, float)
                p[:, 1] = H - p[:, 1]
                dx = np.diff(p[:, 0])
                if (np.mean(dx >= -1e-6) > 0.995 or np.mean(dx <= 1e-6) > 0.995) and np.ptp(p[:, 0]) > 15:
                    if dx.sum() < 0:
                        p = p[::-1]
                    out.lines.append(Series(pno, "line", p, stroke, float(d.get("width") or 0), op, oi,
                                            (p[:, 0].min(), H - p[:, 1].max(), p[:, 0].max(), H - p[:, 1].min())))

        for it in items:
            if it[0] == "l":
                a, b = it[1], it[2]
                if cur and abs(cur[-1][0] - a.x) < 1e-3 and abs(cur[-1][1] - a.y) < 1e-3:
                    cur.append((b.x, b.y))
                else:
                    flush()
                    cur = [(a.x, a.y), (b.x, b.y)]
            else:
                flush()
                cur = []
        flush()
    for k, v in groups.items():
        if len(v) < 10:
            continue
        p = np.array([(a[1], a[2]) for a in v], float)
        # 去除同一 marker 描边/填充重复绘制
        keep = np.r_[True, np.any(np.abs(np.diff(p, axis=0)) > 1e-4, axis=1)]
        p = p[keep]
        if len(p) < 10 or np.ptp(p[:, 0]) < 5 or np.ptp(p[:, 1]) < 2:
            continue
        out.scatters.append(Series(pno, "scatter", p, k[2] or k[3], 0, v[0][3], v[0][0],
                                   (p[:, 0].min(), H - p[:, 1].max(), p[:, 0].max(), H - p[:, 1].min()), key=str(k[:2])))
    return out


def regularize(s: Series, max_n: int = 4000) -> tuple[np.ndarray, np.ndarray, float] | None:
    """把折线放回等间距步长网格（matplotlib 的 path.simplify 会删去共线点）。

    返回 (step, y, 填补比例)；x 不等间距时返回 None。
    """
    x, y = s.pts[:, 0], s.pts[:, 1]
    keep = np.r_[True, np.diff(x) > 1e-6]
    x, y = x[keep], y[keep]
    if len(x) < 12:
        return None
    dx = np.diff(x)
    base = np.median(dx)
    small = dx[dx < 1.5 * dx.min() + 1e-9]
    if len(small) >= 0.1 * len(dx):
        base = np.median(small)
    k = dx / base
    if np.mean(np.abs(k - np.round(k)) < 0.06) < 0.95 or np.any(np.round(k) < 1):
        return None
    step = np.r_[0, np.cumsum(np.round(k))].astype(int)
    n = step[-1] + 1
    if n > max_n or n > 3 * len(x):
        return None
    g = np.arange(n)
    return g, np.interp(g, step, y), 1 - len(x) / n


NUM = re.compile(r"^[−\-–]?\d+(?:[.,]\d+)?(?:[eE][−\-+]?\d+)?%?$")


def calibrate_y(page, vec: PageVec, s: Series) -> tuple[float, float, float] | None:
    """用 y 轴刻度线 + 刻度文字拟合 value = a*y + b；返回 (a, b, 最大残差)。"""
    H = page.rect.height
    words = [(w[0], H - (w[1] + w[3]) / 2, w[2], w[4]) for w in page.get_text("words") if NUM.match(w[4])]
    x0 = s.pts[:, 0].min()
    tk = [t for t in vec.ticks if abs(t[1] - t[3]) < 0.01 and x0 - 60 < max(t[0], t[2]) < x0 + 5]
    ys = s.pts[:, 1]
    pairs = []
    for wx0, wy, wx1, txt in words:
        if not (x0 - 80 < wx1 < x0 + 3) or not (ys.min() - 80 < wy < ys.max() + 80):
            continue
        near = [t for t in tk if abs(t[1] - wy) < 3 and 0 <= min(t[0], t[2]) - wx1 < 12]
        if near:
            t = min(near, key=lambda t: abs(t[1] - wy))
            v = float(re.sub("[−–]", "-", txt).rstrip("%").replace(",", ""))
            pairs.append((min(t[0], t[2]), t[1], v))
    if len(pairs) < 3:
        return None
    # 取离曲线最近的一列刻度
    xs = max(p[0] for p in pairs)
    pairs = [p for p in pairs if abs(p[0] - xs) < 0.5]
    if len(pairs) < 3:
        return None
    P = np.array(pairs)
    a, b = np.polyfit(P[:, 1], P[:, 2], 1)
    res = np.abs(a * P[:, 1] + b - P[:, 2]).max()
    span = np.ptp(P[:, 2])
    if span <= 0 or res > 2e-4 * span:
        return None
    return float(a), float(b), float(res)
