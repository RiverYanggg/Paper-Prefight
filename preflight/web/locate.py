"""把一条发现对应到 PDF 页面上的矩形，供网页高亮。找不到就不画框，绝不猜一个位置。

坐标为占页宽/页高的比例。返回 [{"page": 9, "rects": [[x0,y0,x1,y1], ...], "role": "a"|"b"|"fig"}]。
"""
from __future__ import annotations

import re

import pymupdf

_DROP = re.compile(r"[\s\-‐–—−­]+")
_LIG = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"}


def _n(s: str) -> str:
    for a, b in _LIG.items():
        s = s.replace(a, b)
    return _DROP.sub("", s).lower()


class Index:
    def __init__(self, paper):
        self.paper, self.pages = paper, []
        for p in paper.doc:
            words, buf, owner = p.get_text("words"), [], []
            for i, w in enumerate(words):
                t = _n(w[4])
                buf.append(t)
                owner += [i] * len(t)
            self.pages.append(("".join(buf), owner, words, p.rect))

    def find(self, q: str, first: int | None = None, lo: int = 0) -> dict | None:
        """先在指定页找全文，再全篇找；太长或抽取有出入时退到开头 40 个字符。"""
        q = _n(q)
        if len(q) < 6:
            return None
        order = ([first] if first is not None and 0 <= first < len(self.pages) else []) + [i for i in range(lo, len(self.pages)) if i != first]
        for part in dict.fromkeys((q, q[:40] if len(q) > 40 else q, q[-40:] if len(q) > 60 else q)):
            for i in order:
                t, owner, words, r = self.pages[i]
                k = t.find(part)
                if k >= 0:
                    return {"page": i + 1, "rects": self._rects(words, sorted(set(owner[k:k + len(part)])), r)}
        return None

    @staticmethod
    def _rects(words, idx, r):
        lines: dict[tuple, list] = {}
        for i in idx:
            w = words[i]
            b = lines.setdefault((w[5], w[6]), [w[0], w[1], w[2], w[3]])
            b[0], b[1], b[2], b[3] = min(b[0], w[0]), min(b[1], w[1]), max(b[2], w[2]), max(b[3], w[3])
        out: list = []
        for b in sorted(lines.values(), key=lambda b: (round(b[1] / 4), b[0])):        # 表格每格自成一行：同一高度上挨着的并成一条
            p = out[-1] if out else None
            if p and min(p[3], b[3]) - max(p[1], b[1]) > .5 * (b[3] - b[1]) and -5 < b[0] - p[2] < 60:
                p[1], p[2], p[3] = min(p[1], b[1]), max(p[2], b[2]), max(p[3], b[3])
            else:
                out.append(list(b))
        return [_rel(b, r) for b in out][:14]

    def graphic(self, page: int, kind: str, num: str) -> dict | None:
        """图/表整体：标题块 + 紧邻的图片与矢量内容。"""
        C = [c for c in self.paper.captions() if c["page"] == page and c["kind"] == kind and c["num"] == num]
        c = next((c for c in C if re.search(r"^\S+\s*\S+\s*[:.|：]", c["text"])), C[0] if C else None)      # “Table 5 reports …” 是正文，不是表题
        if not c:
            return None
        p = self.paper.doc[page]
        box, cap = pymupdf.Rect(c["bbox"]), pymupdf.Rect(c["bbox"])
        try:
            parts = [pymupdf.Rect(x["bbox"]) for x in p.get_image_info()] + [pymupdf.Rect(d) for d in p.cluster_drawings(x_tolerance=12, y_tolerance=12)]
        except Exception:
            parts = []
        area = p.rect.width * p.rect.height
        parts = [q & p.rect for q in parts if q.width > 25 and (q.height > 8 or kind == "Table") and abs(q.width * q.height) < .85 * area]
        up = kind == "Figure"
        near = [q for q in parts if min(q.x1, cap.x1 + 20) - max(q.x0, cap.x0 - 20) > 0 and ((q.y1 <= cap.y0 + 12) if up else (q.y0 >= cap.y1 - 12))]
        near.sort(key=lambda q: -q.y1 if up else q.y0)
        edge = cap.y0 if up else cap.y1
        for q in near:
            if (edge - q.y1 if up else q.y0 - edge) > (45 if box == cap else 28):
                break
            box |= q
            edge = min(edge, q.y0) if up else max(edge, q.y1)
        return {"page": page + 1, "rects": [_rel(box, p.rect)], "role": "fig"}


def _rel(b, r):
    return [round(min(1, max(0, v)), 4) for v in ((b[0] - r.x0) / r.width, (b[1] - r.y0) / r.height, (b[2] - r.x0) / r.width, (b[3] - r.y0) / r.height)]


def locate(ix: Index, f: dict) -> list[dict]:
    loc, ev, out = f["location"], f["evidence"], []
    pg = [int(x) - 1 for x in re.findall(r"p\.(\d+)", loc)]
    first = pg[0] if pg else None
    said = f["check"].startswith("logic.") or f["check"].endswith(".agent")          # AI 提交的，证据里带逐字原文
    if f["check"].startswith("citation.") and not said:
        lo = max(0, ix.paper.ref_page if ix.paper.ref_page < len(ix.pages) else 0)
        raw = (f.get("data") or {}).get("raw") or ev.split("\n")[0]
        h = ix.find(raw[:90], first, lo) or ix.find(raw[:36], first, lo)
        return [h] if h else []
    for a, k, n in re.findall(r"p\.(\d+)\s+(Figure|Table) (\S+)", loc)[:4]:
        g = ix.graphic(int(a) - 1, k, n)
        if g and g not in out:
            out.append(g)
    if said:
        for i, q in enumerate(re.findall(r"(?:原文|对照)「(.+?)」(?=\n|$)", ev, re.S)):
            h = ix.find(q, first if i == 0 else None)
            if h:
                out.append({**h, "role": "ab"[min(i, 1)]})
        m = re.search(r"(?i)\b(fig(?:ure)?\.?|table)\s*(\d+)|(图|表)\s*(\d+)", f["title"])
        if m and f["check"] == "logic.figure_review":
            kind = "Table" if (m[1] or "").lower().startswith("t") or m[3] == "表" else "Figure"
            n = m[2] or m[4]
            c = next((c for c in ix.paper.captions() if c["kind"] == kind and c["num"] == n), None)
            g = c and ix.graphic(c["page"], kind, n)
            if g:
                out.append(g)
        return out
    if f["check"].startswith("text."):
        for s in re.findall(r"[“]([^”\n]{8,})[”]", f["title"] + ev)[:3] + re.findall(r"…([^…\n]{12,})…?", ev)[:3]:
            h = ix.find(s.strip(), first)
            if h and all(h["rects"] != o["rects"] for o in out):
                out.append({**h, "role": "a"})
                break
    if f["check"] == "numeric.stat_recheck" or not out:
        for s in re.findall(r"[“「]([^”」\n]{8,120})[”」]", ev)[:2] + re.findall(r"(?m)^([^\n…]{12,90})…?$", ev)[:1]:
            h = ix.find(s, first)
            if h:
                out.append({**h, "role": "a"})
                break
    return out
