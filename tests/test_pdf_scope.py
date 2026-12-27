"""只看 PDF 的模式、DeepSeek 返回值整理、引用误报规则、图片重复合并、原文定位。"""
import cv2
import numpy as np
import pymupdf
import pytest

from preflight.checks import citations as C
from preflight.checks import figures as F
from preflight.checks.llm_review import ISSUES
from preflight.llm import LLMError, _conform
from preflight.registry import in_scope, load_all


def test_scope_leaves_out_material_checks():
    ids = [c for c in load_all() if in_scope(c, "pdf")]
    assert "citation.verify" in ids and "logic.consistency" in ids and "randomness.prng_figure" in ids
    assert not [i for i in ids if i.startswith(("code.", "trace.")) or i in ("logic.code_match", "randomness.prng_data", "numeric.data_sanity")]


def test_conform_repairs_or_rejects():
    good = {"kind": "没见过的", "severity": "low", "title": "t", "quote_a": "q", "quote_b": None, "explanation": 3}
    o = _conform({"issues": [good, "垃圾", {"severity": "超高"}]}, ISSUES)
    assert len(o["issues"]) == 1 and o["issues"][0]["kind"] == "other" and o["issues"][0]["quote_b"] == "" and o["issues"][0]["innocent_explanation"] == ""
    assert _conform({"issues": []}, ISSUES) == {"issues": []}
    for b in ({}, {"issues": "无"}, {"issues": ["全是垃圾"]}, []):
        with pytest.raises(LLMError):
            _conform(b, ISSUES)


@pytest.mark.parametrize("raw,yes", [
    ("Ministry of Health and Welfare. The 5th Comprehensive Policy Plan. Sejong: Ministry of Health and Welfare; 2018.", True),
    ("Cai L, Thissen D. IRTPRO 2.1 for Windows. Chicago, IL: Scientific Software International; 2011.", True),
    ("C. M. Bishop. Neural networks for pattern recognition. Oxford university press, 1995.", True),
    ("Wallace JM, Hobbs PV. Atmospheric science: an introductory survey: Elsevier; 2006.", True),
    ("J. Smith and K. Lee. Deep widget learning. In International Conference on Machine Learning, 2021.", False),
    ("Lee K, Park J. Attention: a new view of memory. J Neurosci. 2019; 12(3): 44-51.", False)])
def test_press_pattern(raw, yes):
    assert bool(C._PRESS.search(raw)) is yes


def _photo(seed, n=320):
    g = np.random.default_rng(seed).normal(size=(n // 8, n // 8, 3))
    a = cv2.resize(g, (n, n), interpolation=cv2.INTER_CUBIC)
    a += .25 * cv2.resize(np.random.default_rng(seed + 99).normal(size=(n // 2, n // 2, 3)), (n, n))
    a = np.clip(128 + 55 * a, 0, 255).astype(np.uint8)
    a[n // 4:n // 4 + 3] = 0                                     # 照片里的黑边：不能因此把一张照片切成两张
    return a


def test_cropped_copy_inside_one_figure():
    A = [_photo(i) for i in range(3)]
    crop = cv2.resize(A[0][38:-38, 38:-38], (320, 320))
    gap = np.full((320, 16, 3), 255, np.uint8)
    im = np.hstack([x for a in (*A, crop) for x in (a, gap)])
    g = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
    P = F.split_panels(F.Img("x", 0, "p.1 Figure 1", g, "m", photo=True))
    big = [p for p in P if min(p.px.shape) >= 300]
    assert len(big) == 4, [p.px.shape for p in P]
    k = [F.partial_match(max(big, key=lambda p: p.box[3]), p)[0] for p in sorted(big, key=lambda p: p.box[3])[:3]]
    assert k[0] >= 40 and max(k[1:]) == 0, k


def test_locate_quote_across_lines(tmp_path):
    from preflight.context import Paper
    from preflight.web.locate import Index, locate
    d = pymupdf.open()
    p = d.new_page()
    p.insert_text((72, 100), "We obtain an accu-\nracy of 91.3% on the held-out split.", fontsize=11)
    p.insert_text((72, 300), "Nothing to see here.", fontsize=11)
    d.save(tmp_path / "a.pdf")
    ix = Index(Paper(tmp_path / "a.pdf"))
    f = dict(check="logic.consistency", location="p.1", title="数字前后矛盾", evidence="原文「accuracy of 91.3% on the held-out split」\n对照「根本不在论文里的一句话」\n解释")
    r = locate(ix, f)
    assert len(r) == 1 and r[0]["page"] == 1 and len(r[0]["rects"]) == 2 and all(y1 < .2 for _, _, _, y1 in r[0]["rects"])


def test_images_compare_by_identity():
    a, b = (F.Img("x", 0, "p.1 Figure 1", np.zeros(z, np.uint8), "m") for z in ((40, 20), (40, 60)))
    assert (a, 1) not in [(b, 1)] and (a, 1) in [(a, 1)]


@pytest.mark.parametrize("raw,yes", [
    ("ICRA, pp. 264-270, 1989. doi: 10.1109/robot.1989.99999.", False), ("arXiv preprint arXiv:2401.00000, 2024.", True),
    ("https://arxiv.org/abs/2307.12345", True), ("doi: 10.48550/arXiv.2309.12345", True), ("arXiv 2304.99999", True)])
def test_placeholder_id(raw, yes):
    import re
    assert any(re.search(p, raw) for p, n in C.PLACEHOLDER if "arXiv" in n) is yes


class _Bib:
    """不联网的假数据源：什么都查不到。"""
    def __getattr__(self, k):
        return lambda *a, **kw: None if k == "doi" else []


def _verdict(raw):
    from preflight.refs import parse_ref
    return C._verify(parse_ref(1, raw), _Bib(), {}, set())["verdict"]


def test_verify_runs_and_separates_known_from_missing():
    assert _verdict("Chin-Yew Lin. ROUGE: A package for automatic evaluation of summaries. In Text Summarization Branches Out, pp. 74-81, 2004.") == "ok"
    assert _verdict("John Smith and Mary Lee. Spectral widget alignment for sparse retrieval agents. In International Conference on Machine Learning, 2023.") == "missing"


def _two_column(tmp_path, drop=False):
    """参考文献标题在左栏下半，右栏从顶部接着排；标题字号与正文相同（ICASSP 版式）。"""
    from preflight.context import Paper
    d = pymupdf.open()
    p = d.new_page()
    for i in range(24):
        p.insert_text((60, 80 + 14 * i), "Body text about the method and its evaluation here.", fontsize=9)
    p.insert_text((60, 440), "5. REFERENCES", fontsize=9)
    for k in range(1, 21):
        x, y = (60, 460 + 28 * (k - 1)) if k <= 8 else (315, 80 + 28 * (k - 9))
        p.insert_text((x, y), f"[{k}] A. Smith{chr(96 + k)} et al., \"Widget study number {k} on sparse", fontsize=9)
        p.insert_text((x + 14, y + 11), f"retrieval,\" in CVPR, 20{k + 3:02d}, pp. 1-9.", fontsize=9)
    d.save(tmp_path / "r.pdf")
    return Paper(tmp_path / "r.pdf")


def test_references_continue_at_top_of_right_column(tmp_path):
    from preflight import refs
    p = _two_column(tmp_path)
    assert len(refs.split_pdf_refs(p)) == 20 and refs.coverage(p)[1] < 3


def test_lost_references_are_reported(tmp_path, monkeypatch):
    from preflight import refs
    p = _two_column(tmp_path)
    full = refs.split_pdf_refs(p)
    monkeypatch.setattr(refs, "split_pdf_refs", lambda _: full[:5])
    assert refs.coverage(p) == (5, 15)
