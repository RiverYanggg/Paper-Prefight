"""端到端：问题项目里埋的坑必须全部命中，干净项目不得有“需核对”以上的提示。"""
from preflight.context import Project
from preflight.models import Severity
from preflight.runner import run_checks


def _run(p):
    prj = Project.load(p, offline=True)
    return {r.check: r for r in run_checks(prj)}


def test_bad(demo):
    R = _run(demo / "bad")
    assert not [r for r in R.values() if r.status == "error"], [(r.check, r.note) for r in R.values() if r.status == "error"]
    top = {k: max((f.severity for f in r.findings), default=-1) for k, r in R.items()}
    for k in ("randomness.prng_figure", "randomness.prng_data", "code.random_to_result", "code.hardcoded", "citation.placeholder"):
        assert top[k] == Severity.BLOCKER, k
    for k in ("code.leakage", "code.cherry_pick", "code.placeholder", "figure.duplicate", "numeric.table_mean", "text.llm_residue", "trace.numbers"):
        assert top[k] == Severity.HIGH, k
    for k in ("numeric.stat_recheck", "numeric.abstract_trace", "code.paper_match", "trace.archive"):
        assert top[k] == Severity.MEDIUM, k
    assert len(R["numeric.stat_recheck"].findings) == 2          # p 值 + GRIM
    assert len(R["code.leakage"].findings) == 2


def test_clean(demo):
    R = _run(demo / "clean")
    bad = [(f.check, f.title) for r in R.values() for f in r.findings if f.severity >= Severity.MEDIUM and f.check != "trace.archive"]
    assert not bad
    assert R["trace.numbers"].stats["traced"] == R["trace.numbers"].stats["table_numbers"] == 12
