"""清单 → 说明 → 放行 → 签名 → 闸门 的完整流程与防篡改。"""
import json
import shutil
import subprocess

import pytest
import yaml

from preflight import actions, report
from preflight.context import Project
from preflight.gate import evaluate, items_for, load_checklist
from preflight.models import CheckResult, Finding, Severity
from preflight.store import Ledger, write_manifest


@pytest.fixture
def prj(demo, tmp_path):
    shutil.copytree(demo / "clean", tmp_path / "p")
    return Project.load(tmp_path / "p")


def F(ev="证据", sev=Severity.HIGH):
    return Finding("code.leakage", sev, "标题", ev, key="k")


def audit(prj, *f, required_skip=False):
    r = [CheckResult("code.leakage", "泄露", "ok", list(f), required=True)]
    if required_skip:
        r.append(CheckResult("citation.verify", "引用", "skipped", note="离线", required=True))
    rep = report.build(prj, r)
    report.register(prj, rep)


def fill(prj):
    cl = load_checklist(prj)
    actions.answer(prj, {i["id"]: {"value": "yes", "note": "已核对"} for i in items_for(cl, "standard")}, "standard", ["润色/翻译"], "仅润色", actor="甲")


def verdict(prj):
    return evaluate(prj, report.load(prj))


def signed(prj):
    actions.sign(prj, "first_author", actor="甲")
    actions.sign(prj, "advisor", actor="乙")


def test_pass_then_stale(prj):
    assert verdict(prj)["verdict"] == "INCOMPLETE"
    audit(prj)
    with pytest.raises(ValueError, match="清单"):
        actions.sign(prj, "first_author", actor="甲")
    fill(prj)
    signed(prj)
    assert verdict(prj)["verdict"] == "PASS"
    # 改清单 → 签名失效
    actions.answer(prj, {"A1": {"value": "yes", "note": "换了路径"}}, actor="甲")
    assert verdict(prj)["verdict"] == "INCOMPLETE"
    signed(prj)
    assert verdict(prj)["verdict"] == "PASS"
    # 改日志 → 报告过期
    f = prj.logs[0] / "eval.log"
    f.write_text(f.read_text() + "x")
    assert any("日志" in x for x in verdict(prj)["incomplete"])


def test_high_needs_both_and_evidence_binding(prj):
    f = F()
    audit(prj, f)
    fill(prj)
    fp = f.fingerprint
    with pytest.raises(ValueError, match="尚未说明"):
        actions.waive(prj, fp, "ok", actor="乙")
    actions.explain(prj, fp, "这是独立任务的数据", actor="甲")
    signed(prj)
    assert verdict(prj)["verdict"] == "REVIEW"
    actions.waive(prj, fp, "已看过代码", actor="乙")
    signed(prj)
    assert verdict(prj)["verdict"] == "PASS"
    audit(prj, F("证据变多了"))
    signed(prj)
    assert verdict(prj)["verdict"] == "REVIEW"      # 旧说明不适用于新证据


def test_blocker_and_skipped(prj):
    audit(prj, F(sev=Severity.BLOCKER), required_skip=True)
    fill(prj)
    signed(prj)
    v = verdict(prj)
    assert v["verdict"] == "BLOCK" and any("引用" in x for x in v["incomplete"])


def test_same_person_and_self_waive(prj):
    audit(prj, required_skip=True)
    fill(prj)
    actions.waive(prj, "check:citation.verify", "不需要", actor="甲")
    actions.sign(prj, "first_author", actor="甲")
    actions.sign(prj, "advisor", actor="甲")
    s = " ".join(verdict(prj)["incomplete"])
    assert "同一人" in s and "本人放行" in s


def test_ledger_tamper(prj):
    audit(prj, F())
    fill(prj)
    led = Ledger(prj)
    assert led.verify() == []
    L = led.path.read_text().splitlines()
    e = json.loads(L[0])
    e["data"]["report_sha"] = "0" * 64
    led.path.write_text("\n".join([json.dumps(e, ensure_ascii=False), *L[1:]]) + "\n")
    assert led.verify()


def test_report_tamper(prj):
    audit(prj, F())
    p = prj.workdir / "report.json"
    d = json.loads(p.read_text())
    d["checks"][0]["findings"] = []
    p.write_text(json.dumps(d, ensure_ascii=False))
    assert any("报告" in x for x in verdict(prj)["incomplete"])


def test_strict_ssh(prj, tmp_path):
    k = tmp_path / "k"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(k)], check=True)
    k2 = tmp_path / "k2"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(k2)], check=True)
    (tmp_path / "roster.yaml").write_text(yaml.safe_dump({"members": [{"name": "乙", "role": "advisor", "key": k.with_suffix(".pub").read_text()}]}, allow_unicode=True))
    prj.config["roster"] = str(tmp_path / "roster.yaml")
    audit(prj)
    fill(prj)
    with pytest.raises(RuntimeError, match="SSH"):
        actions.sign(prj, "advisor", actor="乙")
    with pytest.raises(RuntimeError, match="不符"):
        actions.sign(prj, "advisor", actor="乙", ssh_key=str(k2))
    actions.sign(prj, "advisor", actor="乙", ssh_key=str(k))
    assert Ledger(prj).state()["signs"][0]["ssh"]


def test_archive(prj):
    from preflight.runner import run_checks
    write_manifest(prj, prj.logs, True)
    r = run_checks(prj, ["trace.archive"])[0]
    assert not r.findings
    f = prj.logs[0] / "eval.log"
    f.chmod(0o644)
    f.write_text("改动")
    assert run_checks(prj, ["trace.archive"])[0].findings[0].severity == Severity.HIGH


def test_html_escaping(prj):
    audit(prj, F("</script><script>alert(1)</script>"))
    h = report.html(report.view(prj))
    assert "<script>alert(1)" not in h
