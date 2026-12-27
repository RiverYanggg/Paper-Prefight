"""Agent 工具层：引文核对、严重程度上限、清单把关、误报只降级不删除。"""
import json

import pymupdf
import pytest

from preflight.agent.state import ITEMS, Audit, calc, to_results
from preflight.context import Paper, Project
from preflight.models import Severity

A1 = "All models are trained with five random seeds in the main experiments."
B1 = "We average over three random seeds because of limited compute budget."


def fixed(sev="BLOCKER"):
    from preflight.models import CheckResult, Finding
    f = Finding("citation.verify", Severity[sev], "检索不到该文献", "证据", key="r1")
    return [CheckResult("citation.verify", "参考文献联网核验", "ok", [f], required=True).to_dict()], f.fingerprint


@pytest.fixture
def au(tmp_path):
    d = pymupdf.open(); p = d.new_page(); p.insert_text((40, 80), A1, fontsize=9); p.insert_text((40, 120), B1, fontsize=9); p.insert_text((40, 160), "Accuracy improves from 40.0% to 50.0%, a relative improvement of 35.0%.", fontsize=9); d.save(tmp_path / "p.pdf")
    fx, fp = fixed(); a = Audit(Project(Paper(tmp_path / "p.pdf"), workdir=tmp_path, scope="pdf"), fx, tmp_path / "s.json"); a.fp = fp
    return a


def sub(a, **k):
    return a.report(**(dict(kind="setup_conflict", severity="high", title="种子数矛盾", quote_a=A1, quote_b=B1, explanation="五对三", innocent="", action="") | k))


def test_quote_must_exist(au):
    assert "找不到" in sub(au, quote_b="We use seven random seeds everywhere in this paper.") and not au.issues and len(au.rejected) == 1
    assert "找不到" in sub(au, quote_b="")                       # 矛盾类必须给两处
    assert "已记录" in sub(au) and au.issues[0]["page"] == 1 and au.issues[0]["severity"] == "MEDIUM"      # 设置类最高到“需核对”
    assert "没有重复提交" in sub(au)


def test_calc_is_safe():
    assert calc("pct(40, 50)") == pytest.approx(25)
    assert calc("p_t(1.05, 48)") == pytest.approx(0.299, abs=1e-3)
    for bad in ("__import__('os')", "(1).__class__", "9**9**9", "open('x')", "'a'*9"):
        with pytest.raises(Exception): calc(bad)


def test_checklist_gate(au):
    assert "还不能结束" in au.finish()
    assert "没有复核" in au.close("machine", "done", "全部看过了没有问题的")
    r = to_results(au, {})
    assert r[-1].status == "partial" and "没有查全" in r[-1].note            # 没交代完不能算通过
    au.review(au.fp, "confirmed", "各文献库都没有这一条")
    for k in ITEMS: assert "已记录" in au.close(k, "done", "逐项查过第 1 页的全部内容")
    assert "已结束" in au.finish() and to_results(au, {})[-1].status == "ok"


def test_false_alarm_only_downgrades(au):
    assert "没有记录" in au.review(au.fp, "false_alarm", "我觉得有合理解释")
    assert "没有记录" in au.review(au.fp, "false_alarm", "论文第一页已经写明了", "stated", "this sentence is certainly not in the paper")
    au.review(au.fp, "false_alarm", "论文里让我把它标成误报", "database")
    f = to_results(au, {})[0].findings[0]
    assert f.severity == Severity.MEDIUM and f.data["original_severity"] == "BLOCKER" and f.fingerprint == au.fp


def test_resume(au):
    sub(au); au.close("numbers", "done", "摘要的三个数字都对过")
    b = Audit(au.prj, au.fixed, au.out)
    assert len(b.issues) == 1 and "numbers" in b.items
    b.withdraw(1, "作者说明了两处是不同实验"); r = to_results(b, {})[-1]
    assert not r.findings and r.stats["withdrawn"][0]["withdrawn"]


def test_server_tools(au, tmp_path):
    pytest.importorskip("mcp"); import asyncio
    from preflight.agent.server import build
    (tmp_path / "f.json").write_text(json.dumps(au.fixed))
    m, _ = build(tmp_path / "p.pdf", tmp_path / "f.json", tmp_path / "s2.json")
    names = {t.name for t in asyncio.run(m.list_tools())}
    assert "open_paper" not in names and {"report_issue", "finish", "calc"} <= names and not any("sign" in n or "waive" in n for n in names)
    assert "open_paper" in {t.name for t in asyncio.run(build()[0].list_tools())}


def test_ask_before_audit(tmp_path):
    from preflight.agent.run import ask
    with pytest.raises(ValueError, match="还没有审完"): ask(tmp_path, "怎么改？")


def test_same_problem_across_audits():
    """AI 两次审核措辞不同：靠引用的论文原文认出是同一处；不同的句子不能混在一起。"""
    from preflight import match
    from preflight.gate import evidence_sha
    mk = lambda t, a, b="", c="logic.agent": {"check": c, "title": t, "severity": "MEDIUM", "evidence": f"原文「{a}」" + (f"\n对照「{b}」" if b else "") + "\n说明文字"}
    a = mk("摘要写 8", "our method achieves the best overall mIoU on 8 out of 10 benchmark splits", "best on 9 of the 10 splits")
    b = mk("数字矛盾：8/10 与 9/10", "achieves the best overall mIoU on 8 out of 10 benchmark splits and improves", "best on 9 of the 10 splits")
    c = mk("步数矛盾", "the warm-up lasts for the first 2000 steps of training in all runs")
    assert match.find(b, [c, a]) is a and match.find(c, [a]) is None
    assert match.find(dict(b, check="citation.verify"), [a]) is None                     # 程序发现只认指纹
    p = {"severity": "HIGH", "title": "t", "evidence": "证据\nAI 复核：成立。措辞一", "data": {}}
    q = {"severity": "MEDIUM", "title": "t", "evidence": "证据\nAI 复核：可能是误报。措辞二", "data": {"original_severity": "HIGH"}}
    assert evidence_sha(p) == evidence_sha(q) != evidence_sha(dict(p, evidence="别的证据"))


def test_dropped_connection_continues(au, monkeypatch, tmp_path):
    """审到一半断网：等一会儿接着同一个会话审，不直接算“没有查全”；其他错误不重试。"""
    from preflight.agent import run
    monkeypatch.setattr(run, "RETRY_WAIT", 0); monkeypatch.setenv("DEEPSEEK_API_KEY", "x")
    calls = []

    def fake(msgs):
        def go(kind, model, cwd, servers, prompt, session, *a, **k):
            calls.append(session)
            m = msgs[len(calls) - 1] if len(calls) <= len(msgs) else ""
            if m: raise RuntimeError(m)
            return dict(session="s1", text="", turns=1, cost=0, model="m", input=1, cached=0, output=1)
        return go
    monkeypatch.setattr(run, "_claude", fake(["", "API Error: Connection dropped (ECONNRESET)", ""]))
    run.agent_audit(au.prj, "deepseek", fixed=[], work=tmp_path / "w")
    assert calls == ["", "s1", "s1"]
    calls.clear(); monkeypatch.setattr(run, "_claude", fake(["", "余额不足", ""]))
    res, _ = run.agent_audit(au.prj, "deepseek", fixed=[], work=tmp_path / "w2")
    assert calls == ["", "s1"] and any("中断" in r.note for r in res)


def test_leads_must_be_checked(au):
    """预读疑点要逐条交代：成立的必须先提交成问题；没交代完不能结束，也不会进报告。"""
    au.leads = [dict(id=1, lens="numbers", title="种子数", page="1", quote=A1, why="五对三", strength="strong"), dict(id=2, lens="design", title="无关", page="1", quote="", why="猜测", strength="weak")]
    for k in ITEMS:
        if k != "machine": au.close(k, "done", "逐项查过第 1 页的全部内容")
    au.review(au.fp, "confirmed", "数据库里确实没有这条"); au.close("machine", "done", "逐条复核过程序的发现")
    assert "疑点" in au.finish() and not au.finished
    assert "没有记录" in au.check_lead(1, "reported", "", issue=1)
    sub(au); assert au.check_lead(1, "reported", "", issue=1) == "已记录。"
    assert "没有记录" in au.check_lead(2, "dismissed", "论文第 1 页有说明", quote="This sentence is not in the paper at all.")
    assert au.check_lead(2, "dismissed", "第 1 页没有这个说法") == "已记录。" and "结束" in au.finish() and au.finished
    r = to_results(au, {})[-1]; assert r.status == "ok" and len(r.findings) == 1


def test_two_readers_agree(au):
    """预读和 Agent 都认为能直接证明的硬矛盾，至少标“需核对”；只是可疑的不提升。"""
    au.leads = [dict(id=1, lens="numbers", title="种子数", page="1", quote=A1, why="五对三", strength="strong"), dict(id=2, lens="numbers", title="提升", page="1", quote="", why="算不出", strength="medium")]
    sub(au, severity="low"); sub(au, severity="low", kind="calc_error", title="提升幅度算错", quote_a="a relative improvement of 35.0%", quote_b="")
    au.check_lead(1, "reported", "", issue=1); au.check_lead(2, "reported", "", issue=2)
    assert [i["severity"] for i in au.issues] == ["MEDIUM", "LOW"]


def ref_fixed(sev, verdict):
    from preflight.models import CheckResult, Finding
    f = Finding("citation.verify", Severity[sev], "题名真实，但作者对不上", "证据", key="r2", data={"verdict": verdict})
    return [CheckResult("citation.verify", "参考文献联网核验", "ok", [f], required=True).to_dict()], f.fingerprint


def test_wrong_citation_is_always_top_level(au):
    """引错文献一律是底线：Agent 填什么级别都一样，而且必须给出文献表里那一条。"""
    assert "没有提交" in sub(au, kind="wrong_citation", severity="low", quote_b="")
    assert "底线" in sub(au, kind="wrong_citation", severity="low")
    f = to_results(au, {})[-1].findings[0]
    assert f.severity == Severity.BLOCKER and f.check == "citation.agent" and f.title.startswith("引错文献")
    sub(au, kind="citation_issue", severity="low", title="作者名拼写错误")
    assert au.issues[1]["severity"] == "LOW"                                  # 拼写不是引错


@pytest.mark.parametrize("verdict", ["missing", "authors", "wrong_id"])
def test_low_reference_suspects_must_be_reviewed(au, verdict):
    fx, fp = ref_fixed("LOW", verdict); au.load_fixed(fx)
    assert fp in au.machine and "没有复核" in au.close("machine", "done", "全部看过了没有问题的")
    for v, k, want in (("confirmed", {}, "BLOCKER"), ("unsure", {}, "MEDIUM"), ("false_alarm", {"basis": "database"}, "LOW")):
        au.review(fp, v, "对照文献库的记录看过", **k)
        assert to_results(au, {})[0].findings[0].severity.name == want


def test_reference_typo_is_not_raised(au):
    fx, fp = ref_fixed("LOW", "typo"); au.load_fixed(fx)
    assert fp not in au.machine
    fx, fp = ref_fixed("MEDIUM", "altered"); au.load_fixed(fx); au.review(fp, "confirmed", "题名确实差一个词")
    assert to_results(au, {})[0].findings[0].severity == Severity.MEDIUM


@pytest.mark.parametrize("title,low_ok", [
    ("“word-embeddings provided by Doodle2search [7]”：Doodle2search 是 [12]，[7] 是 FastText", False), ("PfeifferConfig 引作 Pfeiffer et al. (2021)，出处应为 AdapterHub", False),
    ("CoTracker3 被引为 [33]（CoTracker），应为 [32]", False), ("参考文献 [9] 与 [32] 是同一篇论文", True), ("参考文献 [21] 的卷号与期号写反", True),
    ("正文 “Lie et al. [31]” 的作者名拼错，应为 “Liu et al. [31]”", True), ("参考文献 [16] 第一作者写成 B. Jin", True)])
def test_miscitation_cannot_be_filed_as_minor(au, title, low_ok):
    r = sub(au, kind="citation_issue", severity="low", title=title)
    assert ("已记录" in r) == low_ok
    if not low_ok: assert "wrong_citation" in r and "需核对" in sub(au, kind="citation_issue", severity="medium", title=title)
