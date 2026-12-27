"""代码审计：随机数流入图表/指标、占位残留、硬编码结果、数据泄露、挑种子、篡改指标、密钥泄露。

用 Python AST 做轻量污点分析，而不是只 grep "np.random"——正常代码里到处都是随机数，
真正的问题是"随机数最终变成了论文里的结果"。
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from ..context import CODE_EXT, CODE_UNREAD, Project, walk_files
from ..models import CheckResult, Finding, Severity
from ..registry import Skip, check
from ..tables import all_tables

VALUE_RNG = {"normal", "randn", "rand", "random", "uniform", "standard_normal", "gauss", "normalvariate", "lognormal", "beta", "gamma",
             "exponential", "laplace", "standard_t", "poisson", "binomial", "triangular", "random_sample", "ranf", "logistic", "gumbel",
             "weibull", "betavariate", "standard_exponential", "multivariate_normal"}
PLOT_FN = {"plot", "scatter", "bar", "barh", "errorbar", "fill_between", "hist", "boxplot", "violinplot", "semilogy", "semilogx", "loglog",
           "step", "stem", "imshow", "heatmap", "lineplot", "scatterplot", "barplot", "stripplot", "swarmplot", "kdeplot", "pcolormesh", "contourf"}
PASS_ATTR = {"mean", "std", "sum", "cumsum", "cumprod", "clip", "reshape", "astype", "copy", "tolist", "numpy", "round", "flatten", "ravel",
             "max", "min", "rolling", "ewm", "T", "sort_values", "values", "to_numpy", "abs", "item", "transpose", "squeeze"}
PASS_FN = {"abs", "min", "max", "sum", "list", "tuple", "sorted", "float", "round", "zip", "enumerate", "gaussian_filter1d", "savgol_filter",
           "Series", "DataFrame", "array", "asarray", "map", "dict", "smooth", "moving_average", "ema", "lfilter"}
METRIC = re.compile(r"(?i)(^|_)(acc(uracy)?|f1|auc|auroc|bleu|rouge|scores?|results?|metrics?|recall|precision|success(_rate)?|mrr|ndcg|map|iou|"
                    r"psnr|ssim|fid|perplexity|ppl|win_?rate|reward|error_rate|wer)(_|$|\d)")
MOCK = re.compile(r"(?i)\b(?:mock(?:ed|_data|_results?)?|dummy(?:_data|_results?)?|fake(?:_data|_results?)?|placeholder|made[- ]up|fabricat\w+|"
                  r"hard[- ]?cod\w+|cherry[- ]?pick\w*|stub(?:bed)? (?:data|result))\b|占位|假数据|模拟数据|编造|写死|凑数|随便填|示意数据")
TODO = re.compile(r"\b(?:TODO|FIXME|XXX|HACK)\b")
SECRET = [("OpenAI/Anthropic 类密钥", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{24,}")), ("AWS 密钥", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
          ("GitHub 令牌", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}")), ("HuggingFace 令牌", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
          ("私钥", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"))]
VENDOR = re.compile(r"(?i)(^|/)(third_party|vendor|external)/")
TESTDIR = re.compile(r"(?i)(^|/)(tests?|examples?|docs?)/")


class Src:
    """一个源文件；notebook 会拼接代码单元并保留 单元号:行号 映射。"""

    def __init__(self, path: Path, root: Path):
        self.path = path
        self.rel = str(path.relative_to(root)) if path != root else path.name
        self.cellmap: list[str] = []
        t = path.read_text(errors="replace")
        if path.suffix == ".ipynb":
            out = []
            for i, c in enumerate(json.loads(t).get("cells", [])):
                if c.get("cell_type") != "code":
                    continue
                src = c.get("source", "")
                src = src if isinstance(src, str) else "".join(src)
                for k, line in enumerate(src.split("\n")):
                    out.append("pass  # " + line if re.match(r"\s*[%!]", line) else line)
                    self.cellmap.append(f"cell {i + 1} 行 {k + 1}")
            t = "\n".join(out)
        self.text = t
        self.lines = t.split("\n")
        # 只有真正的单元测试与第三方代码才不审计；eval_test.py、tests/plot.py 这类仍要查
        self.testy = bool(VENDOR.search(self.rel) or TESTDIR.search(self.rel) and not re.search(r"savefig|to_csv|to_latex|json\.dump", t)
                          or re.search(r"(^|/)(test_[^/]*|[^/]*_test|conftest)\.py$", self.rel) and re.search(r"(?m)^\s*def test_|^\s*(import|from) (pytest|unittest)", t))
        self.tree = None
        if path.suffix in {".py", ".ipynb"}:
            try:
                self.tree = ast.parse(t)
            except (SyntaxError, ValueError):
                pass

    def loc(self, line: int) -> str:
        return f"{self.rel}:{self.cellmap[line - 1] if self.cellmap and line <= len(self.cellmap) else line}"

    def snip(self, line: int, k: int = 0) -> str:
        return "\n".join(x.rstrip()[:180] for x in self.lines[max(0, line - 1 - k):line + k])


MAX_SRC = 3 << 20


def sources(prj: Project, res: CheckResult | None = None) -> list[Src]:
    """全部源文件。没读进来的文件写入 res，检查状态随之变为“没有查全”。"""
    c = prj.__dict__.get("_src")
    if c is None:
        if not prj.code:
            raise Skip("未提供论文代码（code:）")
        c, lost = [], []
        for f in walk_files(prj.code, CODE_EXT | CODE_UNREAD, skipped=(sk := [])):
            rel, ext = str(f.relative_to(prj.code)) if f != prj.code else f.name, f.suffix.lower()
            if ext in CODE_UNREAD:
                lost.append(f"{rel}（不支持 {ext}）")
                continue
            if f.stat().st_size > MAX_SRC and ext in {".json", ".yaml", ".yml", ".toml"}:
                continue                                            # 大体积 json 是数据，由源数据检查负责
            if f.stat().st_size > (200 << 20 if ext == ".ipynb" else MAX_SRC):
                lost.append(f"{rel}（过大）")
                continue
            try:
                x = Src(f, prj.code)
            except (ValueError, OSError, AttributeError) as e:
                if ext != ".json":
                    lost.append(f"{rel}（无法读取：{type(e).__name__}）")
                continue
            c.append(x)
            if ext in {".py", ".ipynb"} and x.tree is None and x.text.strip() and not VENDOR.search(x.rel):
                lost.append(f"{rel}（Python 3 语法无法解析）")
        lost += [f"{p.name}（{w}）" for p, w in sk]
        prj.__dict__["_src"], prj.__dict__["_src_lost"] = c, lost
    lost = prj.__dict__["_src_lost"]
    if not c:
        raise Skip("code: 目录中没有能读取的源码文件" + (f"；{len(lost)} 个未读：{'、'.join(lost[:5])}" if lost else ""))
    if res is not None:
        nt = [x.rel for x in c if x.testy]
        res.stats.update(files=len(c), unread=len(lost), not_audited=len(nt))
        if lost:
            res.status, res.note = "partial", f"{len(lost)} 个代码文件没有审计：{'、'.join(lost[:8])}" + ("……" if len(lost) > 8 else "")
        elif nt:
            res.note = f"按单元测试/第三方代码跳过 {len(nt)} 个文件：{'、'.join(nt[:5])}" + ("……" if len(nt) > 5 else "")
    return c


def dotted(n) -> str:
    if isinstance(n, ast.Attribute):
        return dotted(n.value) + "." + n.attr
    return n.id if isinstance(n, ast.Name) else ""


class Taint(ast.NodeVisitor):
    """追踪"由随机数构造的数值"流向绘图函数或指标变量。"""

    def __init__(self, src: Src):
        self.s = src
        self.rng: set[str] = set()
        self.t: dict[str, int] = {}             # 变量 → 污染起点行
        self.fn: dict[str, int] = {}            # 返回污染值的本地函数
        self.plots: list[tuple[int, int, str]] = []
        self.metrics: list[tuple[int, str]] = []

    def is_rng_call(self, n) -> bool:
        if not isinstance(n, ast.Call):
            return False
        d = dotted(n.func)
        if not d:
            return False
        head, _, last = d.rpartition(".")
        if last not in VALUE_RNG:
            return False
        if any(k.arg == "size" and isinstance(k.value, ast.Constant) and k.value.value == 0 for k in n.keywords):
            return False
        return head in {"np.random", "numpy.random", "random", "torch", "jax.random", "stats.norm"} or head in self.rng or "random" in head or \
            head.lower().endswith("rng")

    def origin(self, n) -> int | None:
        """表达式若携带随机值，返回起点行号。"""
        if n is None or isinstance(n, ast.Constant):
            return None
        if isinstance(n, ast.Name):
            return self.t.get(n.id)
        if isinstance(n, ast.Call):
            if self.is_rng_call(n):
                return n.lineno
            d = dotted(n.func)
            last = d.rpartition(".")[2] or (n.func.attr if isinstance(n.func, ast.Attribute) else "")
            if d in self.fn:
                return self.fn[d]
            args = list(n.args) + [k.value for k in n.keywords]
            if d.startswith(("np.", "numpy.", "pd.", "math.", "scipy.")) and ".random." not in d or last in PASS_FN:
                return next((o for a in args if (o := self.origin(a))), None)
            if isinstance(n.func, ast.Attribute) and last in PASS_ATTR:
                return self.origin(n.func.value)
            return None
        if isinstance(n, ast.Attribute):
            return self.origin(n.value) if n.attr in PASS_ATTR else None
        if isinstance(n, ast.Subscript):
            return self.origin(n.value)
        if isinstance(n, (ast.ListComp, ast.GeneratorExp, ast.SetComp)):
            return self.origin(n.elt) or next((o for g in n.generators if (o := self.origin(g.iter))), None)
        if isinstance(n, ast.DictComp):
            return self.origin(n.value)
        if isinstance(n, ast.Compare):
            return None
        return next((o for c in ast.iter_child_nodes(n) if isinstance(c, ast.expr) and (o := self.origin(c))), None)

    def _bind(self, tgt, o, line):
        if isinstance(tgt, (ast.Tuple, ast.List)):
            for e in tgt.elts:
                self._bind(e, o, line)
            return
        base = tgt
        while isinstance(base, (ast.Subscript, ast.Attribute)):
            base = base.value
        if isinstance(base, ast.Name):
            if o:
                self.t[base.id] = o
                nm = base.id
                if isinstance(tgt, ast.Subscript) and isinstance(tgt.slice, ast.Constant):
                    nm = str(tgt.slice.value)
                if METRIC.search(nm):
                    self.metrics.append((line, nm))
            elif base is tgt:
                self.t.pop(base.id, None)

    def visit_Assign(self, n):
        self.visit(n.value)
        d = dotted(n.value.func) if isinstance(n.value, ast.Call) else ""
        if d.endswith(("default_rng", "RandomState", "Generator")) or d == "random.Random":
            self.rng |= {t.id for t in n.targets if isinstance(t, ast.Name)}
            return
        o = self.origin(n.value)
        for t in n.targets:
            self._bind(t, o, n.lineno)

    def visit_AnnAssign(self, n):
        if n.value:
            self._bind(n.target, self.origin(n.value), n.lineno)

    def visit_AugAssign(self, n):
        o = self.origin(n.value)
        if o:
            self._bind(n.target, o, n.lineno)

    def visit_FunctionDef(self, n):
        saved = dict(self.t)
        for b in n.body:
            self.visit(b)
        for r in ast.walk(n):
            if isinstance(r, ast.Return) and r.value is not None and (o := self.origin(r.value)):
                self.fn[n.name] = o
        self.t = saved

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_For(self, n):
        if o := self.origin(n.iter):
            self._bind(n.target, o, n.lineno)
        for b in n.body + n.orelse:
            self.visit(b)

    def visit_Call(self, n):
        if isinstance(n.func, ast.Attribute):
            a = n.func.attr
            # list.append(随机值)
            if a in {"append", "extend"} and isinstance(n.func.value, ast.Name) and n.args and (o := self.origin(n.args[0])):
                self._bind(n.func.value, o, n.lineno)
            if a in PLOT_FN:
                args = [(i, x) for i, x in enumerate(n.args)] + [(k.arg, k.value) for k in n.keywords]
                hit = [(i, o) for i, x in args if (o := self.origin(x))]
                if hit:
                    # 仅第一个位置参数（x）被污染：抖动
                    xonly = a in {"scatter", "plot"} and len(n.args) >= 2 and all(i in (0, "x") for i, _ in hit)
                    self.plots.append((n.lineno, hit[0][1], "x" if xonly else a))
        self.generic_visit(n)


def _run_taint(s: Src) -> Taint:
    t = Taint(s)
    # 两遍：让后定义的本地函数也能传播
    for _ in range(2):
        t.t, t.plots, t.metrics = {}, [], []
        t.visit(s.tree)
    return t


@check("code.random_to_result", "随机数流入图表/指标")
def random_to_result(prj: Project, res: CheckResult):
    S = sources(prj, res)
    for s in S:
        if s.path.suffix in {".m", ".r", ".R"}:
            _matlab_r(s, res)
            continue
        if s.path.suffix not in {".py", ".ipynb"}:
            continue
        if s.tree is None or s.testy:
            continue
        t = _run_taint(s)
        y = [p for p in t.plots if p[2] != "x"]
        x = [p for p in t.plots if p[2] == "x"]
        if y:
            seed = next((f"第 {i + 1} 行 {line.strip()[:80]}" for i, line in enumerate(s.lines) if re.search(r"random\.seed\(|default_rng\(|RandomState\(|manual_seed\(", line)), "")
            loads = bool(re.search(r"read_csv|read_json|json\.load|np\.load|pickle\.load|wandb|EventAccumulator|open\(", s.text))
            res.findings.append(Finding(
                "code.random_to_result", Severity.BLOCKER, f"{s.rel} 把随机数画成了图",
                "\n".join(f"{s.loc(a)}: {s.snip(a).strip()}   ← 随机值来自 {s.loc(b)}: {s.snip(b).strip()}" for a, b, _ in y[:8])
                + (f"\n{seed}" if seed else "") + ("" if loads else "\n该脚本没有读取任何数据文件。"),
                location=s.loc(y[0][0]), benign="绘制示意图、噪声分布本身，或该图未进入论文。",
                action="改为从原始日志读取数据作图；若确为示意图，在图注中写明“示意/仿真”。", confidence=0.9 if not loads else 0.75, key=f"plot|{s.rel}"))
        elif x:
            res.findings.append(Finding("code.random_to_result", Severity.INFO, f"{s.rel} 散点使用了横向抖动", s.snip(x[0][0]), location=s.loc(x[0][0]),
                                        benign="strip plot 常规做法。", action="图注说明 jitter。", confidence=0.7, key=f"jit|{s.rel}"))
        if t.metrics:
            m = list(dict.fromkeys(t.metrics))
            res.findings.append(Finding(
                "code.random_to_result", Severity.BLOCKER if not y else Severity.HIGH, f"{s.rel} 用随机数生成指标/结果",
                "\n".join(f"{s.loc(a)}: {s.snip(a).strip()}" for a, _ in m[:8]), location=s.loc(m[0][0]),
                benign="随机基线、bootstrap 或显著性检验的零分布。", action="确认这些数值没有进入论文；若为随机基线请在变量名与文中写明。", confidence=0.75,
                key=f"metric|{s.rel}"))


def _matlab_r(s: Src, res):
    m = s.path.suffix == ".m"
    rnd = re.compile(r"\b(randn?|normrnd|unifrnd)\s*\(" if m else r"\b(rnorm|runif|rlnorm|rexp)\s*\(")
    plt = re.compile(r"\b(plot|scatter|errorbar|bar|histogram|semilogy)\s*\(" if m else r"\b(plot|lines|points|geom_\w+|ggplot|barplot|hist)\s*\(")
    tv: dict[str, int] = {}
    for i, line in enumerate(s.lines, 1):
        code = re.sub(r"[%#].*", "", line)
        a = re.match(r"\s*(\w+)(?:\([^)]*\)|\$\w+)?\s*(?:=|<-)\s*(.+)", code)
        if a and (rnd.search(a.group(2)) or any(re.search(rf"\b{re.escape(v)}\b", a.group(2)) for v in tv)):
            tv[a.group(1)] = tv.get(a.group(1), i)
        p = plt.search(code)
        if p and (rnd.search(code) or any(re.search(rf"\b{re.escape(v)}\b", code[p.end():]) for v in tv)):
            o = next((tv[v] for v in tv if re.search(rf"\b{re.escape(v)}\b", code[p.end():])), i)
            res.findings.append(Finding(
                "code.random_to_result", Severity.BLOCKER, f"{s.rel} 把随机数画成了图", f"{s.loc(i)}: {line.strip()[:160]}\n随机值来自 {s.loc(o)}: {s.snip(o).strip()}",
                location=s.loc(i), benign="示意图或噪声分布本身。", action="改为从原始数据读取。", confidence=0.7, key=f"plot|{s.rel}"))
            return


@check("code.placeholder", "mock/dummy/TODO 占位残留")
def placeholder(prj: Project, res: CheckResult):
    todo = []
    for s in sources(prj, res):
        if s.path.suffix in {".json"} or s.testy:
            continue
        hits = []
        for i, line in enumerate(s.lines, 1):
            if len(line) > 500:
                continue
            if MOCK.search(line) and not re.search(r"(?i)unittest|pytest|MagicMock|dummy_input|DummyOptim|dummy_param|placeholder\s*=|tf\.placeholder|add_argument|fake_quant|fake_image|fake_label|\bfake\b.*\b(real|discriminator|gan)\b|st\.\w+\(", line):
                hits.append(i)
            elif TODO.search(line):
                todo.append(f"{s.loc(i)}: {line.strip()[:120]}")
        if hits:
            strong = any(re.search(r"(?i)result|data|metric|score|acc|curve|plot|log|数据|结果|曲线", s.lines[i - 1]) for i in hits)
            res.findings.append(Finding(
                "code.placeholder", Severity.HIGH if strong else Severity.MEDIUM, f"{s.rel} 有 {len(hits)} 处占位/造数字样",
                "\n".join(f"{s.loc(i)}: {s.lines[i - 1].strip()[:160]}" for i in hits[:8]), location=s.loc(hits[0]),
                benign="单元测试桩、随机基线、GAN 的 fake 样本。", action="逐条确认占位内容已被真实数据替换，且未进入论文。", confidence=0.65, key=f"mock|{s.rel}"))
    if todo:
        res.findings.append(Finding("code.placeholder", Severity.LOW, f"{len(todo)} 处 TODO/FIXME", "\n".join(todo[:12]), location=todo[0].split(":")[0],
                                    benign="与结果无关的工程备忘。", action="确认没有遗漏影响结果的待办。", confidence=0.6, key="todo"))


def _paper_numbers(prj) -> dict[str, str]:
    out = {}
    for t in all_tables(prj):
        for lab, cells in t.rows:
            for c in cells:
                if c and c.is_num and c.dec >= 1 and len(re.sub(r"\D", "", f"{c.val}")) >= 3:
                    out.setdefault(f"{abs(c.val):.{c.dec}f}", f"{t.label} {lab}".strip())
                    if c.dec <= 2:
                        out.setdefault(f"{abs(c.val) / 100:.{c.dec + 2}f}", f"{t.label} {lab}".strip())
    return out


@check("code.hardcoded", "硬编码论文结果 / 篡改指标")
def hardcoded(prj: Project, res: CheckResult):
    pn = _paper_numbers(prj)
    for s in sources(prj, res):
        if s.tree is None or s.testy:
            continue
        groups = []
        for n in ast.walk(s.tree):
            if isinstance(n, (ast.List, ast.Tuple, ast.Dict)):
                kids = n.values if isinstance(n, ast.Dict) else n.elts
                nums = [k for k in kids if isinstance(k, ast.Constant) and isinstance(k.value, float)]
                m = [(k, pn[r]) for k in nums if (r := (ast.get_source_segment(s.text, k) or "").rstrip("0") or "x") and
                     (r := next((q for q in ({ast.get_source_segment(s.text, k) or ""} | {f"{k.value:.{d}f}" for d in (1, 2, 3, 4)}) if q in pn and abs(float(q) - k.value) < 1e-9), None))]
                if len(m) >= 4 and len(m) >= 0.6 * len(nums):
                    groups.append((n.lineno, m))
            # acc += 0.02 / score *= 1.05 / acc = acc + 0.01
            if isinstance(n, ast.AugAssign) and isinstance(n.op, (ast.Add, ast.Sub, ast.Mult)) and isinstance(n.value, ast.Constant) \
                    and isinstance(n.value.value, float) and METRIC.search(_name(n.target)) and n.value.value not in (0.0, 1.0, 100.0, 0.5):
                _tamper(res, s, n.lineno)
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.BinOp) and isinstance(n.value.right, ast.Constant) and \
                    isinstance(n.value.right.value, float) and n.value.right.value not in (0.0, 1.0, 100.0, 0.5, 2.0) and \
                    isinstance(n.value.op, (ast.Add, ast.Mult)) and len(n.targets) == 1 and \
                    _name(n.targets[0]) == _name(n.value.left) and METRIC.search(_name(n.targets[0])):
                _tamper(res, s, n.lineno)
        if groups:
            reads = bool(re.search(r"read_csv|read_json|json\.load|np\.load|EventAccumulator", s.text))
            res.findings.append(Finding(
                "code.hardcoded", Severity.MEDIUM, f"{s.rel} 硬编码了论文表格中的数字",
                "\n".join(f"{s.loc(ln)}: {', '.join(str(k.value) for k, _ in m[:8])}  ↔ {m[0][1]}" for ln, m in groups[:8]), location=s.loc(groups[0][0]),
                benign="画图脚本手工抄录已有结果；基线引自他文。" + ("" if reads else "但该脚本未读取任何结果文件。"),
                action="改为从结果文件读取；至少在旁注明每个数字的日志来源。", confidence=0.7, key=f"hard|{s.rel}"))


def _name(n) -> str:
    if isinstance(n, ast.Name):
        return n.id
    if isinstance(n, ast.Attribute):
        return n.attr
    if isinstance(n, ast.Subscript):
        return str(n.slice.value) if isinstance(n.slice, ast.Constant) else _name(n.value)
    return ""


def _tamper(res, s, line):
    res.findings.append(Finding("code.hardcoded", Severity.BLOCKER, f"{s.rel} 对指标直接加/乘常数", s.loc(line) + ":\n" + s.snip(line, 2), location=s.loc(line),
                                benign="单位换算、奖励塑形（reward shaping）或标签平滑。", action="解释该常数的含义；若无正当理由，删除后重跑全部结果。",
                                confidence=0.7, key=f"tamper|{s.rel}|{s.snip(line).strip()[:60]}"))


SPLIT = {"train_test_split", "KFold", "StratifiedKFold", "random_split", "ShuffleSplit", "GroupKFold", "cross_val_score", "cross_validate", "GridSearchCV"}
FITTER = re.compile(r"(?i)scaler|normaliz|pca|selectk|selector|rfe|vectoriz|imput|encoder|smote|sampler|quantile|lasso|feature_sel|umap|minmax|standard")


@check("code.leakage", "数据泄露（划分前拟合 / 用测试集选模型）")
def leakage(prj: Project, res: CheckResult):
    for s in sources(prj, res):
        if s.tree is None or s.testy:
            continue
        scopes = [s.tree] + [n for n in ast.walk(s.tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        done = set()
        for sc in scopes:
            nodes = list(_own(sc))
            calls = [n for n in nodes if isinstance(n, ast.Call)]
            splits = [n.lineno for n in calls if dotted(n.func).rpartition(".")[2] in SPLIT or (dotted(n.func).endswith(".split") and "fold" in dotted(n.func).lower())]
            inst = {_name(a.targets[0]): dotted(a.value.func) for a in nodes if isinstance(a, ast.Assign) and isinstance(a.value, ast.Call)}
            for c in calls:
                if not isinstance(c.func, ast.Attribute) or c.func.attr not in {"fit", "fit_transform", "fit_resample"} or not c.args:
                    continue
                recv = dotted(c.func.value) or (dotted(c.func.value.func) if isinstance(c.func.value, ast.Call) else "")
                what = f"{recv} {inst.get(recv, '')}"
                arg = " ".join(x.id for a in c.args for x in ast.walk(a) if isinstance(x, ast.Name))
                if re.search(r"(?i)(^|[_\s])(x_?)?test(_|$|\s|x)|x_te\b|\btest_", arg) and not re.search(r"(?i)train", arg) and c.lineno not in done:
                    done.add(c.lineno)
                    res.findings.append(Finding("code.leakage", Severity.BLOCKER if not FITTER.search(what) else Severity.HIGH, f"{s.rel} 在测试集上拟合",
                                                s.loc(c.lineno) + ":\n" + s.snip(c.lineno, 1), location=s.loc(c.lineno),
                                                benign="测试集指的是另一个独立任务的训练数据（如 linear probe）。", action="只在训练集上 fit，对测试集仅 transform/predict。",
                                                confidence=0.85, key=f"fit_test|{s.rel}|{arg[:40]}"))
                elif FITTER.search(what) and splits and c.lineno < min(splits) and not re.search(r"(?i)train|_tr\b", arg) and c.lineno not in done:
                    if re.search(r"(?i)label_?encoder|LabelEncoder|OrdinalEncoder|LabelBinarizer", what):
                        continue
                    done.add(c.lineno)
                    res.findings.append(Finding(
                        "code.leakage", Severity.HIGH, f"{s.rel} 在划分训练/测试之前就拟合了预处理",
                        f"{s.loc(c.lineno)}: {s.snip(c.lineno).strip()}\n{s.loc(min(splits))}: {s.snip(min(splits)).strip()}", location=s.loc(c.lineno),
                        benign="划分的是与该预处理无关的数据。", action="先划分，再只用训练集拟合归一化/特征选择/过采样；用 Pipeline 包起来重跑结果。",
                        confidence=0.85, key=f"presplit|{s.rel}|{recv}"))
            # 用测试集指标挑 checkpoint / 超参
            for n in nodes:
                if isinstance(n, ast.If) and isinstance(n.test, ast.Compare) and len(n.test.ops) == 1:
                    left = " ".join(_name(x) for x in ast.walk(n.test) if isinstance(x, (ast.Name, ast.Attribute, ast.Subscript)))
                    body = " ".join(_name(t) for b in n.body for a in ast.walk(b) if isinstance(a, ast.Assign) for t in a.targets)
                    if re.search(r"(?i)test", left) and re.search(r"(?i)best|max_", left) and re.search(r"(?i)best|max_", body) and n.lineno not in done:
                        done.add(n.lineno)
                        res.findings.append(Finding(
                            "code.leakage", Severity.HIGH, f"{s.rel} 用测试集指标选择最佳模型", s.loc(n.lineno) + ":\n" + s.snip(n.lineno, 2), location=s.loc(n.lineno),
                            benign="变量名为 test 但实际是验证集；或论文明确说明报告的是 best-on-test（部分领域惯例）。",
                            action="改用验证集选模型；若沿用领域惯例，必须在论文中写明并对所有基线一致。", confidence=0.75, key=f"best_test|{s.rel}|{n.lineno}"))


def _own(sc):
    """遍历一个作用域自己的节点，不进入嵌套函数。"""
    st = list(sc.body)
    while st:
        n = st.pop(0)
        yield n
        for c in ast.iter_child_nodes(n):
            if not isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) or isinstance(sc, ast.Module) and isinstance(c, ast.ClassDef):
                st.append(c)


@check("code.cherry_pick", "挑种子 / 剔除不利样本")
def cherry_pick(prj: Project, res: CheckResult):
    pats = [
        (re.compile(r"(?i)\bbest_?seeds?\b|\bseed_?best\b|(?:max|argmax)\([^)\n]*seed|lucky"), Severity.HIGH, "按结果挑选随机种子",
         "用于分析种子方差而非报告结果。", "报告全部种子的均值±标准差，种子须事先固定。"),
        (re.compile(r"(?i)(drop|remove|exclude|skip|filter|discard|ignore)[\w\s\-]{0,20}(outlier|bad|fail(ed|ure)?|hard|wrong|incorrect|worst|unfavou?rable)[\w\s]{0,20}(sample|case|run|seed|example|task|question|data)?s?\b|剔除.{0,8}(异常|不好|失败|离群)|去掉.{0,6}(差|失败)"),
         Severity.MEDIUM, "按结果剔除样本/运行", "预先登记的排除标准，或剔除崩溃的运行。", "在论文写明排除标准、数量，并报告不排除时的结果。"),
        (re.compile(r"(?i)except[^\n]*:\s*(?:#.*)?\n\s+(?:return\s+(?:True|1(?:\.0)?)\b|(?:score|acc|reward|correct|result)\w*\s*=\s*(?:True|1(?:\.0)?)\b)"),
         Severity.HIGH, "评测异常被当成正确", "", "异常应计为失败或单独统计。"),
    ]
    for s in sources(prj, res):
        if s.testy or s.path.suffix == ".json":
            continue
        for pat, sev, name, ben, act in pats:
            hits = [s.text.count("\n", 0, m.start()) + 1 for m in pat.finditer(s.text)]
            if hits:
                res.findings.append(Finding("code.cherry_pick", sev, f"{s.rel}：{name}", "\n".join(f"{s.loc(i)}: {s.snip(i).strip()}" for i in hits[:6]),
                                            location=s.loc(hits[0]), benign=ben, action=act, confidence=0.6, key=f"{name}|{s.rel}"))


@check("code.secrets", "密钥与隐私泄露", required=False)
def secrets(prj: Project, res: CheckResult):
    for s in sources(prj, res):
        for name, pat in SECRET:
            m = pat.search(s.text)
            if m:
                i = s.text.count("\n", 0, m.start()) + 1
                res.findings.append(Finding("code.secrets", Severity.HIGH, f"{s.rel} 含有{name}", f"{s.loc(i)}: {m.group(0)[:8]}…（已打码）", location=s.loc(i),
                                            benign="已失效的示例密钥。", action="立即吊销该密钥并从代码与 git 历史中清除。", confidence=0.9, key=f"{name}|{s.rel}"))


HP = [("学习率", re.compile(r"(?i)learning rate[^.;\n]{0,30}?(\d+(?:\.\d+)?\s*(?:[×x·]\s*10\s*[−-]\s*\d+|e[−-]\d+)|0\.\d+)"), r"(?i)lr|learning_?rate"),
      ("batch size", re.compile(r"(?i)batch size[^.;\n]{0,15}?\b(\d{1,5})\b"), r"(?i)batch|bs\b"),
      ("训练轮数", re.compile(r"(?i)\b(\d{1,4}) epochs\b"), r"(?i)epoch"),
      ("LoRA rank", re.compile(r"(?i)\brank[^.;\n]{0,8}?(?:=|of)\s*(\d{1,3})\b"), r"(?i)rank|lora_r|\br\b"),
      ("temperature", re.compile(r"(?i)temperature[^.;\n]{0,15}?(\d(?:\.\d+)?)\b"), r"(?i)temp")]


@check("code.paper_match", "论文声明的超参数是否出现在代码里", required=False)
def paper_match(prj: Project, res: CheckResult):
    S = sources(prj, res)
    lines = [ln for s in S for ln in s.lines if len(ln) < 400]
    txt = prj.paper.flat_text
    miss, n = [], 0
    for name, pat, key in HP:
        cand = [ln for ln in lines if re.search(key, ln)]
        if not cand:
            continue
        nums = set()
        for ln in cand:
            for x in re.findall(r"(?<![\w.])\d+(?:\.\d+)?(?:e[+-]?\d+)?", ln, re.I):
                nums.add(float(x))
        for m in list(pat.finditer(txt))[:6]:
            v = re.sub(r"\s", "", m.group(1)).replace("−", "-")
            q = re.match(r"([\d.]+)[×x·]10-(\d+)", v)
            try:
                val = float(q.group(1)) * 10 ** -int(q.group(2)) if q else float(v)
            except ValueError:
                continue
            n += 1
            if not any(abs(val - k) <= 1e-9 + 1e-6 * abs(val) for k in nums):
                miss.append(f"{name} = {m.group(1)}  ← “…{txt[max(0, m.start() - 40):m.end() + 30]}…”")
    res.stats["hyperparameters"] = n
    if miss:
        res.findings.append(Finding("code.paper_match", Severity.MEDIUM, f"论文中的 {len(miss)} 个超参数在代码/配置里找不到", "\n".join(dict.fromkeys(miss)), location="代码",
                                    benign="通过命令行传入（请归档启动脚本）；描述的是他人方法的设置。", action="补齐配置文件或更正论文描述。", confidence=0.55, key="hp"))
