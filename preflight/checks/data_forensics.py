"""源数据取证：对 CSV/Excel/JSON/NPY 做随机数指纹、复制粘贴、键盘数字、精度混杂检查。"""
from __future__ import annotations

import csv
import json
import math
import re
from pathlib import Path

import numpy as np
from scipy import stats

from .. import prng
from ..context import Project, walk_files
from ..models import CheckResult, Finding, Severity
from ..registry import Skip, check
from .curves import SEQS

EXTS = {".csv", ".tsv", ".xlsx", ".xlsm", ".json", ".jsonl", ".npy", ".npz", ".txt", ".dat", ".mat"}
# 装着数值但本工具读不了的格式：必须报告“没查”，不能当作没问题
UNREAD = {".parquet", ".pkl", ".pickle", ".h5", ".hdf5", ".xls", ".xlsb", ".ods", ".feather", ".arrow", ".sav", ".rds", ".rdata", ".db", ".sqlite", ".zip", ".gz", ".bz2",
          ".xz", ".zst", ".tar", ".tgz", ".7z", ".rar", ".opj", ".pzfx", ".numbers"}
MAX_COLS = 600
IDX = re.compile(r"(?i)^(id|idx|index|step|epoch|iter(ation)?s?|global_step|seed|fold|year|time(stamp)?|wall.?time|rank|no\.?|unnamed.*|)$")
SYN = re.compile(r"(?i)\b(mock|dummy|fake|placeholder|synthetic|simulated|toy|example data|random(ly)? generated|illustrative|占位|模拟|虚构|示例)\b")


class Column:
    def __init__(self, file: Path, name: str, raw: list[str], vals: np.ndarray):
        self.file, self.name, self.raw, self.vals = file, name, raw, vals


def load_columns(p: Path, max_rows=200000) -> tuple[list[Column], str]:
    """把任意表格文件转成数值列；raw 保留原始字符串以便检查末位数字。第二个返回值说明哪部分没读到。"""
    if not p.stat().st_size:
        return [], "空文件"
    lost = ""
    ext = p.suffix.lower()
    tables: list[tuple[str, list[list[str]]]] = []
    if ext in {".csv", ".tsv", ".txt", ".dat"}:
        txt = p.read_text(errors="replace")
        if ext in {".txt", ".dat"} and not re.search(r"^[\s\d.,;eE+\-]+$", "\n".join(txt.splitlines()[1:6])):
            return [], ""
        delim = "\t" if ext == ".tsv" else ","
        first = next((x for x in txt.splitlines() if x.strip()), "")
        for d in ("\t", ",", ";"):
            if first.count(d) > first.count(delim):
                delim = d
        rows = [r for r in csv.reader(txt.splitlines(), delimiter=delim)] if delim in first else [x.split() for x in txt.splitlines()]
        if len(rows) > max_rows:
            lost = f"只读了前 {max_rows} 行"
        tables.append(("", rows[:max_rows]))
    elif ext in {".xlsx", ".xlsm"}:
        import openpyxl
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        for ws in wb.worksheets:
            tables.append((ws.title + "!", [[("" if c is None else repr(c) if isinstance(c, float) else str(c)) for c in r]
                                            for r in ws.iter_rows(max_row=max_rows, values_only=True)]))
        wb.close()
        # 脚本写出、从未用 Excel 打开过的公式没有缓存值，读出来是空的
        wb = openpyxl.load_workbook(p, read_only=True)
        nf = 0
        for ws, (_, rows) in zip(wb.worksheets, tables):
            for r, v in zip(ws.iter_rows(max_row=max_rows, values_only=True), rows):
                nf += sum(1 for x, y in zip(r, v) if isinstance(x, str) and x.startswith("=") and not y)
        wb.close()
        if nf:
            lost = f"{nf} 个公式单元格没有计算结果，请用 Excel 打开保存一次或导出 CSV"
    elif ext == ".mat":
        from scipy.io import loadmat
        out = []
        for k, v in loadmat(p).items():
            if k.startswith("__") or not isinstance(v, np.ndarray):
                continue
            if v.dtype.kind not in "fiu":
                lost = "含结构体/元胞变量，未读"
                continue
            m = v.reshape(-1, 1) if 1 in v.shape else v.reshape(v.shape[0], -1)
            out += [Column(p, f"{k}[:,{j}]" if m.shape[1] > 1 else k, [], m[:, j].astype(float)) for j in range(min(m.shape[1], 200)) if len(m) >= 10 and np.all(np.isfinite(m[:, j].astype(float)))]
        return out, lost
    elif ext in {".npy", ".npz"}:
        a = np.load(p, allow_pickle=False)
        arrs = {k: a[k] for k in a.files} if ext == ".npz" else {"": a}
        out = []
        for k, v in arrs.items():
            if v.dtype.kind not in "fiu" or v.size < 10:
                continue
            if v.size > 5_000_000:
                v, lost = v.reshape(-1)[:5_000_000], f"数组 {k or p.stem} 只读了前 500 万个数"
            m = v.reshape(v.shape[0], -1) if v.ndim > 1 else v[:, None]
            cols = [(f"{k}[:,{j}]", m[:, j]) for j in range(min(m.shape[1], 200))] if m.shape[1] > 1 else [(k or "array", m[:, 0])]
            if m.shape[1] > 1:
                cols.append((f"{k}(按行展开)", m.reshape(-1)[:20000]))
            out += [Column(p, n, [], c.astype(float)) for n, c in cols]
            if m.shape[1] > 200:
                lost = f"数组 {k or p.stem} 有 {m.shape[1]} 列，只逐列查了前 200 列（另查了按行展开）"
        return out, lost
    elif ext in {".json", ".jsonl"}:
        txt = p.read_text(errors="replace")
        out: dict[str, list] = {}

        def rec(o, path):
            if isinstance(o, dict):
                for k, v in o.items():
                    rec(v, f"{path}.{k}" if path else str(k))
            elif isinstance(o, list):
                if o and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in o):
                    out.setdefault(path, []).extend(o)
                else:
                    for v in o:
                        rec(v, path + "[]")
            elif isinstance(o, (int, float)) and not isinstance(o, bool):
                out.setdefault(path, []).append(o)
        if ext == ".jsonl":
            for line in txt.splitlines()[:max_rows]:
                try:
                    if line.strip():
                        rec(json.loads(line), "")
                except ValueError:
                    lost = "有无法解析的行"
        else:
            rec(json.loads(txt), "")
        return [Column(p, k, [repr(x) for x in v], np.array(v, float)) for k, v in out.items() if len(v) >= 8], lost
    cols = []
    for sheet, rows in tables:
        rows = [r for r in rows if any(c.strip() for c in r)]
        if len(rows) < 6:
            continue
        width = max(len(r) for r in rows)

        def isnum(s):
            try:
                float(s)
                return True
            except ValueError:
                return False
        head = 0
        while head < min(5, len(rows)) and sum(isnum(c) for c in rows[head]) < 0.5 * sum(bool(c.strip()) for c in rows[head]):
            head += 1
        names = rows[head - 1] if head else []
        for j in range(width):
            raw = [r[j].strip() if j < len(r) else "" for r in rows[head:]]
            ok = [s for s in raw if isnum(s)]
            if len(ok) >= 8 and len(ok) >= 0.6 * sum(bool(s) for s in raw):
                v = np.array([float(s) for s in ok])
                if np.all(np.isfinite(v)):
                    cols.append(Column(p, sheet + (names[j].strip() if j < len(names) else f"第{j + 1}列"), ok, v))
    return cols, lost


def _is_index(c: Column) -> bool:
    d = np.diff(c.vals)
    return bool(IDX.match(c.name.split("!")[-1].split(".")[-1].strip())) or (len(d) > 3 and np.ptp(d) < 1e-9)


def data_files(prj: Project, lost: list | None = None) -> list[Path]:
    seen, out = set(), []
    for r in list(prj.data) + list(prj.logs):
        for f in walk_files(r, EXTS | UNREAD, 200 << 20, skipped=(sk := [])):
            if f in seen:
                continue
            seen.add(f)
            if f.suffix.lower() in EXTS:
                out.append(f)
            elif lost is not None:
                lost.append(f"{f.name}（不支持 {f.suffix.lower()}，请导出 CSV）")
        if lost is not None:
            lost += [f"{p.name}（{w}）" for p, w in sk]
    return out


def _columns(prj, res):
    c = prj.__dict__.get("_cols")
    if c is None:
        c, bad = [], []
        for f in data_files(prj, bad):
            try:
                cs, why = load_columns(f)
                c += cs
                if why:
                    bad.append(f"{f.name}（{why}）")
            except Exception as e:
                bad.append(f"{f.name}（无法解析：{type(e).__name__}）")
        prj.__dict__["_cols"] = c
        prj.__dict__["_cols_bad"] = bad
    bad = prj.__dict__["_cols_bad"]
    if bad:
        res.status, res.note = "partial", f"{len(bad)} 个数据文件没有查全：" + "、".join(bad[:8]) + ("……" if len(bad) > 8 else "")
    return c


def _need(prj):
    if not prj.data and not prj.logs:
        raise Skip("未提供源数据（data:）")
    if not data_files(prj, lost := []):
        raise Skip("data:/logs: 目录中没有可解析的数据文件（csv/xlsx/json/npy/mat）" + (f"；{len(lost)} 个未读：{'、'.join(lost[:5])}" if lost else ""))


@check("randomness.prng_data", "源数据的伪随机数指纹")
def prng_data(prj: Project, res: CheckResult):
    _need(prj)
    cols = [c for c in _columns(prj, res) if not _is_index(c) and len(c.vals) >= 10]
    cols = [c for c in cols if len(np.unique(c.vals)) > 0.5 * min(len(c.vals), 400) and np.std(c.vals) > 0]
    if len(cols) > MAX_COLS:
        res.status, res.note = "partial", (res.note + "；" if res.note else "") + f"共 {len(cols)} 列，只比对了前 {MAX_COLS} 列"
        cols = cols[:MAX_COLS]
    res.stats["columns"] = len(cols)
    T = []
    for i, c in enumerate(cols):
        v = c.vals[:4096]
        T += prng.raw_templates(v, i)
        # 平滑趋势 + 噪声（训练曲线类）
        if len(v) >= 16:
            T += prng.hp_templates(v, i)
        # 截断：np.clip / 上下限堆积时，剔除边界值会错位，改用秩变换已覆盖
    hits: dict[int, prng.Hit] = {}
    for h in prng.search(T):
        if h.ref not in hits or h.logp < hits[h.ref].logp:
            hits[h.ref] = h
    if hits:
        seeds = sorted({s for h in hits.values() for s in range(max(0, h.seed - 2), h.seed + 4)})
        rest = [t for t in T if t.ref not in hits]
        if rest:
            banks = [b for m in sorted({t.mode for t in rest}) for b in prng.default_banks(m, 32768, seeds=seeds)]
            for h in prng.search(rest, banks=banks, length=32768):
                if h.ref not in hits or h.logp < hits[h.ref].logp:
                    hits[h.ref] = h
    byfile: dict[Path, list] = {}
    for i, h in hits.items():
        byfile.setdefault(cols[i].file, []).append((cols[i], h))
    for f, L in byfile.items():
        L.sort(key=lambda x: x[1].logp)
        c, h = L[0]
        declared = bool(SYN.search(str(f)))
        ctl = prng.verify_against_wrong_seeds(c.vals[:2000], h)
        res.findings.append(Finding(
            "randomness.prng_data", Severity.HIGH if declared else Severity.BLOCKER,
            f"{f.name} 中 {len(L)} 列数据可由伪随机数复现",
            "\n".join(f"列“{cc.name}”（n={len(cc.vals)}）↔ {hh.desc}，起始下标 {hh.offset}，|r|={abs(hh.r):.6f}，校正后 p≈1e{hh.logp:.0f}" for cc, hh in L[:12])
            + f"\n对照：{ctl['wrong_seed_n']} 个错误种子最大 |r|={ctl['wrong_seed_max_r']:.2f}",
            location=str(f), benign="该文件是公开声明的仿真数据 / 随机初始化 / 数据划分索引。",
            action="若为仿真数据，在论文与文件名中明确标注；若应为实测数据，说明来源并提供原始记录。",
            confidence=0.97, repro="import numpy as np\n" + prng.code_for(h.gen, h.dist, h.seed, len(c.vals), max(h.offset, 0), h.stride),
            data={"columns": [cc.name for cc, _ in L], "seeds": sorted({hh.seed for _, hh in L})}, key=str(f.name)))


@check("numeric.data_sanity", "源数据的复制/键入/精度异常")
def data_sanity(prj: Project, res: CheckResult):
    _need(prj)
    cols = _columns(prj, res)
    res.stats["columns"] = len(cols)
    byfile: dict[Path, list[Column]] = {}
    for c in cols:
        byfile.setdefault(c.file, []).append(c)
    for f, cs in byfile.items():
        if SYN.search(f.name):
            res.findings.append(Finding("numeric.data_sanity", Severity.HIGH, f"数据文件名含占位/模拟字样：{f.name}", str(f), location=str(f),
                                        benign="单元测试或已声明的仿真数据。", action="确认论文结果未使用该文件；移出归档目录或在文中声明。", confidence=0.8,
                                        key=f"name|{f.name}"))
        val = [c for c in cs if not _is_index(c)]
        for c in val:
            n = len(c.vals)
            # 1) 大段逐值重复
            if n >= 40 and len(np.unique(c.vals)) > 0.3 * n:
                b = _repeat_block(c.vals)
                if b:
                    i, j, L = b
                    res.findings.append(Finding(
                        "numeric.data_sanity", Severity.HIGH, f"{f.name} 列“{c.name}”有整段复制的数据",
                        f"第 {i + 1}–{i + L} 行与第 {j + 1}–{j + L} 行逐值相同（{L} 行）：{', '.join(f'{x:g}' for x in c.vals[i:i + min(L, 6)])} …",
                        location=str(f), benign="同一对象的重复记录；长表格式里的重复键。", action="核对原始记录，剔除误复制的行。",
                        confidence=0.85, key=f"dup|{f.name}|{c.name}"))
            # 2) 键盘连号
            if c.raw and n >= 10:
                dg = [m.group(1) for s in c.raw[:5000] if (m := re.search(r"\.\d*?(\d{3})$", s))]
                if len(dg) >= 10:
                    k = sum(d in SEQS for d in dg)
                    p = float(stats.binom.sf(k - 1, len(dg), len(SEQS) / 1000))
                    if k >= 5 and p < 1e-9:
                        res.findings.append(Finding(
                            "numeric.data_sanity", Severity.HIGH, f"{f.name} 列“{c.name}”末三位出现过多连号",
                            f"{k}/{len(dg)} 个数以 123/456/789 等结尾，p={p:.1e}。例：{', '.join(c.raw[:8])}", location=str(f),
                            benign="循环小数（如 1/81=0.012345679…）或量化步长导致。", action="核对这些数值的来源日志。", confidence=0.75,
                            key=f"seq|{f.name}|{c.name}"))
            # 3) 精度混杂
            if c.raw and n >= 30:
                d = np.array([len(s.split(".")[1]) if "." in s and "e" not in s.lower() else 0 for s in c.raw])
                hi = np.median(d)
                if hi >= 6:
                    lo = np.where(d <= 3)[0]
                    exp = n * 1e-2
                    if 3 <= len(lo) <= 0.4 * n and len(lo) > 3 * exp + 2:
                        res.findings.append(Finding(
                            "numeric.data_sanity", Severity.MEDIUM, f"{f.name} 列“{c.name}”混有低精度数值",
                            f"多数数值有 {hi:.0f} 位小数，但 {len(lo)}/{n} 个只有 ≤3 位（行 {', '.join(map(str, lo[:12] + 1))}）："
                            f"{', '.join(c.raw[i] for i in lo[:8])}", location=str(f), benign="截断到上下限；混合了不同来源的日志。",
                            action="说明这些数值是否为手工填写。", confidence=0.6, key=f"prec|{f.name}|{c.name}"))
        # 4) 列间固定关系
        seen = 0
        for a in range(len(val)):
            for b in range(a + 1, min(len(val), a + 40)):
                x, y = val[a].vals, val[b].vals
                if len(x) != len(y) or len(x) < 12 or np.std(x) == 0 or np.std(y) == 0 or len(np.unique(x)) < 8 or seen >= 5:
                    continue
                dd = y - x
                sc = np.std(x)
                if np.array_equal(x, y):
                    kind = "完全相同"
                elif np.ptp(dd) < 1e-9 * max(sc, 1e-9) + 1e-12:
                    kind = f"恒差 {dd[0]:g}"
                elif np.all(np.abs(x) > 1e-12) and np.ptp(y / x) < 1e-9:
                    kind = f"恒比 {y[0] / x[0]:g}"
                else:
                    continue
                seen += 1
                res.findings.append(Finding(
                    "numeric.data_sanity", Severity.MEDIUM, f"{f.name} 两列{kind}", f"“{val[a].name}” 与 “{val[b].name}”，n={len(x)}",
                    location=str(f), benign="单位换算或同一指标的两种写法。", action="若代表不同方法/实验，请给出各自的原始日志。", confidence=0.7,
                    key=f"rel|{f.name}|{val[a].name}|{val[b].name}"))


def _repeat_block(v: np.ndarray, minlen: int = 8):
    """最长的不重叠重复段（长度 ≥ minlen，且段内数值有区分度）。"""
    pos: dict[tuple, int] = {}
    best = None
    for i in range(len(v) - minlen + 1):
        w = v[i:i + minlen]
        d = np.diff(w)
        if len(np.unique(w)) < minlen * 0.75 or np.all(d >= 0) or np.all(d <= 0):      # 单调段多为坐标/时间网格
            continue
        k = tuple(w)
        if k in pos and i - pos[k] >= minlen:
            j = pos[k]
            L = minlen
            while i + L < len(v) and j + L < i and v[i + L] == v[j + L]:
                L += 1
            if best is None or L > best[2]:
                best = (j, i, L)
        else:
            pos.setdefault(k, i)
    return best if best and math.isfinite(best[2]) else None
