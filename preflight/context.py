"""审核对象：论文 PDF / LaTeX 源码 / 代码 / 数据 / 日志，以及 preflight.yaml 配置。"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

import pymupdf
import yaml

pymupdf.TOOLS.mupdf_display_errors(False)
pymupdf.TOOLS.mupdf_display_warnings(False)

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "env", "site-packages", ".idea",
             ".vscode", ".ipynb_checkpoints", ".preflight", "wandb", ".mypy_cache", ".pytest_cache"}

CODE_EXT = {".py", ".ipynb", ".m", ".r", ".jl", ".sh", ".yaml", ".yml", ".json", ".toml"}
CODE_UNREAD = {".mlx", ".nb", ".rmd", ".qmd", ".do", ".sas", ".sps"}          # 分析脚本，但本工具读不了


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def walk_files(root: Path, exts: set[str] | None = None, max_bytes: int | None = None, skip=SKIP_DIRS, skipped: list | None = None, _seen: frozenset = frozenset()):
    """确定性顺序遍历，跟随符号链接（防环）。没有交出去的文件连同原因记入 skipped，供覆盖检查如实报告。"""
    note = (lambda p, why: skipped.append((p, why))) if skipped is not None else (lambda p, why: None)
    if root.is_file():
        if exts is None or root.suffix.lower() in exts:
            if max_bytes is None or root.stat().st_size <= max_bytes:
                yield root
            else:
                note(root, f"超过 {max_bytes >> 20} MB")
        return
    real = root.resolve()
    if real in _seen:
        return
    try:
        entries = sorted(root.iterdir())
    except OSError as e:
        note(root, f"目录无法读取（{type(e).__name__}）")
        return
    for p in entries:
        if p.is_dir():
            # env/ 在强化学习代码里常是源码目录，只有真正的虚拟环境才跳过
            if p.name in skip and (p.name not in ("env", "venv", ".venv") or (p / "pyvenv.cfg").exists()):
                continue
            yield from walk_files(p, exts, max_bytes, skip, skipped, _seen | {real})
        elif not p.exists():
            note(p, "符号链接已失效")
        elif exts is None or p.suffix.lower() in exts:
            if max_bytes is None or p.stat().st_size <= max_bytes:
                yield p
            else:
                note(p, f"超过 {max_bytes >> 20} MB")


@dataclass
class Paper:
    pdf: Path | None = None
    tex: Path | None = None      # .tex 主文件或目录

    @cached_property
    def doc(self) -> pymupdf.Document | None:
        if not self.pdf:
            return None
        with open(self.pdf, "rb") as f:
            head = f.read(1024)
            f.seek(max(0, self.pdf.stat().st_size - 4096))
            tail = f.read()
        if b"%PDF-" not in head:
            raise ValueError(f"{self.pdf.name} 不是 PDF 文件")
        try:
            d = pymupdf.open(self.pdf)
        except Exception as e:
            raise ValueError(f"PDF 无法打开（文件可能下载/导出不完整）：{e}") from e
        if d.needs_pass:
            raise ValueError("PDF 设有打开密码，请导出不加密的版本再审核")
        if b"%%EOF" not in tail or not len(d):
            raise ValueError("PDF 文件不完整（缺少 %%EOF 结尾），请重新导出后再审核")
        return d

    @cached_property
    def pages(self) -> list[str]:
        return [p.get_text("text", sort=False) for p in self.doc] if self.doc else []

    @cached_property
    def text(self) -> str:
        return "\n\f\n".join(self.pages)

    @property
    def sha256(self) -> str:          # 不缓存：网页长时间开着时，论文可能已被替换
        return sha256_file(self.pdf) if self.pdf else ""

    @cached_property
    def ref_page(self) -> int:
        """参考文献起始页（0-based）；找不到则返回页数。"""
        for i in range(len(self.pages) - 1, -1, -1):
            if re.search(r"(?mi)^\s*(\d+\.?\s*)?(references|bibliography|参考文献)\s*$", self.pages[i]):
                return i
        return len(self.pages)

    @cached_property
    def body_text(self) -> str:
        """正文（到参考文献标题为止）。"""
        i = self.ref_page
        out = self.pages[:i]
        if i < len(self.pages):
            out.append(re.split(r"(?mi)^\s*(?:\d+\.?\s*)?(?:references|bibliography|参考文献)\s*$", self.pages[i])[0])
        return "\n\f\n".join(out)

    @cached_property
    def flat_text(self) -> str:
        """去断词、合并空白，用于核对"引用的原文是否真的存在"。"""
        t = re.sub(r"-\n(?=[a-z])", "", self.text)
        return re.sub(r"\s+", " ", t)

    @cached_property
    def tex_files(self) -> dict[Path, str]:
        if not self.tex:
            return {}
        root = self.tex if self.tex.is_dir() else self.tex.parent
        return {p: p.read_text(errors="replace") for p in walk_files(root, {".tex"})}

    @cached_property
    def tex_inlined(self) -> dict[Path, str]:
        """展开 \\input / \\include 后的源码；被引入的文件不再单独列出。"""
        T = {p.resolve(): t for p, t in self.tex_files.items()}
        used: set[Path] = set()

        def exp(p: Path, depth=0) -> str:
            def sub(m):
                n = m.group(1).strip()
                for base in dict.fromkeys((p.parent, *(q.parent for q in roots))):
                    for q in (base / n, base / f"{n}.tex"):
                        q = q.resolve()
                        if q in T and q != p and depth < 8:
                            used.add(q)
                            return exp(q, depth + 1)
                return m.group(0)
            return re.sub(r"(?<!\\)\\(?:input|include|subfile)\s*\{([^{}]+)\}", sub, re.sub(r"(?<!\\)%[^\n]*", "%", T[p]))
        roots = [p for p, t in T.items() if "\\documentclass" in t] or list(T)
        out = {p: exp(p) for p in roots}
        return out | {p: t for p, t in T.items() if p not in used and p not in out}

    @cached_property
    def bib_files(self) -> dict[Path, str]:
        if not self.tex:
            return {}
        root = self.tex if self.tex.is_dir() else self.tex.parent
        return {p: p.read_text(errors="replace") for p in walk_files(root, {".bib", ".bbl"})}

    def captions(self) -> list[dict[str, Any]]:
        """[(page, kind, number, text, bbox)] 图/表标题。"""
        return self._captions

    @cached_property
    def _captions(self) -> list[dict[str, Any]]:
        out = []
        if not self.doc:
            return out
        pat = re.compile(r"^\s*(Figure|Fig\.?|Table|Tab\.?|TABLE|FIGURE|FIG\.?|图|表)\s*([A-Z]?\.?\d+|[IVXL]+)\s*[:.|：\s]")
        for i, page in enumerate(self.doc):
            for b in page.get_text("blocks"):
                if b[6] != 0:
                    continue
                # 标题可能不在块首行（与图中文字粘连）
                lines = b[4].split("\n")
                for li, line in enumerate(lines):
                    m = pat.match(line + " ")
                    if m and (li == 0 or len(line) > 25):
                        kind = "Table" if m.group(1).lower().startswith(("tab", "表")) else "Figure"
                        out.append({"page": i, "kind": kind, "num": m.group(2),
                                    "text": " ".join(lines[li:]).strip()[:1200], "bbox": b[:4]})
                        break
        return out

    def nearest_caption(self, page: int, bbox, kind: str = "Figure") -> str:
        """给出该区域最可能所属的图表编号，如 'Figure 4'。"""
        best, bd = "", 1e9
        cy0, cy1 = bbox[1], bbox[3]
        cx = (bbox[0] + bbox[2]) / 2
        for c in self.captions():
            if c["page"] != page or c["kind"] != kind:
                continue
            x0, y0, x1, y1 = c["bbox"]
            # 图注通常在图下方，表题通常在上方
            gap = (y0 - cy1) if kind == "Figure" else (cy0 - y1)
            d = gap if gap >= -5 else 400 - gap
            if not (x0 - 20 <= cx <= x1 + 20):
                d += 150
            if d < bd:
                bd, best = d, f"{kind} {c['num']}"
        return best

    def caption_text(self, loc: str) -> str:
        """由 "p.4 Figure 4" 取回图注全文。"""
        m = re.search(r"(Figure|Table) (\S+)$", loc)
        return " ".join(c["text"] for c in self.captions() if m and c["kind"] == m.group(1) and c["num"] == m.group(2))

    def loc(self, page: int, bbox=None, kind="Figure") -> str:
        s = f"p.{page + 1}"
        if bbox is not None:
            cap = self.nearest_caption(page, bbox, kind)
            if cap:
                s += f" {cap}"
        return s


@dataclass
class Project:
    paper: Paper
    code: Path | None = None
    data: list[Path] = field(default_factory=list)
    logs: list[Path] = field(default_factory=list)
    gallery: list[Path] = field(default_factory=list)     # 组内历史图库 / 历史论文
    offline: bool = False
    llm: str = "none"                                     # none | claude | codex | openai:<model> | auto
    llm_model: str = ""
    workdir: Path = Path(".preflight")
    config: dict[str, Any] = field(default_factory=dict)
    scope: str = "full"                                   # full | pdf（只审 PDF，代码与数据由作者在清单中确认）

    @classmethod
    def load(cls, path: Path, **overrides) -> "Project":
        """path 可以是 PDF、包含 preflight.yaml 的目录，或 yaml 文件本身。"""
        path = Path(path).expanduser().resolve()
        cfg: dict[str, Any] = {}
        root = path.parent
        if path.is_dir():
            root = path
            y = path / "preflight.yaml"
            if not y.exists():
                raise FileNotFoundError(f"{path} 下没有 preflight.yaml；请先运行 `preflight init {path}`")
            cfg = yaml.safe_load(y.read_text()) or {}
        elif path.suffix in {".yaml", ".yml"}:
            cfg = yaml.safe_load(path.read_text()) or {}
            if path.name != "preflight.yaml":              # 另起的配置文件用独立台账，不能借用正式配置下的签名
                cfg.setdefault("workdir", str(root / f".preflight-{path.stem}"))
        elif path.suffix.lower() == ".pdf":
            y = root / "preflight.yaml"
            c0 = (yaml.safe_load(y.read_text()) or {}) if y.exists() else {}
            if c0.get("pdf") and (root / str(c0["pdf"])).resolve() == path:
                cfg = c0                                   # 目录里已有正式配置：按它来，不能绕过
            else:
                cfg = {"pdf": str(path)} | ({"workdir": str(root / f".preflight-{path.stem}")} if y.exists() else {})
        else:
            raise ValueError(f"无法识别的输入：{path}")
        for k, v in overrides.items():
            if v not in (None, [], ""):
                cfg[k] = v

        def rp(v):
            if not v:
                return None
            q = Path(str(v)).expanduser()
            q = q if q.is_absolute() else root / q
            if not q.exists():
                raise FileNotFoundError(f"preflight.yaml 中的路径不存在：{q}")
            return q

        def rps(v):
            v = v if isinstance(v, list) else [v] if v else []
            return [rp(x) for x in v]

        paper = Paper(pdf=rp(cfg.get("pdf")), tex=rp(cfg.get("tex")))
        if not paper.pdf:
            raise ValueError("必须提供论文 PDF（pdf: ...）")
        wd = cfg.get("workdir")
        if cfg.get("scope", "full") not in ("full", "pdf"):
            raise ValueError("scope 只能是 full 或 pdf")
        return cls(paper=paper, code=rp(cfg.get("code")), data=rps(cfg.get("data")), logs=rps(cfg.get("logs")),
                   gallery=rps(cfg.get("gallery")), offline=bool(cfg.get("offline", False)),
                   llm=str(cfg.get("llm", "none")), llm_model=str(cfg.get("llm_model", "") or ""),
                   workdir=Path(wd).expanduser() if wd else root / ".preflight", config=cfg, scope=str(cfg.get("scope", "full")))
