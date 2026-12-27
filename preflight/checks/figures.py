"""图像完整性：重复/翻转/裁剪复用、AIGC 元数据、图中文字乱码、与历史图库比对。"""
from __future__ import annotations

import gzip
import hashlib
import os
import io
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from ..context import Paper, Project, walk_files
from ..models import CheckResult, Finding, Severity
from ..registry import Skip, check

IMG_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
cv2.setNumThreads(4)


@dataclass(eq=False)                     # 含像素数组，按值比较会因尺寸不同而报错
class Img:
    src: str                       # 来源文件
    page: int
    label: str                     # "p.3 Figure 2"
    px: np.ndarray                 # 灰度
    md5: str
    bbox: tuple = (0, 0, 0, 0)
    photo: bool = False            # 照片/显微图类（相对图表、文字截图）
    part: str = ""
    raw: bytes = b""
    kp: object = None
    color: np.ndarray | None = field(default=None, repr=False)
    mirror: object = None
    box: tuple = ()                # 在原图中的位置，用来排除“整块”与它自己的一角相比


def _is_photo(g: np.ndarray) -> bool:
    """图表/文字截图的特征是大面积纯色背景；照片则灰度分布分散。"""
    h = np.bincount((g >> 2).ravel(), minlength=64) / g.size
    return bool(np.sort(h)[-2:].sum() < 0.42 and g.std() > 12)


def pdf_images(paper: Paper, min_side=60) -> list[Img]:
    out, seen = [], set()
    doc = paper.doc
    for pno, page in enumerate(doc):
        for info in page.get_images(full=True):
            xref = info[0]
            rects = page.get_image_rects(xref)
            if not rects or (pno, xref) in seen:
                continue
            seen.add((pno, xref))
            r = rects[0]
            if r.width < 18 or r.height < 18:
                continue
            try:
                d = doc.extract_image(xref)
                a = cv2.imdecode(np.frombuffer(d["image"], np.uint8), cv2.IMREAD_COLOR)
            except Exception:
                continue
            if a is None or min(a.shape[:2]) < min_side:
                continue
            g = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
            if g.std() < 4:
                continue
            m = max(g.shape)
            if m > 1600:
                k = 1600 / m
                g = cv2.resize(g, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
                a = cv2.resize(a, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
            out.append(Img(str(paper.pdf), pno, paper.loc(pno, tuple(r)), g, hashlib.md5(d["image"]).hexdigest(), tuple(r), _is_photo(g), raw=d["image"], color=a))
    return out


def split_panels(im: Img) -> list[Img]:
    """按近纯色（白/黑）间隔把拼图切成子图。"""
    g = im.px
    parts, whole = [], []

    def cut(y0, y1, x0, x1, depth):
        sub = g[y0:y1, x0:x1]
        if depth < 4 and min(sub.shape) >= 80:
            for ax in (0, 1):
                v = sub.std(axis=1 - ax)
                m = sub.mean(axis=1 - ax)
                gap = (v < 3) & ((m > 235) | (m < 12))
                segs, st = [], None
                for i, z in enumerate(np.r_[gap, True]):
                    if not z and st is None:
                        st = i
                    elif z and st is not None:
                        if i - st >= 48:
                            segs.append((st, i))
                        st = None
                if len(segs) >= 2:
                    if depth and _is_photo(sub):          # 照片里的黑/白边会被误当成间隔：没切开的整块也参加比对
                        whole.append((y0, y1, x0, x1))
                    for a, b in segs:
                        cut(*((y0 + a, y0 + b, x0, x1) if ax == 0 else (y0, y1, x0 + a, x0 + b)), depth + 1)
                    return
        if min(sub.shape) >= 48:
            parts.append((y0, y1, x0, x1))
    cut(0, g.shape[0], 0, g.shape[1], 0)
    if len(parts) < 2:
        return [im]
    out = []
    for k, (a, b, c, d) in enumerate(parts[:60] + whole[:20]):
        s = g[a:b, c:d]
        # 去掉残余白边
        out.append(Img(im.src, im.page, im.label, s, hashlib.md5(s.tobytes()).hexdigest(), im.bbox, _is_photo(s), f"子图{k + 1}(x{c}-{d},y{a}-{b})", box=(id(im), a, b, c, d)))
    return out


def _phash(g: np.ndarray) -> np.ndarray:
    s = cv2.resize(g, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    d = cv2.dct(s)[:9, :9].ravel()[1:65]
    return d > np.median(d)


def _dihedral(g):
    for f in (False, True):
        h = g[:, ::-1] if f else g
        for k in range(4):
            yield (("水平翻转" if f else "") + (f"旋转{90 * k}°" if k else "")) or "原样", np.ascontiguousarray(np.rot90(h, k))


def ncc(a, b) -> float:
    s = (128, 128)
    a = cv2.resize(a, s, interpolation=cv2.INTER_AREA).astype(np.float32)
    b = cv2.resize(b, s, interpolation=cv2.INTER_AREA).astype(np.float32)
    a -= a.mean()
    b -= b.mean()
    return float((a * b).sum() / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-6))


def _sift(im: Img):
    if im.kp is None:
        g = im.px
        k = 900 / max(g.shape)
        im.kp = cv2.SIFT_create(nfeatures=1500).detectAndCompute(cv2.resize(g, None, fx=k, fy=k) if k < 1 else g, None)
    return im.kp


def _agree(a: Img, b: Img, M, P) -> bool:
    """对齐后匹配区域的灰度是否真的一致：同一版式、数值不同的热图或表格截图只是文字和网格对得上。"""
    A, B = (cv2.resize(g, None, fx=k, fy=k) if (k := 900 / max(g.shape)) < 1 else g for g in (a.px, b.px))      # 与 _sift 的坐标一致
    h, w = A.shape
    W = cv2.GaussianBlur(cv2.warpAffine(B, M, (w, h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP), (0, 0), 2)
    (x0, y0), (x1, y1) = np.maximum(P.min(0), 0).astype(int), P.max(0).astype(int) + 1
    u, v = cv2.GaussianBlur(A, (0, 0), 2)[y0:y1, x0:x1].astype(float).ravel(), W[y0:y1, x0:x1].astype(float).ravel()
    return u.size < 400 or min(u.std(), v.std()) < 1e-6 or float(np.corrcoef(u, v)[0, 1]) > 0.75


def partial_match(a: Img, b: Img):
    """SIFT + RANSAC：检测裁剪/缩放/旋转后的局部复用。返回 (内点数, 变换描述)。"""
    best = (0, "")
    ka, da = _sift(a)
    if da is None or len(ka) < 25:
        return best
    for flip in (False, True):
        if flip:
            if b.mirror is None:                       # 镜像特征只算一次
                b.mirror = Img(b.src, b.page, b.label, np.ascontiguousarray(b.px[:, ::-1]), "")
            kb, db = _sift(b.mirror)
        else:
            kb, db = _sift(b)
        if db is None or len(kb) < 25:
            continue
        m = [p[0] for p in cv2.BFMatcher().knnMatch(da, db, k=2) if len(p) == 2 and p[0].distance < 0.7 * p[1].distance]
        if len(m) < 20:
            continue
        P = np.float32([ka[x.queryIdx].pt for x in m])
        Q = np.float32([kb[x.trainIdx].pt for x in m])
        M, inl = cv2.estimateAffinePartial2D(P, Q, ransacReprojThreshold=3.0)
        if M is None:
            continue
        inl = inl.ravel().astype(bool)
        n = int(inl.sum())
        # 内点须在两维都铺开，排除一行文字/坐标轴
        if n >= 25 and n >= 0.35 * len(m) and min(np.ptp(P[inl], axis=0)) > 0.18 * min(a.px.shape) * min(1, 900 / max(a.px.shape)):
            sc = float(np.hypot(M[0, 0], M[1, 0]))
            rot = float(np.degrees(np.arctan2(M[1, 0], M[0, 0])))
            if 0.2 < sc < 5 and n > best[0] and _agree(a, b.mirror if flip else b, M, P[inl]):
                best = (n, f"{'水平翻转，' if flip else ''}缩放 {sc:.2f}，旋转 {rot:.0f}°")
    return best


def paper_images(prj: Project) -> list[Img]:
    c = prj.__dict__.get("_imgs")
    if c is None:
        c = prj.__dict__["_imgs"] = pdf_images(prj.paper)
    return c


def _panels(imgs) -> list[Img]:
    out = []
    for im in imgs[:150]:
        out += split_panels(im)
    return out[:500]


@check("figure.duplicate", "文内图像重复/翻转/裁剪复用")
def duplicate(prj: Project, res: CheckResult):
    imgs = paper_images(prj)
    P = [p for p in _panels(imgs) if p.photo and max(p.px.shape) <= 5 * min(p.px.shape)]     # 细长条多为色条、刻度
    res.stats.update(raster_images=len(imgs), photo_panels=len(P))
    if len(P) < 2:
        res.note = "照片/显微图类栅格图不足两张，无需比对（矢量曲线由“克隆曲线”检查覆盖）。"
        return
    H = [[(n, _phash(g)) for n, g in _dihedral(p.px)] for p in P]
    hits = []
    npart = 0
    for i in range(len(P)):
        for j in range(i + 1, len(P)):
            a, b = P[i], P[j]
            if a.box and b.box and a.box[0] == b.box[0] and min(a.box[2], b.box[2]) > max(a.box[1], b.box[1]) and min(a.box[4], b.box[4]) > max(a.box[3], b.box[3]):
                continue
            if a.md5 == b.md5:
                hits.append((a, b, "逐像素相同", 1.0, "原样"))
                continue
            ra, rb = a.px.shape[0] / a.px.shape[1], b.px.shape[0] / b.px.shape[1]
            found = False
            for k, (name, h) in enumerate(H[j]):
                r = rb if k % 2 == 0 else 1 / rb
                if abs(np.log(ra / r)) < 0.12 and np.count_nonzero(H[i][0][1] != h) <= 10:
                    g = list(_dihedral(b.px))[k][1]
                    c = ncc(a.px, g)
                    if c > 0.95:
                        hits.append((a, b, "整图重复", c, name))
                        found = True
                        break
            # 局部复用较贵，仅对较大的面板
            if not found and npart < 1500 and min(a.px.shape) >= 120 and min(b.px.shape) >= 120:
                npart += 1
                n, how = partial_match(a, b)
                if n >= 40:
                    hits.append((a, b, "局部重叠", float(n), how))
    # 互相重复的图合并成一条，免得同一件事报几十遍
    root: dict[str, str] = {}

    def top(x):
        while root.setdefault(x, x) != x:
            x = root[x]
        return x
    for h in hits:
        root[top(h[0].label)] = top(h[1].label)
    comp: dict[str, list] = {}
    for h in hits:
        comp.setdefault(top(h[0].label), []).append(h)
    groups = {tuple(sorted({x.label for h in L for x in h[:2]}, key=lambda t: [int(n) for n in re.findall(r"\d+", t)])): L for L in comp.values()}
    for labs, L in groups.items():
        cross = len(labs) > 1
        trans = [h for h in L if h[4] != "原样" and not re.fullmatch(r"缩放 (0\.9\d|1\.0\d)，旋转 -?0°", h[4])]
        odd = [h for h in trans if "旋转" in h[4] and not re.search(r"旋转 -?[0-3]°", h[4]) or "翻转" in h[4]]
        cap = " ".join(prj.paper.caption_text(x) for x in labs)
        crop = any(h[2] == "局部重叠" for h in trans) and not re.search(r"(?i)zoom|enlarg|magnif|inset|close-?up|detail|region|patch|局部|放大", cap)
        sev = Severity.HIGH if odd else Severity.MEDIUM if cross or crop else Severity.LOW
        if re.search(r"(?i)augment|flipp|rotat|transformation|equivarian|crop|views? of", cap):
            sev = Severity.INFO            # 图注已说明是增强/变换演示
        res.findings.append(Finding(
            "figure.duplicate", sev, (f"{' 与 '.join(labs)}" if len(labs) <= 2 else f"{labs[0]} 等 {len(labs)} 处图") + f" 有 {len(L)} 对图像重复" + ("（经旋转/翻转）" if odd else ""),
            "\n".join(f"{a.label} {a.part} ↔ {b.label} {b.part}: {kind}（{'NCC' if kind == '整图重复' else '匹配点' if kind == '局部重叠' else '相似度'}={s:.3g}，{how}）"
                      for a, b, kind, s, how in L[:10]), location=" / ".join(labs),
            benign="同一输入图在多行/多个方法中重复展示；同一场景的不同裁剪；数据增强示意。",
            action="若两图代表不同样本/实验条件，立即核对原图；若为有意复用，在图注写明。", confidence=0.8, key="|".join(labs)))


AIGC = [
    (rb"(?i)c2pa|jumbf|contentauth", "C2PA 内容凭证"), (rb"trainedAlgorithmicMedia|compositeWithTrainedAlgorithmicMedia", "IPTC 标记：由算法生成"),
    (rb"(?i)midjourney", "Midjourney"), (rb"(?i)dall[\-\xc2\xb7\s]?e\b", "DALL·E"), (rb"(?i)stable[\s_-]?diffusion|sd-metadata|ComfyUI|AUTOMATIC1111|NovelAI|InvokeAI", "Stable Diffusion 系"),
    (rb"(?i)adobe\s?firefly", "Adobe Firefly"), (rb"(?i)gpt-image|chatgpt|openai", "OpenAI 图像"), (rb"(?i)imagen|google\s?ai|made with google ai|gemini|nano[\s-]?banana", "Google AI 图像"),
    (rb"Steps: \d+, Sampler:", "SD 生成参数")]
EDIT = [(rb"(?i)adobe photoshop", "Photoshop"), (rb"(?i)\bGIMP\b", "GIMP")]


def scan_meta(raw: bytes) -> tuple[list[str], list[str]]:
    # 只看文件头尾与元数据段，像素数据里的偶然匹配概率由较长的模式控制
    seg = raw if len(raw) < 400000 else raw[:200000] + raw[-200000:]
    return [n for p, n in AIGC if re.search(p, seg)], [n for p, n in EDIT if re.search(p, seg)]


def source_images(prj: Project) -> list[Path]:
    roots = []
    if prj.paper.tex:
        roots.append(prj.paper.tex if prj.paper.tex.is_dir() else prj.paper.tex.parent)
    roots += list(prj.data)
    return [f for r in roots for f in walk_files(r, IMG_EXT | {".pdf", ".svg"}, 100 * 1024 * 1024)
            if f.resolve() != prj.paper.pdf.resolve()][:800]


@check("figure.metadata", "图片元数据中的 AIGC / 修图痕迹")
def metadata(prj: Project, res: CheckResult):
    items = [(im.label, im.raw) for im in paper_images(prj)] + [(str(f), f.read_bytes()) for f in source_images(prj)]
    m = prj.paper.doc.metadata or {}
    res.stats.update(files=len(items), producer=m.get("producer", ""), creator=m.get("creator", ""))
    if not prj.paper.tex:
        res.note = "只检查了 PDF 内嵌图；导出 PDF 会丢弃大部分元数据，建议同时提供 LaTeX 源目录（含原始图片）。"
    for name, raw in items:
        ai, ed = scan_meta(raw)
        if ai:
            res.findings.append(Finding(
                "figure.metadata", Severity.HIGH, f"{Path(name).name if '/' in name else name} 带有 AI 生成标记", f"元数据命中：{'、'.join(ai)}", location=name,
                benign="仅用于概念示意、且已按投稿政策声明的 AI 配图。", action="实验结果图禁止使用 AI 生成；示意图须按会议政策声明。", confidence=0.85, key=f"ai|{name}"))
        elif ed:
            res.findings.append(Finding(
                "figure.metadata", Severity.LOW, f"{Path(name).name if '/' in name else name} 经 {'、'.join(ed)} 处理过", "元数据中的软件标记", location=name,
                benign="裁剪、拼版、加标注。", action="保留未处理的原图备查。", confidence=0.6, key=f"ed|{name}"))


@lru_cache(maxsize=1)
def vocab() -> frozenset:
    p = Path(__file__).parent.parent / "data" / "vocab.txt.gz"
    return frozenset(gzip.open(p, "rt").read().split()) if p.exists() else frozenset()


@lru_cache(maxsize=1)
def _ocr():
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR(intra_op_num_threads=min(4, os.cpu_count() or 1), inter_op_num_threads=1)      # 默认会占满所有核


_SHORT = frozenset("a i of to in is it by at on or as we an be if no up us he me my do so go am the and for are was not you all any can had her him his how its may new now old one our out own "
                   "per put say see set she too two use way who why yes let get got has did low top end run red big few via age day sum max min bar key log map bed car eye far off".split())


def glued(w: str, V, own) -> bool:
    """OCR 常丢空格：能完整切成词典词（短词限常用词）就不算乱码。"""
    n = len(w)
    ok = [True] + [False] * n
    for j in range(1, n + 1):
        ok[j] = any(ok[i] and (w[i:j] in _SHORT if j - i <= 3 else w[i:j] in V or w[i:j] in own) for i in range(max(0, j - 20), j))
    if ok[n]:
        return True
    best = max((i for i in range(n + 1) if ok[i]), default=0)          # 末尾被行宽截断
    return n >= 14 and best >= 0.7 * n


def gibberish(words: list[str], own: set[str]) -> list[str]:
    from rapidfuzz import process
    from rapidfuzz.distance import Levenshtein
    V = vocab()
    bad = []
    for w in words:
        lw = w.lower()
        if lw in V or lw in own:
            continue
        # OCR 偶发错一个字母不算乱码
        near = process.extractOne(lw, [v for v in own if abs(len(v) - len(lw)) <= 1], scorer=Levenshtein.distance, score_cutoff=1)
        if near or len(lw) >= 7 and glued(lw, V, own):
            continue
        if any((lw[:i] + lw[i + 1:]) in V or any(lw[:i] + c + lw[i + 1:] in V for c in "abcdefghijklmnopqrstuvwxyz") for i in range(len(lw))):
            bad.append("~" + w)          # 一字之差：弱证据
        else:
            bad.append(w)
    return bad


def _score(r, own):
    """每个不同的词只计一次：重复的坐标轴标签、基因名不应累加。"""
    words = {w.lower(): w for box, t, s in r if float(s) > 0.6 and min(np.hypot(*np.subtract(box[0], box[3])), np.hypot(*np.subtract(box[0], box[1]))) >= 11 for w in re.findall(r"[A-Za-z]{4,}", t)}
    words = [w for w in words.values() if not (w.isupper() and len(w) <= 5) and not re.search(r"[a-z][A-Z]", w)]
    if len(words) < 8:
        return words, [], [], 0.0
    bad = gibberish(words, own)
    strong = [b for b in bad if b[0] != "~"]
    return words, bad, strong, (len(strong) + 0.5 * (len(bad) - len(strong))) / len(words)


@check("figure.garbled_text", "图中文字乱码（AI 生成插图特征）")
def garbled(prj: Project, res: CheckResult):
    try:
        ocr = _ocr()
    except ImportError as e:
        raise Skip("未安装 OCR（pip install rapidocr-onnxruntime）") from e
    own = {w.lower() for w in re.findall(r"[A-Za-z]{3,}", prj.paper.text)}
    imgs = sorted([im for im in paper_images(prj) if min(im.color.shape[:2]) >= 200], key=lambda im: -im.px.size)[:30]
    n = 0
    seen = set()
    for im in imgs:
        if im.md5 in seen:
            continue
        seen.add(im.md5)
        r, _ = ocr(im.color)
        if not r:
            continue
        n += 1
        words, bad, strong, ratio = _score(r, own)
        # 图在 PDF 里可能横放、倒放或镜像存储（靠变换矩阵摆正），OCR 会读出乱码：换个方向再认
        for tr in (np.flipud, np.fliplr, *(lambda a, k=k: np.rot90(a, k) for k in (1, 2, 3))):
            if not (len(strong) >= 5 and ratio > 0.22):
                break
            q = _score(ocr(np.ascontiguousarray(tr(im.color)))[0] or [], own)
            if len(q[0]) >= 0.5 * len(words) and q[3] < ratio:
                words, bad, strong, ratio = q
        if len(strong) >= 5 and ratio > 0.22:
            res.findings.append(Finding(
                "figure.garbled_text", Severity.HIGH if ratio > 0.33 and len(strong) >= 7 else Severity.MEDIUM, f"{im.label} 图中文字大量不成词，疑似 AI 生成插图",
                f"识别到 {len(words)} 个英文词，{len(bad)} 个不成词：{', '.join(b.strip('~') for b in bad[:25])}", location=im.label,
                benign="图像分辨率低导致 OCR 误识；非英语文字；基因/蛋白/化学名。", action="人工放大检查图中文字；AI 生成的示意图须重画并声明。",
                confidence=min(0.9, 0.5 + ratio), key=f"{im.label}|{im.md5[:8]}", data={"ratio": ratio, "bad": bad[:60]}))
    res.stats["images_ocr"] = n


# ---------------------------------------------------------------- 历史图库
def _vec_sigs(paper: Paper):
    """矢量图签名：折线/多边形的仿射不变形状哈希，跨论文比对"整图误贴"。"""
    out: dict[str, str] = {}
    for pno, page in enumerate(paper.doc):
        for d in page.get_drawings():
            pts = [(p.x, p.y) for it in d["items"] if it[0] in "lc" for p in it[1:]]
            if len(pts) < 14:
                continue
            a = np.array(pts)
            w, h = np.ptp(a[:, 0]), np.ptp(a[:, 1])
            if w < 12 or h < 12:
                continue
            q = np.round((a - a.min(0)) / [w, h] * 500).astype(int)
            if len(np.unique(q, axis=0)) < 8:
                continue
            out.setdefault(hashlib.md5(q.tobytes()).hexdigest(), paper.loc(pno, tuple(d["rect"])))
    return out


@check("figure.gallery", "与组内历史图库/论文比对", required=False)
def gallery(prj: Project, res: CheckResult):
    if not prj.gallery:
        raise Skip("未配置历史图库（gallery:）")
    files = [f for r in prj.gallery for f in walk_files(r, IMG_EXT | {".pdf"}, 200 * 1024 * 1024) if f.resolve() != prj.paper.pdf.resolve()]
    mine = [p for p in _panels(paper_images(prj))]
    mh = [(p, _phash(p.px)) for p in mine]
    sig = _vec_sigs(prj.paper)
    bad = 0
    for f in files[:3000]:
        try:
            if f.suffix.lower() == ".pdf":
                other = Paper(f)
                oi, os_ = _panels(pdf_images(other)), _vec_sigs(other)
            else:
                a = cv2.imdecode(np.frombuffer(f.read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)
                oi, os_ = [Img(str(f), 0, f.name, a, hashlib.md5(a.tobytes()).hexdigest(), photo=_is_photo(a))], {}
        except Exception:
            bad += 1
            continue
        com = set(sig) & set(os_)
        by: dict[tuple, int] = {}
        for k in com:
            by[(sig[k], os_[k])] = by.get((sig[k], os_[k]), 0) + 1
        for (a, b), n in by.items():
            if n >= 2:
                res.findings.append(Finding(
                    "figure.gallery", Severity.HIGH, f"{a} 与历史论文 {f.name} 的 {b} 有 {n} 条矢量图形完全相同", f"归一化后逐顶点一致的路径：{n} 条", location=a,
                    benign="同一系列工作合法复用架构图/图标（需注明）。", action="确认没有把别的论文的结果图贴进来；合法复用请注明来源。", confidence=0.9, key=f"vec|{a}|{f.name}|{b}"))
        hits = []
        for o in oi:
            ho = _phash(o.px)
            for p, h in mh:
                if p.md5 == o.md5 or (p.photo or o.photo) and np.count_nonzero(h != ho) <= 6 and ncc(p.px, o.px) > 0.96:
                    hits.append((p, o))
        if hits:
            res.findings.append(Finding(
                "figure.gallery", Severity.HIGH, f"{len(hits)} 张图与历史论文/图库 {f.name} 重复", "\n".join(f"{p.label} {p.part} ↔ {o.label} {o.part}" for p, o in hits[:10]),
                location=hits[0][0].label, benign="公开数据集的示例图。", action="注明来源或更换为本文实验的图。", confidence=0.85, key=f"img|{f.name}"))
    res.stats.update(gallery_files=len(files), unreadable=bad)
