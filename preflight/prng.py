"""伪随机数指纹匹配引擎。

问题：给定一段图中/表中的数列 y，判断它的"噪声"是否就是某个常见种子的伪随机数流。

做法：y = 平滑趋势 + 尺度 * 滤波(随机流[offset:offset+n])。对 y 与候选流同时做二阶差分去趋势，
在所有 (生成器, 种子, 滤波器, offset) 上求归一化互相关 r，再把 r 换算成 p 值并按总尝试次数做 Bonferroni 校正。

为什么 p 值可信：零假设下 y 与随机流无关，流的分布完全已知，因此对任意固定的 y，t·x 的方差可以由
流的自相关与 y 的自相关精确算出（见 `_dof`），不依赖 y 本身服从什么分布。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import scipy.fft as sfft
from scipy import signal, special, stats

COMMON_SEEDS = sorted(set(list(range(0, 129)) + [
    200, 222, 233, 256, 300, 314, 333, 400, 404, 420, 444, 500, 512, 555, 600, 666, 700, 777, 800, 888, 900, 908,
    999, 1000, 1024, 1111, 1234, 1337, 2000, 2048, 2222, 3407, 4096, 4242, 5489, 8888, 9999, 10000, 12345, 31337,
    42424, 54321, 65535, 100000, 114514, 123456, 654321, 1234567, 12345678, 123456789,
] + list(range(2010, 2031))))
BROAD_SEEDS = sorted(set(range(0, 1025)) - set(COMMON_SEEDS))


# ---------------------------------------------------------------- 随机流
def _mt_raw(seed: int, n: int) -> np.ndarray:
    bg = np.random.MT19937()
    bg.state = np.random.RandomState(seed).get_state(legacy=False) | {"bit_generator": "MT19937"}
    return bg.random_raw(n)


def _r_unif(seed: int, n: int) -> np.ndarray:
    """R: set.seed(seed); runif(n)（Mersenne-Twister）。"""
    s = seed & 0xFFFFFFFF
    for _ in range(50):
        s = (69069 * s + 1) & 0xFFFFFFFF
    key = np.empty(625, dtype=np.uint64)
    for j in range(625):
        s = (69069 * s + 1) & 0xFFFFFFFF
        key[j] = s
    bg = np.random.MT19937()
    bg.state = {"bit_generator": "MT19937", "state": {"key": key[1:].astype(np.uint32), "pos": 624}}
    return bg.random_raw(n).astype(np.float64) * 2.3283064365386963e-10


def _r_norm(seed: int, n: int) -> np.ndarray:
    """R: set.seed(seed); rnorm(n)（Inversion）。"""
    u = _r_unif(seed, 2 * n)
    big = 134217728.0
    v = np.floor(big * u[0::2]) + u[1::2]
    return special.ndtri(v / big)


def _torch_rand(seed: int, n: int) -> np.ndarray:
    return (_mt_raw(seed, n) & ((1 << 24) - 1)).astype(np.float64) / (1 << 24)


def _torch_randn(seed: int, n: int) -> np.ndarray:
    m = (n + 15) // 16 * 16
    u = _torch_rand(seed, m).reshape(-1, 2, 8)
    rad = np.sqrt(-2 * np.log(1 - u[:, 0]))
    th = 2 * np.pi * u[:, 1]
    return np.concatenate([rad * np.cos(th), rad * np.sin(th)], axis=1).reshape(-1)[:n]


def _py(seed: int, n: int, dist: str) -> np.ndarray:
    import random
    r = random.Random(seed)
    if dist == "uniform":
        return np.array([r.random() for _ in range(n)])
    return np.array([r.gauss(0, 1) for _ in range(n)])


@lru_cache(maxsize=4096)
def stream(gen: str, dist: str, seed: int, n: int) -> np.ndarray:
    if gen == "legacy":
        rs = np.random.RandomState(seed)
        x = rs.standard_normal(n) if dist == "normal" else rs.random_sample(n)
    elif gen == "legacy+1":       # 先消耗过奇数个 rand() 之后的 randn 流
        rs = np.random.RandomState(seed)
        rs.random_sample(1)
        x = rs.standard_normal(n)
    elif gen == "pcg64":
        g = np.random.default_rng(seed)
        x = g.standard_normal(n) if dist == "normal" else g.random(n)
    elif gen == "python":
        x = _py(seed, n, dist)
    elif gen == "torch":
        x = _torch_randn(seed, n) if dist == "normal" else _torch_rand(seed, n)
    elif gen == "R":
        x = _r_norm(seed, n) if dist == "normal" else _r_unif(seed, n)
    else:
        raise ValueError(gen)
    x.setflags(write=False)
    return x


def code_for(gen: str, dist: str, seed: int, n: int, offset: int, stride: int = 1) -> str:
    total = offset + n * stride
    sl = f"[{offset}:{total}{':' + str(stride) if stride > 1 else ''}]"
    fn = {
        ("legacy", "normal"): f"np.random.seed({seed}); z = np.random.randn({total}){sl}",
        ("legacy", "uniform"): f"np.random.seed({seed}); z = np.random.rand({total}){sl}   # 与 MATLAB rng({0 if seed == 5489 else seed}); rand 相同",
        ("legacy+1", "normal"): f"np.random.seed({seed}); np.random.rand(1); z = np.random.randn({total}){sl}",
        ("pcg64", "normal"): f"z = np.random.default_rng({seed}).standard_normal({total}){sl}",
        ("pcg64", "uniform"): f"z = np.random.default_rng({seed}).random({total}){sl}",
        ("python", "normal"): f"import random; random.seed({seed}); z = np.array([random.gauss(0,1) for _ in range({total})]){sl}",
        ("python", "uniform"): f"import random; random.seed({seed}); z = np.array([random.random() for _ in range({total})]){sl}",
        ("torch", "normal"): f"torch.manual_seed({seed}); z = torch.randn({total}).numpy(){sl}",
        ("torch", "uniform"): f"torch.manual_seed({seed}); z = torch.rand({total}).numpy(){sl}",
        ("R", "normal"): f"# R: set.seed({seed}); z <- rnorm({total})[{offset + 1}:{total}]",
        ("R", "uniform"): f"# R: set.seed({seed}); z <- runif({total})[{offset + 1}:{total}]",
    }[(gen, dist)]
    return fn


# ---------------------------------------------------------------- 滤波器（作者常见的"平滑"写法）
def _ma(k):
    return lambda x: signal.lfilter(np.ones(k) / k, [1.0], x, axis=-1)


def _ema(b):
    return lambda x: signal.lfilter([1 - b], [1.0, -b], x, axis=-1)


def _gauss(s):
    w = np.exp(-0.5 * (np.arange(-4 * math.ceil(s), 4 * math.ceil(s) + 1) / s) ** 2)
    return lambda x: signal.lfilter(w / w.sum(), [1.0], x, axis=-1)


FILTERS = {
    "id": lambda x: x,
    "cumsum": lambda x: np.cumsum(x, axis=-1),
    "MA3": _ma(3), "MA5": _ma(5), "MA7": _ma(7), "MA9": _ma(9), "MA10": _ma(10), "MA15": _ma(15),
    "EMA0.5": _ema(0.5), "EMA0.7": _ema(0.7), "EMA0.8": _ema(0.8), "EMA0.9": _ema(0.9),
    "gauss1": _gauss(1), "gauss2": _gauss(2), "gauss3": _gauss(3),
}


def d2(x: np.ndarray) -> np.ndarray:
    return x[..., 2:] - 2 * x[..., 1:-1] + x[..., :-2]


# ---------------------------------------------------------------- 模板
@dataclass
class Template:
    ref: object              # 调用者自带的标识
    t: np.ndarray            # 零均值模板
    start: int               # 模板首点在原序列中的下标
    mode: str                # "hp"：二阶差分空间； "raw"：原值空间
    dists: tuple = ("normal", "uniform")
    label: str = ""


@dataclass
class Hit:
    ref: object
    gen: str
    dist: str
    seed: int
    filt: str
    offset: int              # 序列第 0 点对应的随机流下标（可为负，表示滤波器延迟）
    stride: int
    r: float
    n: int
    logp: float              # log10(Bonferroni 校正后的 p)
    mode: str
    label: str = ""

    @property
    def desc(self) -> str:
        g = {"legacy": "np.random.seed", "legacy+1": "np.random.seed", "pcg64": "np.random.default_rng",
             "python": "random.seed", "torch": "torch.manual_seed", "R": "R set.seed"}[self.gen]
        f = "" if self.filt == "id" else f"，经 {self.filt} 平滑"
        return f"{g}({self.seed}) 的{'正态' if self.dist == 'normal' else '均匀'}流{f}"


def hp_templates(y: np.ndarray, ref, win: int = 256) -> list[Template]:
    """曲线：二阶差分模板 + 局部归一化模板；长曲线取首/中/尾窗口（只有一段是假数据的情况也要抓到）。"""
    y = np.asarray(y, float)
    n = len(y)
    out = []
    if n < 16:
        return out
    starts = [0] if n <= win else sorted({0, n - win} | ({(n - win) // 2} if n > 2.5 * win else set()))
    for s in starts:
        t = d2(y[s:s + win])
        sd = t.std()
        if not np.isfinite(sd) or sd < 1e-9:
            continue
        # 大量完全共线的点（被钳位/插值补齐）信息量低
        if np.mean(np.abs(t) < 1e-3 * sd) > 0.6:
            continue
        out.append(Template(ref, t - t.mean(), s, "hp", label="d2"))
        if len(t) >= 40:
            k = 15
            loc = np.sqrt(signal.fftconvolve(np.pad(t ** 2, k // 2, mode="reflect"), np.ones(k) / k, mode="valid").clip(1e-18))
            u = t / np.maximum(loc, 0.05 * np.median(loc) + 1e-12)
            out.append(Template(ref, u - u.mean(), s, "hp", label="d2-norm"))
    return out


def raw_templates(v: np.ndarray, ref, win: int = 256, sub: int = 40, label="") -> list[Template]:
    """散点/数据列：直接比原值（仿射）与秩变换（吸收 exp/lognormal/sigmoid 等单调变换）。"""
    v = np.asarray(v, float)
    n = len(v)
    out = []
    if n < 10:
        return out
    spans = [(0, min(n, win))]
    if n >= 1.5 * sub:
        spans += [(s, s + sub) for s in sorted({0, n - sub})]
    for a, b in spans:
        w = v[a:b]
        uniq = len(np.unique(np.round(w, 9)))
        if uniq < 0.7 * len(w) or w.std() < 1e-12:
            continue
        out.append(Template(ref, w - w.mean(), a, "raw", label=label + "affine"))
        rk = stats.rankdata(w)
        g = special.ndtri((rk - 0.375) / (len(w) + 0.25))
        if len(w) >= 20 and (a, b) == spans[0]:
            out.append(Template(ref, g - g.mean(), a, "raw", ("normal",), label=label + "rank"))
    return out


# ---------------------------------------------------------------- 搜索
def _autocorr(x: np.ndarray, k: int) -> np.ndarray:
    x = x - x.mean()
    c = np.array([np.dot(x[:len(x) - i], x[i:]) if i < len(x) else 0.0 for i in range(k)])
    return c / c[0]


@lru_cache(maxsize=256)
def _stream_acf(filt: str, mode: str, stride: int) -> np.ndarray:
    x = np.random.default_rng(987654321).standard_normal(200000)
    x = FILTERS[filt](x)[1000:]
    x = d2(x) if mode == "hp" else x
    return _autocorr(x[::stride], 64)


def _dof(t: np.ndarray, filt: str, mode: str) -> float:
    rho = _stream_acf(filt, mode, 1)
    c = _autocorr(t, 64)
    v = 1 + 2 * float(np.dot(rho[1:], c[1:]))
    return max(len(t) / max(v, 0.05) if v > 1 else len(t), 3.0) - 2.0


def _logp(r: np.ndarray, dof: float) -> np.ndarray:
    r = np.clip(np.abs(r), 0, 1 - 1e-12)
    tt = r * np.sqrt(dof / (1 - r * r))
    lp = stats.t.logsf(tt, dof) / math.log(10) + math.log10(2)
    # logsf 在极端尾部可能下溢为 -inf，用渐近式兜底
    bad = ~np.isfinite(lp)
    if np.any(bad):
        lp = np.where(bad, 0.5 * dof * np.log10(1 - r * r), lp)
    return lp


@dataclass
class _Bank:
    specs: list            # (gen, dist, seed, stride, phase)
    length: int
    filts: tuple
    mode: str


def default_banks(mode: str, length: int = 8192, seeds=None, deep: bool = False) -> list[_Bank]:
    s = seeds or COMMON_SEEDS
    b = []
    if mode == "hp":
        core = [(g, "normal", k, 1, 0) for g in ("legacy", "pcg64", "legacy+1") for k in s]
        uni = [(g, "uniform", k, 1, 0) for g in ("legacy", "pcg64") for k in s]
        b.append(_Bank(core, length, ("id",), mode))
        b.append(_Bank(core, length if seeds else 2048, tuple(f for f in FILTERS if f != "id"), mode))
        b.append(_Bank(uni, length, ("id",), mode))
        few = [k for k in s if k <= 100 or k in (123, 1234, 2023, 2024, 2025, 2026, 2027, 3407, 12345)]
        b.append(_Bank([(g, d, k, 1, 0) for g in ("python", "torch", "R") for d in ("normal", "uniform") for k in few],
                       2048, ("id",), mode))
        if not seeds:
            b.append(_Bank([(g, "normal", k, 1, 0) for g in ("legacy", "pcg64") for k in BROAD_SEEDS], 2048, ("id",), mode))
    else:
        core = [(g, d, k, st, ph) for g in ("legacy", "pcg64") for d in ("normal", "uniform") for k in s
                for st, ph in ((1, 0), (2, 0), (2, 1))]
        core += [("legacy+1", "normal", k, 1, 0) for k in s]
        b.append(_Bank(core, length, ("id",), mode))
        few = [k for k in s if k <= 100 or k in (123, 1234, 2023, 2024, 2025, 2026, 2027, 3407, 12345)]
        b.append(_Bank([(g, d, k, 1, 0) for g in ("python", "torch", "R") for d in ("normal", "uniform") for k in few],
                       2048, ("id",), mode))
        if not seeds:
            b.append(_Bank([(g, d, k, 1, 0) for g in ("legacy", "pcg64") for d in ("normal", "uniform")
                            for k in BROAD_SEEDS], 2048, ("id",), mode))
    return b


def search(templates: list[Template], *, alpha_log10: float = -5.0, banks=None, workers: int = -1,
           chunk: int = 384, length: int = 8192) -> list[Hit]:
    """返回每个 ref 的最佳命中（已做多重比较校正）。"""
    if not templates:
        return []
    best: dict[int, Hit] = {}
    modes = sorted({t.mode for t in templates})
    all_banks = banks or [b for m in modes for b in default_banks(m, length)]
    trials = {m: sum(len(b.specs) * len(b.filts) * b.length for b in all_banks if b.mode == m) * 2.0 for m in modes}
    refs = {id(t.ref) if not isinstance(t.ref, (int, str, tuple)) else t.ref for t in templates}
    ntempl = max(1, len(templates))
    corr_log = {m: math.log10(trials[m]) + math.log10(ntempl) for m in modes}
    del refs

    # 同长度模板合批
    groups: dict[tuple, list[int]] = {}
    for i, t in enumerate(templates):
        groups.setdefault((t.mode, len(t.t)), []).append(i)

    for bank in all_banks:
        for c0 in range(0, len(bank.specs), chunk):
            specs = bank.specs[c0:c0 + chunk]
            S = np.stack([stream(g, d, k, bank.length * st)[ph::st][:bank.length] for g, d, k, st, ph in specs])
            is_norm = np.array([s[1] == "normal" for s in specs])
            for fname in bank.filts:
                X = FILTERS[fname](S)
                if bank.mode == "hp":
                    X = d2(X)
                X = X / X.std(axis=1, keepdims=True)
                L = X.shape[1]
                F = None
                cs1 = np.concatenate([np.zeros((len(X), 1)), np.cumsum(X, axis=1)], axis=1)
                cs2 = np.concatenate([np.zeros((len(X), 1)), np.cumsum(X * X, axis=1)], axis=1)
                for (mode, n), idx in groups.items():
                    if mode != bank.mode or n >= L // 2:
                        continue
                    if F is None:
                        nfft = sfft.next_fast_len(L + 512, real=True)
                        F = sfft.rfft(X.astype(np.float32), nfft, axis=1, workers=workers)
                    m = L - n + 1
                    var = (cs2[:, n:] - cs2[:, :-n]) - (cs1[:, n:] - cs1[:, :-n]) ** 2 / n
                    inv = (1 / np.sqrt(np.maximum(var, 1e-9))).astype(np.float32)
                    for i in idx:
                        tp = templates[i]
                        tt = (tp.t / np.linalg.norm(tp.t)).astype(np.float32)
                        G = np.conj(sfft.rfft(tt, nfft))
                        r = sfft.irfft(F * G, nfft, axis=1, workers=workers)[:, :m] * inv
                        a = np.abs(r)
                        if "uniform" not in tp.dists:
                            a[~is_norm] = 0
                        j = int(a.argmax())
                        row, off = divmod(j, m)
                        rv = float(r[row, off])
                        if abs(rv) < 0.35:
                            continue
                        lp = float(_logp(np.array([rv]), _dof(tp.t, fname, mode))[0]) + corr_log[mode]
                        if lp < alpha_log10 and (i not in best or lp < best[i].logp):
                            g, d, k, st, ph = specs[row]
                            best[i] = Hit(tp.ref, g, d, k, fname, (off - tp.start) * st + ph, st, rv, n, lp, mode, tp.label)
    return list(best.values())


def verify_against_wrong_seeds(y: np.ndarray, hit: Hit, k: int = 200) -> dict:
    """在同一 offset 上换 k 个错误种子，给出直观的对照量。"""
    y = np.asarray(y, float)
    n = len(y)

    def r_for(seed):
        lo = max(hit.offset, 0)
        need = (lo + (n + 1) * hit.stride + 8)
        x = FILTERS[hit.filt](stream(hit.gen, hit.dist, seed, need))
        a = max(0, -hit.offset // hit.stride) if hit.offset < 0 else 0
        x = x[hit.offset + a * hit.stride::hit.stride][:n - a]
        z = y[a:a + len(x)]
        if hit.mode == "hp":
            z, x = d2(z), d2(x)
        elif "rank" in hit.label:
            z, x = stats.rankdata(z), stats.rankdata(x)
        if len(z) < 8 or z.std() == 0:
            return 0.0
        return float(np.corrcoef(z, x)[0, 1])

    wrong = [abs(r_for(s)) for s in range(50000, 50000 + k)]
    return {"r_full": r_for(hit.seed), "wrong_seed_max_r": max(wrong), "wrong_seed_n": k}
