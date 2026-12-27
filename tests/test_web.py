"""网页系统：账号、权限、上传、轮到谁、签名与退回。用一份没有参考文献的小 PDF 走真实审核进程（不联网、不用 LLM）。"""
import io
import re
import time

import pymupdf
import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from preflight.web.app import create_app  # noqa: E402


def make_pdf(extra=""):
    d = pymupdf.open()
    p = d.new_page()
    p.insert_text((72, 90), "A Small Study of Nothing in Particular", fontsize=18)
    for i in range(30):
        p.insert_text((72, 130 + 18 * i), f"Sentence number {i} explains the experiment in plain words and adds no claims. {extra if i == 9 else ''}", fontsize=9)
    return d.tobytes()


class U:
    def __init__(self, app):
        self.c = TestClient(app)

    def __call__(self, path, body=None, **kw):
        h = {"X-CSRF": ((self.c.get("/api/boot").json()["me"]) or {}).get("csrf", "")}
        return self.c.get("/api" + path) if body is None and not kw else self.c.post("/api" + path, json=body, headers=h) if not kw else self.c.post("/api" + path, headers=h, **kw)

    def ok(self, *a, **k):
        r = self(*a, **k)
        assert r.status_code == 200, r.text
        return r.json()


def wait(u, pid):
    for _ in range(240):
        d = u.ok(f"/papers/{pid}")
        if d["paper"]["status"]["key"] != "running":
            return d
        time.sleep(.5)
    raise AssertionError("审核超时")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_app(tmp_path_factory.mktemp("web"))
    with TestClient(app):
        adv, stu, other = U(app), U(app), U(app)
        assert adv("/setup", dict(code="错", name="导师甲", login="adv", password="12345678")).status_code == 403
        adv.ok("/setup", dict(code=app.state.setup, name="导师甲", login="adv", password="12345678", role="advisor"))
        for u, n, lg in ((stu, "学生乙", "stu"), (other, "学生丙", "other")):
            t = adv.ok("/people/invite", {"role": "member"})["token"]
            u.ok(f"/invite/{t}", dict(name=n, login=lg, password="12345678"))
            assert u(f"/invite/{t}", dict(name="x" + n, login=lg + "2", password="12345678")).status_code == 400      # 只能用一次
        aid = next(p["id"] for p in stu.ok("/people") if p["role"] == "advisor")
        pid = stu.ok("/papers", data={"advisor_id": aid}, files={"file": ("a.pdf", io.BytesIO(make_pdf("Certainly! Here is a revised version of the text.")), "application/pdf")})["id"]
        yield app, adv, stu, other, aid, pid, wait(stu, pid)


def test_auth_and_access(world):
    app, adv, stu, other, aid, pid, d = world
    anon = U(app)
    assert anon("/papers").status_code == 401 and anon(f"/papers/{pid}").status_code == 401
    assert anon.c.get(f"/api/papers/{pid}/v1.pdf").status_code == 401 and anon.c.get(f"/api/papers/{pid}/v1/p1.jpg").status_code == 401
    for path in (f"/papers/{pid}", f"/papers/{pid}/v1.pdf", f"/papers/{pid}/v1/p1.jpg", f"/papers/{pid}/log"):
        assert other(path).status_code == 404                                    # 别人的论文连存在与否都不透露
    assert other("/papers").json() == []
    assert stu("/people/invite", {"role": "advisor"}).status_code == 403 and stu("/admin").status_code == 403
    assert stu.c.post(f"/api/papers/{pid}/sign", json={}).status_code == 403      # 没带页面令牌
    assert "login" not in stu.ok("/people")[0]
    r = stu.c.get("/")
    assert "default-src 'none'" in r.headers["content-security-policy"] and "投稿前审核" in r.text


def test_upload_rejects(world):
    app, adv, stu, other, aid, pid, d = world
    f = lambda b, n="a.pdf": {"file": (n, io.BytesIO(b), "application/pdf")}  # noqa: E731
    assert "不是 PDF" in stu("/papers", data={"advisor_id": aid}, files=f(b"hello")).text
    scan = pymupdf.open()
    for _ in range(3):
        scan.new_page().draw_rect((50, 50, 400, 600), fill=(.5, .5, .5))
    assert "扫描件" in stu("/papers", data={"advisor_id": aid}, files=f(scan.tobytes())).text
    assert "打不开" in stu("/papers", data={"advisor_id": aid}, files=f(b"%PDF-1.4 broken")).text
    assert "密码" in stu("/papers", data={"advisor_id": aid}, files=f(pymupdf.open("pdf", make_pdf()).tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y"))).text
    assert "自己" in adv("/papers", data={"advisor_id": aid}, files=f(make_pdf())).text
    same = stu.c.get(f"/api/papers/{pid}/v1.pdf").content
    assert "没有改动" in stu(f"/papers/{pid}/versions", files=f(same)).text
    assert adv(f"/papers/{pid}/versions", files=f(make_pdf("z"))).status_code == 403


def test_flow(world):
    app, adv, stu, other, aid, pid, d = world
    assert d["paper"]["status"]["key"] == "author", d["versions"]
    assert d["paper"]["title"].startswith("A Small Study")
    f = next(f for f in d["findings"] if f["check"] == "text.llm_residue")
    assert f["locate"] and f["locate"][0]["page"] == 1
    sha = d["report"]["sha"]
    post = lambda u, op, **b: u(f"/papers/{pid}/{op}", {**b, "report": sha})  # noqa: E731
    assert "说明" in post(stu, "sign").text                                       # 问题没处理完不能签
    assert post(adv, "explain", fingerprint=f["fingerprint"], text="替学生写说明").status_code == 403
    assert "尚未说明" in post(adv, "waive", fingerprint=f["fingerprint"], text="直接放行").text
    for x in d["todo"]["explain"]:
        r = post(stu, "explain", fingerprint=x, text="已核对，内容没有错")
        assert r.status_code == 200, r.text
    assert "清单" in post(stu, "sign").text
    its = d["checklist"]["items"]
    assert post(stu, "answer", answers={i["id"]: {"value": "yes", "note": "归档在 /data/x"} for i in its}, ai_stages=["润色翻译"]).status_code == 200
    assert "还没有签名" in post(adv, "sign").text
    d = post(stu, "sign").json()
    assert d["paper"]["status"]["key"] == "advisor" and d["paper"]["status"]["turn"] == "advisor"
    assert "需要你先确认" in post(adv, "sign").text
    assert post(stu, "waive", fingerprint=f["fingerprint"], text="自己放行自己").status_code == 403
    # 退回 → 轮到作者 → 重签
    assert post(adv, "return", text="请补充第 2 点").json()["paper"]["status"]["key"] == "returned"
    assert post(stu, "sign").json()["paper"]["status"]["key"] == "advisor"
    d = adv.ok(f"/papers/{pid}")
    for x in d["todo"]["waive"] + d["todo"]["checks"]:
        r = post(adv, "waive", fingerprint=x, text="人工核对过")
        assert r.status_code == 200, r.text
    d = post(adv, "sign").json()
    assert d["paper"]["status"]["key"] == "pass" and d["gate"]["verdict"] == "PASS"
    # 清单一改，签名失效
    d = post(stu, "answer", ai_note="补一句").json()
    assert d["paper"]["status"]["key"] == "author" and d["gate"]["verdict"] != "PASS"
    log = stu.ok(f"/papers/{pid}/log")
    assert not log["problems"] and {"sign", "return", "waive", "explain"} <= {e["type"] for e in log["events"]}
    assert post(stu, "feedback", fingerprint=f["fingerprint"], note="论文在举例").status_code == 200
    assert adv.ok("/admin")["feedback"][0]["note"] == "论文在举例"
    # 新版：旧报告的操作被拒绝，已解决的问题列出来
    assert stu(f"/papers/{pid}/versions", data={"note": "删掉残留"}, files={"file": ("b.pdf", io.BytesIO(make_pdf()), "application/pdf")}).status_code == 200
    d = wait(stu, pid)
    assert d["paper"]["version"] == 2 and any("AI 对话残留" in x["title"] for x in d["diff"]["resolved"]), d["diff"]
    assert post(stu, "sign").status_code == 409


def test_stale_rules(world, monkeypatch):
    """审核之后清单或规则变了（系统升级）：一开始就提示重新审核，而不是等到签名才拒绝；重审后说明和清单还在。"""
    import preflight.web.app as W
    app, adv, stu, other, aid, *_ = world
    pid = stu.ok("/papers", data={"advisor_id": aid}, files={"file": ("s.pdf", io.BytesIO(make_pdf("Certainly! Here is another version of the text.")), "application/pdf")})["id"]
    d = wait(stu, pid)
    assert not d["paper"]["status"]["stale"]
    fp = d["todo"]["explain"][0]
    stu.ok(f"/papers/{pid}/explain", {"fingerprint": fp, "text": "已经删除这句话并检查全文", "report": d["report"]["sha"]})
    with monkeypatch.context() as m:
        m.setattr(W, "policy", lambda prj: {"scope": "pdf", "checklist": "新规则"})
        s = stu.ok(f"/papers/{pid}")["paper"]["status"]
        assert s["stale"] and s["turn"] == "author" and s["zh"] == "需要重新审核"
    stu.ok(f"/papers/{pid}/retry", {})
    d = wait(stu, pid)
    assert not d["paper"]["status"]["stale"] and fp not in d["todo"]["explain"]


def test_login_throttle(world):
    app, *_ = world
    u = U(app)
    codes = [u("/login", dict(login="stu", password="wrong")).status_code for _ in range(9)]
    assert codes[0] == 401 and codes[-1] == 429


def test_password_not_stored(world):
    app, *_ = world
    pw = app.state.db.one("select pw from users where login='stu'")["pw"]
    assert "12345678" not in pw and re.fullmatch(r"[0-9a-f]{32}\$[0-9a-f]{128}", pw)


FAKE = '''#!{py}
import json, os, sys
a = sys.argv; q = sys.stdin.read(); chat = "论文助手" in a[a.index("--system-prompt") + 1]
def e(o): print(json.dumps(o, ensure_ascii=False), flush=True)
e({{"type": "assistant", "message": {{"content": [{{"type": "tool_use", "name": "mcp__preflight__view_page", "input": {{"page": 1}}}}]}}}})
t = ("续" if "--fork-session" not in a else "首") + "：见 p.1。" + ("带上了问题" if "正在讨论" in q else "") if chat else "没有查完"
if chat: e({{"type": "stream_event", "event": {{"type": "content_block_delta", "delta": {{"type": "text_delta", "text": t}}}}}})
e({{"type": "result", "result": t, "session_id": "s" + str(os.getpid()), "num_turns": 1, "usage": {{"input_tokens": 1, "output_tokens": 1}}, "modelUsage": {{"fake": {{}}}}}})
'''


def test_agent_and_chat(tmp_path, monkeypatch):
    """Agent 没查完不能算通过；对话按人隔离、只有作者和导师能用、保密稿不能用。"""
    import os
    import sys
    (tmp_path / "bin").mkdir()
    f = tmp_path / "bin" / "claude"
    f.write_text(FAKE.format(py=sys.executable))
    f.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    app = create_app(tmp_path / "d", agent="claude")
    with TestClient(app):
        adv, stu, adm = U(app), U(app), U(app)
        adm.ok("/setup", dict(code=app.state.setup, name="管理员", login="adm", password="12345678", role="member"))
        for u, n, r in ((stu, "学生乙", "member"), (adv, "导师甲", "advisor")):
            u.ok(f"/invite/{adm.ok('/people/invite', {'role': r})['token']}", dict(name=n, login=r, password="12345678"))
        aid = next(p["id"] for p in stu.ok("/people") if p["role"] == "advisor")
        up = lambda **k: stu.ok("/papers", data={"advisor_id": aid, **k}, files={"file": ("a.pdf", io.BytesIO(make_pdf("Certainly! Here is a revised version of the text.")), "application/pdf")})["id"]  # noqa: E731
        assert stu.ok("/boot")["llm"] == "Claude"                                   # 提交页据此说明论文会发给谁、并给出保密选项
        pid, sec = up(), up(private="1")
        d = wait(stu, pid)
        assert d["chat"] and next(c for c in d["checks"] if c["check"] == "logic.agent")["status"] == "partial" and "check:logic.agent" in d["todo"]["checks"]
        assert not any(c["check"].startswith("logic.") and c["check"] != "logic.agent" for c in d["checks"])

        def ask(u, **b):
            u.ok(f"/papers/{pid}/chat", b)
            for _ in range(100):
                m = u.ok(f"/papers/{pid}/chat")["messages"][-1]
                if m["state"] != "running":
                    return m
                time.sleep(.2)
        assert ask(stu, text="有什么问题")["text"].startswith("首：见 p.1")
        assert ask(stu, text="这条呢", fingerprint=d["findings"][0]["fingerprint"], page=1)["text"] == "续：见 p.1。带上了问题"
        assert adv.ok(f"/papers/{pid}/chat")["messages"] == []                       # 导师看不到学生问了什么
        assert ask(adv, text="风险在哪")["text"].startswith("首")
        assert len(stu.ok(f"/papers/{pid}/chat")["messages"]) == 4
        assert adm(f"/papers/{pid}/chat").status_code == 403 and U(app)(f"/papers/{pid}/chat").status_code == 401
        assert stu(f"/papers/{pid}/chat", {"text": " "}).status_code == 400 and stu(f"/papers/{pid}/chat", {"text": "x", "fingerprint": "没有"}).status_code == 400
        assert not wait(stu, sec)["chat"] and stu(f"/papers/{sec}/chat", {"text": "x"}).status_code == 400

        # 审核深度：默认深度审查；快速检查之后可以用同一份 PDF 补做深度审查；保密稿没有这个选项
        root = lambda i: tmp_path / "d" / "papers" / i  # noqa: E731
        cfg = lambda i: yaml.safe_load((root(i) / "preflight.yaml").read_text())  # noqa: E731
        dep = lambda i: [v["depth"] for v in stu.ok(f"/papers/{i}")["versions"]]  # noqa: E731
        assert stu.ok("/boot")["depth"] and dep(pid) == ["deep"] and cfg(pid)["depth"] == "deep" and dep(sec) == [""] and "agent" not in cfg(sec)
        assert stu("/papers", data={"advisor_id": aid, "depth": "x"}, files={"file": ("a.pdf", io.BytesIO(make_pdf("b")), "application/pdf")}).status_code == 400
        q = up(depth="quick")
        assert wait(stu, q)["versions"][0]["depth"] == "quick" and cfg(q)["depth"] == "quick"
        assert adv(f"/papers/{q}/deepen", {}).status_code == 403 and stu(f"/papers/{sec}/deepen", {}).status_code == 400 and stu(f"/papers/{pid}/deepen", {}).status_code == 400
        assert stu.ok(f"/papers/{q}/deepen", {})["n"] == 2
        d = wait(stu, q)
        assert dep(q) == ["quick", "deep"] and cfg(q)["depth"] == "deep" and d["diff"] and d["versions"][0]["sha"] == d["versions"][1]["sha"]
        assert stu(f"/papers/{q}/deepen", {}).status_code == 400


def test_old_database(tmp_path):
    """0.3 的数据没有“审核深度”这一列，升级后旧记录要能照常打开。"""
    import sqlite3

    from preflight.web.db import DB, SCHEMA
    c = sqlite3.connect(tmp_path / "x.db")
    c.executescript(SCHEMA.replace(", depth text not null default ''", ""))
    c.execute("insert into versions(paper_id,n,state) values('p',1,'done')")
    c.commit()
    c.close()
    for _ in range(2):
        assert DB(tmp_path / "x.db").one("select * from versions")["depth"] == ""
