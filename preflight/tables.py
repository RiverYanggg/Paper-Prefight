"""表格抽取：优先 LaTeX 源码（精确），否则从 PDF 版面重建。统一成 Table 模型。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np
import pymupdf

from .context import walk_files

NUMRE = re.compile(r"[−\-–+]?\d+(?:,\d{3})*(?:\.\d+)?")


@dataclass
class Cell:
    text: str
    val: float | None = None
    dec: int = 0                  # 小数位数
    err: float | None = None      # ± 后的值
    bold: bool = False
    x: float = 0.0                # 右边界（PDF）
    pct: bool = False

    @property
    def is_num(self) -> bool:
        return self.val is not None


@dataclass
class Table:
    page: int
    label: str                               # "Table 3"
    header: list[list[str]] = field(default_factory=list)   # 每列的表头文字（由上到下）
    rows: list[tuple[str, list[Cell | None]]] = field(default_factory=list)
    source: str = "pdf"
    caption: str = ""

    @property
    def ncol(self) -> int:
        return max((len(r[1]) for r in self.rows), default=0)

    def colname(self, j: int) -> str:
        return " ".join(self.header[j]) if j < len(self.header) else ""


def parse_cell(s: str, bold=False, x=0.0) -> Cell:
    raw = s.strip()
    t = raw.replace("−", "-").replace("–", "-").replace("%", " %")
    t = re.sub(r"[†‡*§↑↓△▲▼▽∗⋆¶]+", "", t).strip()
    c = Cell(raw, bold=bold, x=x, pct="%" in raw)
    m = re.match(r"^\(?([+-]?\d+(?:,\d{3})*(?:\.\d+)?|[+-]?\.\d+)\s*%?\)?", t)
    if not m:
        return c
    rest = t[m.end():].strip()
    e = re.match(r"^(?:±|\\pm|\+/-|\()\s*([+-]?\d*\.?\d+)\)?\s*%?$", rest)
    if rest and not e and not re.fullmatch(r"\(?[+-]?\d*\.?\d+\)?%?", rest):
        return c                                  # "3B"、"7x" 之类不是纯数字
    num = m.group(1).replace(",", "")
    c.val = float(num)
    c.dec = len(num.split(".")[1]) if "." in num else 0
    if e:
        c.err = float(e.group(1))
    return c


# ------------------------------------------------------------------ PDF
def _lines(page):
    """按 y 聚成行，行内按 x 间隙聚成单元格。"""
    words = []
    for b in page.get_text("dict")["blocks"]:
        for l in b.get("lines", []):
            if abs(l["dir"][1]) > 0.1:
                continue
            for s in l["spans"]:
                if not s["text"].strip():
                    continue
                bold = bool(s["flags"] & 16) or bool(re.search(r"Bold|Medi|CMBX|-B\b", s["font"]))
                words.append([s["bbox"][0], s["bbox"][1], s["bbox"][2], s["bbox"][3], s["text"], bold, s["size"], s["origin"][1]])
    if not words:
        return []
    # 按空格拆分 span（一个 span 可能含多列数字）
    split = []
    for x0, y0, x1, y1, t, b, sz, oy in words:
        parts = [(m.start(), m.group()) for m in re.finditer(r"\S+", t)]
        cw = (x1 - x0) / max(len(t), 1)
        for st, tok in parts:
            split.append([x0 + st * cw, y0, x0 + (st + len(tok)) * cw, y1, tok, b, sz, oy])
    split.sort(key=lambda w: (w[7], w[0]))
    rows, cur = [], [split[0]]
    main = split[0][7]
    for w in split[1:]:
        if abs(w[7] - main) < 2.6:
            cur.append(w)
        else:
            rows.append(cur)
            cur, main = [w], w[7]
    rows.append(cur)
    # 上下标行并入最近行
    out = []
    for r in rows:
        r.sort(key=lambda w: w[0])
        cells = []
        for w in r:
            if cells and w[0] - cells[-1][2] < 0.28 * max(w[6], 5):
                c = cells[-1]
                c[4] += (" " if w[0] - c[2] > 0.12 * w[6] else "") + w[4]
                c[2] = max(c[2], w[2])
                c[5] = c[5] or w[5]
            else:
                cells.append([w[0], w[1], w[2], w[3], w[4], w[5]])
        # "12.3 ± 0.4" 合并
        i = 1
        while i < len(cells):
            if cells[i][4].startswith("±") or cells[i - 1][4].endswith("±"):
                cells[i - 1][4] += cells[i][4]
                cells[i - 1][2] = cells[i][2]
                del cells[i]
            else:
                i += 1
        y = float(np.median([w[7] for w in r]))
        out.append((y, cells))
    return out


def tables_from_pdf(paper) -> list[Table]:
    out: list[Table] = []
    for i, page in enumerate(paper.doc):
        if not any(c["page"] == i and c["kind"] == "Table" for c in paper.captions()):
            pass    # 跨页/缺标题的表也尝试解析
        W = page.rect.width
        full = _lines(page)
        # 双栏：分别处理左右两栏与整页
        regions = [(0, W)]
        mids = [c for _, cs in full for c in cs]
        crossing = sum(1 for c in mids if c[0] < W / 2 - 8 < W / 2 + 8 < c[2])
        if mids and crossing < 0.12 * len(full):
            regions = [(0, W), (0, W / 2 + 2), (W / 2 - 2, W)]
        got = []
        for x0, x1 in regions:
            rows = [(y, [c for c in cs if c[0] >= x0 and c[2] <= x1]) for y, cs in full]
            got += _segment(paper, i, [(y, cs) for y, cs in rows if cs])
        # 去重：相同数字签名只保留一次（整页优先保留行数多者）
        seen = set()
        for t in sorted(got, key=lambda t: -sum(sum(c is not None for c in r[1]) for r in t.rows)):
            sig = {(r[0][-12:], tuple(c.val for c in r[1] if c and c.is_num)) for r in t.rows}
            vals = {s[1] for s in sig}
            if len(vals & seen) > 0.5 * len(vals):
                continue
            seen |= vals
            out.append(t)
    out.sort(key=lambda t: t.page)
    return out


def _segment(paper, pno, rows) -> list[Table]:
    def nnum(cs):
        return sum(1 for c in cs if parse_cell(c[4]).is_num)

    flags = [nnum(cs) >= 2 and nnum(cs) >= 0.5 * (len(cs) - 1) for _, cs in rows]
    out, i = [], 0
    while i < len(rows):
        if not flags[i]:
            i += 1
            continue
        j, last = i, i
        while j + 1 < len(rows) and rows[j + 1][0] - rows[last][0] < 34:
            j += 1
            if flags[j]:
                last = j
        body = rows[i:last + 1]
        if sum(flags[i:last + 1]) >= 2:
            t = _build(paper, pno, rows, i, last)
            if t:
                out.append(t)
        i = last + 1
    return out


def _build(paper, pno, rows, a, b) -> Table | None:
    # 列聚类：用数字单元的中心
    cent = []
    for _, cs in rows[a:b + 1]:
        for c in cs:
            if parse_cell(c[4]).is_num:
                cent.append(((c[0] + c[2]) / 2, c[0], c[2]))
    cent.sort()
    if len(cent) < 4:
        return None
    # 用区间重叠聚类
    cols: list[list[float]] = []
    for m, x0, x1 in sorted(cent, key=lambda t: t[1]):
        for g in cols:
            if min(x1, g[1]) - max(x0, g[0]) > 0.35 * min(x1 - x0, g[1] - g[0]):
                k = g[2]
                g[0], g[1] = (g[0] * k + x0) / (k + 1), (g[1] * k + x1) / (k + 1)
                g[2] += 1
                break
        else:
            cols.append([x0, x1, 1])
    cols.sort()
    cols = [g for g in cols if g[2] >= 2] or cols
    if len(cols) < 2:
        return None

    def col_of(c):
        best, bo = None, 0
        for j, g in enumerate(cols):
            o = min(c[2], g[1]) - max(c[0], g[0])
            if o > bo:
                best, bo = j, o
        if best is None:
            m = (c[0] + c[2]) / 2
            j = min(range(len(cols)), key=lambda j: abs((cols[j][0] + cols[j][1]) / 2 - m))
            if abs((cols[j][0] + cols[j][1]) / 2 - m) < 14:
                return j
        return best

    ys = [rows[a][0], rows[b][0]]
    bbox = (cols[0][0], ys[0] - 10, cols[-1][1], ys[1])
    lab = paper.nearest_caption(pno, bbox, "Table")
    # 表题可能在下方
    if not lab:
        lab = next((f"Table {c['num']}" for c in paper.captions() if c["page"] == pno and c["kind"] == "Table"), "")
    cap = next((c["text"] for c in paper.captions() if c["page"] == pno and f"Table {c['num']}" == lab), "")
    t = Table(pno, lab, [[] for _ in cols], source="pdf", caption=cap)
    # 表头：表体上方 60pt 内、非正文长行
    k = a - 1
    head = []
    while k >= 0 and rows[a][0] - rows[k][0] < 60:
        txt = " ".join(c[4] for c in rows[k][1])
        if re.match(r"^\s*(Table|Tab\.|TABLE|Figure)\s", txt) or (len(txt) > 140):
            break
        head.append(rows[k][1])
        k -= 1
    for cs in reversed(head):
        for c in cs:
            # 跨列表头
            span = [j for j, g in enumerate(cols) if min(c[2], g[1]) - max(c[0], g[0]) > 0]
            j = col_of(c)
            for q in (span or ([j] if j is not None else [])):
                t.header[q].append(c[4])
    for _, cs in rows[a:b + 1]:
        line: list[Cell | None] = [None] * len(cols)
        label = []
        for c in cs:
            pc = parse_cell(c[4], c[5], c[2])
            if not pc.is_num and c[2] < cols[0][0] + 2:
                label.append(c[4])
                continue
            j = col_of(c)
            if j is None:
                if c[0] < cols[0][0]:
                    label.append(c[4])
                continue
            if line[j] is None:
                line[j] = pc
        if sum(1 for c in line if c and c.is_num) >= 1:
            t.rows.append((" ".join(label), line))
    return t if len(t.rows) >= 2 else None


# ------------------------------------------------------------------ LaTeX
def _strip_tex(s: str) -> tuple[str, bool]:
    bold = bool(re.search(r"\\(textbf|bf|mathbf|bm|best|boldsymbol)\b", s))
    s = re.sub(r"(?<!\\)%.*", "", s)
    s = re.sub(r"\\(cite[tp]?|ref|label|footnote|vspace|hspace|cellcolor|rowcolor|color|textcolor)(\[[^\]]*\])*\{[^{}]*\}(\{([^{}]*)\})?",
               lambda m: m.group(4) or "" if m.group(1) == "textcolor" else "", s)
    s = re.sub(r"\\pm", "±", s)
    for _ in range(6):
        n = re.sub(r"\\[a-zA-Z]+\*?(\[[^\]]*\])?\{([^{}]*)\}", r"\2", s)
        n = re.sub(r"[_^]\{([^{}]*)\}", r" \1", n)
        if n == s:
            break
        s = n
    s = re.sub(r"\\[,;:! ]", " ", s)
    s = re.sub(r"\\%", "%", s)
    s = re.sub(r"\\[a-zA-Z]+\*?", " ", s)
    s = re.sub(r"[${}~]", " ", s)
    return re.sub(r"\s+", " ", s).strip(), bold


def tables_from_tex(tex_files) -> list[Table]:
    out = []
    n = 0
    for path, src in tex_files.items():
        src = re.sub(r"(?<!\\)%.*", "", src)
        for env in re.finditer(r"\\begin\{(table\*?|wraptable|sidewaystable\*?)\}(.*?)\\end\{\1\}", src, re.S):
            n += 1
            block = env.group(2)
            cap = re.search(r"\\caption(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}", block)
            lab = re.search(r"\\label\{([^}]*)\}", block)
            for tb in re.finditer(r"\\begin\{(tabular[x*]?|tabulary|longtable)\}(.*?)\\end\{\1\}", block, re.S):
                t = _tex_tabular(tb.group(2))
                if t:
                    t.label = f"{path.name} 第 {n} 个表" + (f"（{lab.group(1)}）" if lab else "")
                    t.caption = _strip_tex(cap.group(1))[0] if cap else ""
                    out.append(t)
    return out


def _tex_tabular(body: str) -> Table | None:
    # 去列格式
    body = re.sub(r"^\s*(\[[^\]]*\])?(\{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}){1,2}", "", body, count=1)
    body = re.sub(r"\\(toprule|midrule|bottomrule|hline|addlinespace(\[[^\]]*\])?|specialrule(\{[^}]*\}){3}|c(mid)?rule(\([^)]*\))?\{[^}]*\}|cline\{[^}]*\}|centering|small|footnotesize)", "", body)
    grid = []
    for line in re.split(r"\\\\(?:\[[^\]]*\])?", body):
        if not line.strip():
            continue
        cells: list[tuple[str, bool]] = []
        for c in re.split(r"(?<!\\)&", line):
            m = re.search(r"\\multicolumn\{(\d+)\}\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}\{(.*)\}\s*$", c, re.S)
            m2 = re.search(r"\\multirow(?:\[[^\]]*\])?\{[^}]*\}(?:\[[^\]]*\])?\{[^}]*\}\{(.*)\}\s*$", c, re.S)
            txt = _strip_tex(m.group(2) if m else m2.group(1) if m2 else c)
            cells += [txt] * (int(m.group(1)) if m else 1)
        grid.append(cells)
    if not grid:
        return None
    nc = max(len(r) for r in grid)
    pr = [[parse_cell(c, b) for c, b in r] + [None] * (nc - len(r)) for r in grid]
    isnum = [sum(1 for c in r if c and c.is_num) for r in pr]
    first = next((i for i, k in enumerate(isnum) if k >= max(1, 0.4 * nc)), None)
    if first is None:
        return None
    numcols = [j for j in range(nc) if sum(1 for r in pr[first:] if r[j] and r[j].is_num) >= max(1, 0.3 * (len(pr) - first))]
    if len(numcols) < 1:
        return None
    j0 = numcols[0]
    t = Table(-1, "", [[g[j][0] for g in grid[:first] if j < len(g) and g[j][0]] for j in range(j0, nc)], source="tex")
    for r in pr[first:]:
        lab = " ".join(c.text for c in r[:j0] if c)
        if any(c and c.is_num for c in r[j0:]):
            t.rows.append((lab, r[j0:]))
    return t if t.rows else None


def tex_numbers(prj) -> set[str]:
    """源码（含 \\input 的 csv/dat/txt）中出现过的全部小数。"""
    root = prj.paper.tex if prj.paper.tex.is_dir() else prj.paper.tex.parent
    out = set()
    for f in walk_files(root, {".tex", ".csv", ".dat", ".tsv", ".txt", ".pgf", ".tikz"}, 20 << 20):
        t = f.read_text(errors="replace")
        for v in (re.sub(r"[{}$~]", " ", t), re.sub(r"[{}$]|\\[a-zA-Z]+", "", t)):       # 宏参数各自独立 / 一个数被宏拆开
            out |= {x.lstrip("0") for x in re.findall(r"\d*\.\d+", v)}
    for f in walk_files(root, {".pdf"}, 20 << 20):                                        # 表格以 PDF 图片形式插入
        try:
            with pymupdf.open(f) as d:
                if len(d) <= 2:
                    out |= {x.lstrip("0") for p in d for x in re.findall(r"\d*\.\d+", p.get_text())}
        except Exception:
            continue
    return out


def pdf_not_in_tex(prj) -> list[tuple[Table, list[tuple[str, str, str]], int]]:
    """PDF 中每张有编号的表：哪些小数在 LaTeX 源码里从未出现。"""
    c = prj.__dict__.get("_pdf_tex")
    if c is None:
        src, c = tex_numbers(prj), []
        best: dict = {}
        for t in tables_from_pdf(prj.paper):
            cells = [(lab, t.colname(j), x) for lab, cs in t.rows for j, x in enumerate(cs) if x and x.is_num and x.dec]
            named = [c for c in cells if re.search(r"[^\W\d_]{2}", c[0])]
            if len(named) < 0.5 * len(cells):                  # 多半是图的坐标刻度
                continue
            cells = named
            if t.label.startswith("Table") and cells and len(cells) > len(best.get((t.page, t.label), (0, []))[1]):
                best[(t.page, t.label)] = (t, cells)
        for t, cells in best.values():
            miss = [(a, b, x.text) for a, b, x in cells if f"{abs(x.val):.{x.dec}f}".lstrip("0") not in src]
            c.append((t, miss, len(cells)))
        prj.__dict__["_pdf_tex"] = c
    return c


def all_tables(prj) -> list[Table]:
    cache = prj.__dict__.get("_tables")
    if cache is None:
        cache = tables_from_tex(prj.paper.tex_inlined) if prj.paper.tex else []
        if not cache:
            cache = tables_from_pdf(prj.paper)
        elif prj.paper.doc:                      # 投出去的是 PDF：源码里对不上的 PDF 表格同样要查
            cache = cache + [t for t, miss, n in pdf_not_in_tex(prj) if len(miss) > 0.1 * n]
        prj.__dict__["_tables"] = cache
    return cache
