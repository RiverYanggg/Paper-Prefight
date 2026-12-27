"""绕过测试：每一条都是独立审查时实际得手过的攻击，或会让检查静默失效的输入。"""
import json
import os
import re
import shutil
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pymupdf
import pytest
import yaml
from test_workflow import F, audit, fill, prj, signed, verdict  # noqa: F401

from preflight import actions, cli, report
from preflight.context import Project
from preflight.models import Severity
from preflight.runner import run_checks
from preflight.store import Ledger, input_digests, write_manifest

Y = "preflight.yaml"


def reload(p, **kw):
    """改 preflight.yaml 后重新载入。"""
    f = p.workdir.parent / Y
    f.write_text(yaml.safe_dump({**yaml.safe_load(f.read_text()), **kw}, allow_unicode=True))
    return Project.load(p.workdir.parent)


def with_data(p):
    d = p.workdir.parent / "srcdata"
    d.mkdir()
    return reload(p, data=["srcdata"]), d


def passed(p):
    audit(p)
    fill(p)
    signed(p)
    assert verdict(p)["verdict"] == "PASS"
    return p


def run(p, *ids):
    p = Project.load(p.workdir.parent)
    p.offline = True
    return {r.check: r for r in run_checks(p, list(ids))}


# ---------------------------------------------------------------- 放行规则
def test_signers_cannot_be_reduced(prj):  # noqa: F811
    prj = reload(prj, signers=["first_author"])
    audit(prj)
    fill(prj)
    actions.sign(prj, "first_author", actor="甲")
    v = verdict(prj)
    assert v["verdict"] == "INCOMPLETE" and any("导师" in x for x in v["incomplete"])


def test_checklist_swap(prj, tmp_path):  # noqa: F811
    passed(prj)
    (prj.workdir.parent / "c.yaml").write_text(yaml.safe_dump({"tiers": {t: {"levels": []} for t in ("quick", "standard", "full")}, "sections": [], "ai_stages": ["润色/翻译"]}, allow_unicode=True))
    s = " ".join(verdict(reload(prj, checklist="c.yaml"))["incomplete"])
    assert "红线项" in s and "放行规则" in s


def test_mirror_cannot_be_dropped(prj, tmp_path):  # noqa: F811
    m = tmp_path / "mirror"
    prj = passed(reload(prj, mirror=str(m)))
    assert len(list(m.iterdir())) == 1
    # 文件夹改名不影响核对
    q = prj.workdir.parent.rename(tmp_path / "renamed")
    prj = Project.load(q)
    assert verdict(prj)["verdict"] == "PASS"
    shutil.move(next(m.iterdir()), tmp_path / "gone.jsonl")
    assert any("镜像" in x for x in verdict(prj)["incomplete"])
    assert any("镜像" in x for x in verdict(reload(prj, mirror=""))["incomplete"])


def test_roster_cannot_be_dropped(prj, tmp_path):  # noqa: F811
    (tmp_path / "r.yaml").write_text(yaml.safe_dump({"members": [{"name": "乙", "role": "advisor", "key": "ssh-ed25519 AAAA"}]}, allow_unicode=True))
    audit(reload(prj, roster=str(tmp_path / "r.yaml")))
    p = reload(prj, roster="")
    audit(p)
    fill(p)
    signed(p)
    assert any("roster" in x for x in verdict(p)["incomplete"])


def test_bare_pdf_and_other_yaml_do_not_share_signatures(prj):  # noqa: F811
    passed(prj)
    d = prj.workdir.parent
    assert Project.load(prj.paper.pdf).config.get("code")                      # 仍按正式配置
    (d / "loose.yaml").write_text(yaml.safe_dump({"pdf": str(prj.paper.pdf)}))
    p = Project.load(d / "loose.yaml")
    assert p.workdir != prj.workdir and verdict(p)["verdict"] == "INCOMPLETE"


def test_quick_tier_never_passes(prj):  # noqa: F811
    audit(prj)
    fill(prj)
    actions.answer(prj, tier="quick", actor="甲")
    signed(prj)
    assert verdict(prj)["verdict"] == "INCOMPLETE"


# ---------------------------------------------------------------- 报告过期与放行绑定
def test_edit_during_audit_is_stale(prj):  # noqa: F811
    from preflight.models import CheckResult
    before = input_digests(prj)
    f = next(prj.code.rglob("*.py"))
    f.write_text(f.read_text() + "\n# 审核开始后才改\n")
    rep = report.build(prj, [CheckResult("code.leakage", "泄露", "ok", required=True)], before)
    report.register(prj, rep)
    assert any("代码" in x for x in verdict(prj)["incomplete"])


def test_symlinked_code_is_hashed_and_scanned(prj, tmp_path):  # noqa: F811
    ext = tmp_path / "ext"
    ext.mkdir()
    (ext / "plot.py").write_text("import numpy as np, matplotlib.pyplot as plt\ny = np.random.rand(50)\nplt.plot(y)\nplt.savefig('fig2.pdf')\n")
    (prj.code / "lib").symlink_to(ext)
    (ext / "loop").symlink_to(ext)                                               # 环
    assert any(f.severity == Severity.BLOCKER for f in run(prj, "code.random_to_result")["code.random_to_result"].findings)
    audit(prj)
    (ext / "plot.py").write_text("print(1)\n")
    assert any("代码" in x for x in verdict(prj)["incomplete"])


def test_waiver_follows_explanation(prj):  # noqa: F811
    f = F()
    audit(prj, f)
    fill(prj)
    actions.explain(prj, f.fingerprint, "这是独立任务的数据", actor="甲")
    actions.waive(prj, f.fingerprint, "已看过代码", actor="乙")
    signed(prj)
    assert verdict(prj)["verdict"] == "PASS"
    actions.explain(prj, f.fingerprint, "换了一个完全不同的说法", actor="甲")
    signed(prj)
    assert verdict(prj)["verdict"] == "REVIEW"


# ---------------------------------------------------------------- 没读到的输入必须说出来
def test_unread_code_is_reported(prj):  # noqa: F811
    (prj.code / "old.py").write_text("print 'python2'\n")
    r = run(prj, "code.random_to_result")["code.random_to_result"]
    assert r.status == "partial" and "old.py" in r.note
    audit(prj)
    v = report.load(prj)
    v["checks"] = [r.to_dict()]
    from preflight.gate import evaluate
    assert any("没有查全" in x for x in evaluate(prj, v)["incomplete"])


@pytest.mark.parametrize("name", ["eval_test.py", "docs.py", "tests/plot.py", "env/plot.py"])
def test_misleading_names_are_scanned(prj, name):  # noqa: F811
    p = prj.code / name
    p.parent.mkdir(exist_ok=True)
    p.write_text("import numpy as np, matplotlib.pyplot as plt\ny = np.random.rand(50)\nplt.plot(y)\nplt.savefig('fig2.pdf')\n")
    assert any(name in f.title for f in run(prj, "code.random_to_result")["code.random_to_result"].findings)


def test_big_notebook_is_scanned(prj):  # noqa: F811
    cell = lambda src, out=(): {"cell_type": "code", "source": src, "outputs": list(out)}  # noqa: E731
    (prj.code / "a.ipynb").write_text(json.dumps({"cells": [
        cell("import numpy as np, matplotlib.pyplot as plt", [{"data": {"image/png": "A" * (4 << 20)}}]), cell("plt.plot(np.random.rand(50))")]}))
    assert any("a.ipynb" in f.title for f in run(prj, "code.random_to_result")["code.random_to_result"].findings)


def test_unread_data_is_reported(prj):  # noqa: F811
    import openpyxl
    prj, d = with_data(prj)
    (d / "x.parquet").write_bytes(b"PAR1")
    (d / "empty.csv").write_text("")
    (d / "bad.npy").write_bytes(b"nope")
    wb = openpyxl.Workbook()
    for i in range(20):
        wb.active.append([i, f"=A{i + 1}*2"])
    wb.save(d / "f.xlsx")
    r = run(prj, "numeric.data_sanity")["numeric.data_sanity"]
    assert r.status == "partial" and all(x in r.note for x in ("x.parquet", "empty.csv", "bad.npy", "f.xlsx"))


def test_wide_table_cap_is_reported(prj, monkeypatch):  # noqa: F811
    import numpy as np

    from preflight.checks import data_forensics
    monkeypatch.setattr(data_forensics, "MAX_COLS", 3)
    prj, d = with_data(prj)
    np.savetxt(d / "wide.csv", np.random.default_rng(987654321).normal(size=(60, 5)), delimiter=",", header="a,b,c,d,e", comments="", fmt="%.10f")
    r = run(prj, "randomness.prng_data")["randomness.prng_data"]
    assert r.status == "partial" and "只比对了前 3 列" in r.note


def test_image_only_pdf_is_not_ok(prj):  # noqa: F811
    d = pymupdf.open()
    for p in prj.paper.doc:
        d.new_page().insert_image(p.rect, pixmap=p.get_pixmap(dpi=60))
    os.unlink(prj.paper.pdf)
    d.save(prj.paper.pdf)
    R = run(prj, "text", "citation")
    assert R and all(r.status == "skipped" for r in R.values())


def test_tex_that_is_not_the_pdf(prj):  # noqa: F811
    d = prj.workdir.parent / "texsrc"
    (d / "t").mkdir(parents=True)
    (d / "main.tex").write_text(r"\documentclass{article}\begin{table}\input{t/r}\end{table}\cite{a}")
    (d / "t/r.tex").write_text(r"\caption{x}\begin{tabular}{lcc} M & A & B \\ Ours & 11.13 & 12.17 \\ Base & 10.19 & 10.23 \\ \end{tabular}")
    (d / "r.bib").write_text("@article{a, title={Attention is all you need}, author={Vaswani, Ashish}, year={2017}}")
    p = reload(prj, tex="texsrc")
    from preflight.checks.citations import get_refs
    from preflight.tables import all_tables
    T = all_tables(p)
    assert any(t.source == "tex" for t in T) and any(t.source == "pdf" for t in T)      # \input 的表读到了，PDF 的表也没丢
    assert any(r.pdf_only for r in get_refs(p)[0])
    r = run(p, "trace.source_match")["trace.source_match"]
    assert any(f.severity == Severity.HIGH for f in r.findings)


# ---------------------------------------------------------------- 归档
def test_rearchive_keeps_history(prj):  # noqa: F811
    write_manifest(prj, prj.logs, False)
    f = next(p for p in prj.logs[0].iterdir() if p.is_file())
    f.write_text(f.read_text() + "0.999\n")
    write_manifest(prj, prj.logs, False)
    r = run(prj, "trace.archive")["trace.archive"]
    assert any(x.severity == Severity.HIGH and "重新归档" in x.title for x in r.findings)


def test_manifest_follows_the_folder(prj, tmp_path):  # noqa: F811
    write_manifest(prj, prj.logs, False)
    q = tmp_path / "copy"
    shutil.copytree(prj.workdir.parent, q)
    f = next(p for p in (q / prj.logs[0].name).iterdir() if p.is_file())
    f.write_text("改动")
    assert any(x.key == "changed" for x in run(Project.load(q), "trace.archive")["trace.archive"].findings)


# ---------------------------------------------------------------- 台账健壮性
def test_ledger_odd_text_and_parallel(prj):  # noqa: F811
    audit(prj, F())
    actions.answer(prj, {"A1": {"value": "yes", "note": "a\u2028b\u2029c\x85d"}}, actor="甲")
    T = [threading.Thread(target=lambda: [Ledger(prj).append("answer", {"ai_note": "x"}, "甲", "first_author") for _ in range(10)]) for _ in range(6)]
    [t.start() for t in T]
    [t.join() for t in T]
    led = Ledger(prj)
    assert led.verify() == [] and len(led.events()) == 62


def test_same_key_findings_stay_separate(monkeypatch, prj):  # noqa: F811
    from preflight import registry
    from preflight.registry import load_all
    c = load_all()["code.leakage"]
    monkeypatch.setattr(registry.REGISTRY["code.leakage"], "func", lambda p, r: r.findings.extend([F("甲"), F("乙"), F("甲")]))
    fs = run(prj, "code.leakage")["code.leakage"].findings
    assert c and len(fs) == 2 and len({f.fingerprint for f in fs}) == 2


# ---------------------------------------------------------------- 命令行与网页
def test_exit_codes_do_not_collide(prj, capsys, monkeypatch):  # noqa: F811
    with pytest.raises(SystemExit) as e:
        cli.main(["gate", "--nope"])
    assert e.value.code == 4
    monkeypatch.setattr("preflight.report.write", lambda *a: 1 / 0)
    assert cli.main(["sign", str(prj.workdir.parent), "--name", "甲"]) == 4


def test_init_quotes_paths(tmp_path):
    d = tmp_path / "a # b"
    d.mkdir()
    doc = pymupdf.open()
    doc.new_page()
    doc.save(d / "paper: v2 #1.pdf")
    assert cli.main(["init", str(d)]) == 0
    assert Project.load(d).paper.pdf.name == "paper: v2 #1.pdf"


def test_web_key_and_live_pdf(prj, capsys):  # noqa: F811
    import time

    from preflight.server import serve
    passed(prj)
    root = prj.workdir.parent
    threading.Thread(target=serve, args=(lambda: Project.load(root), 8931, False), daemon=True).start()
    url = ""
    for _ in range(50):
        time.sleep(0.1)
        if m := re.search(r"http://\S+", capsys.readouterr().out):
            url = m.group(0)
            break
    with pytest.raises(urllib.error.HTTPError) as e:                       # 没有口令拿不到页面，也就拿不到写令牌
        urllib.request.urlopen(url.split("?")[0])
    assert e.value.code == 403
    get = lambda: urllib.request.urlopen(url).read().decode()  # noqa: E731
    assert '"verdict": "PASS"' in get()
    d = pymupdf.open(prj.paper.pdf)
    d[0].insert_text((50, 30), "changed")
    b = d.tobytes()
    Path(prj.paper.pdf).write_bytes(b)
    assert '"verdict": "PASS"' not in get()
    tok = re.search(r'"token": "([^"]+)"', get()).group(1)
    q = urllib.request.Request(url.split("?")[0] + "api/sign", json.dumps({"role": "advisor", "actor": "乙"}).encode(), {"X-Preflight-Token": tok})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(q)
    assert "改动" in e.value.read().decode()
