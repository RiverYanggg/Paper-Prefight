"""网页服务。`preflight serve --data <目录>`

规则都在 gate.py / actions.py；这里只管账号、权限、上传、排队，以及“现在轮到谁”。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pymupdf
import yaml
from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .. import __version__, actions, match, report
from ..context import Project, sha256_file
from ..gate import checklist_digest, checklist_problems, evaluate, items_for, live, load_checklist, policy
from ..models import CATEGORIES
from ..store import ROLES, Ledger
from .db import DB, DUMMY, check_pw, hash_pw, sha

STATIC = Path(__file__).parent / "static"
MAX_PDF = 80 << 20
LLM_NAME = {"none": "", "deepseek": "DeepSeek", "claude": "Claude Code", "anthropic": "Anthropic", "codex": "Codex", "openai": "自定义模型接口"}
AGENT_NAME = {"": "", "deepseek": "DeepSeek", "claude": "Claude", "codex": "Codex"}
CHATS = 4                                        # 全组同时回答的提问数
NEED = ("MEDIUM", "HIGH", "BLOCKER")
bad = lambda m, c=400: HTTPException(c, m)  # noqa: E731


def readable(p: Path):
    """上传时就拦下查不了的文件：打不开、加密、扫描件（没有文字，几乎所有检查都做不了，白等几分钟）。"""
    try:
        d = pymupdf.open(p)
        if d.needs_pass:
            raise bad("这份 PDF 有打开密码，请去掉密码后再传")
        pages = list(range(len(d)))[:: max(1, len(d) // 12)]
        n = sum(len(d[i].get_text().strip()) for i in pages)
    except HTTPException:
        raise
    except Exception:
        raise bad("这份 PDF 打不开，可能已损坏，请重新导出") from None
    if n < 100 * len(pages):
        raise bad("这份 PDF 是扫描件或图片，里面没有可读取的文字，查不了。请从 LaTeX 或 Word 直接导出 PDF")


def create_app(data: Path, llm: str = "none", llm_model: str = "", workers: int = 2, lab: str = "", https: bool = False, agent: str = "", agent_model: str = "") -> FastAPI:
    data = Path(data).expanduser().resolve()
    (data / "papers").mkdir(parents=True, exist_ok=True)
    data.chmod(0o700)
    db = DB(data / "preflight.db")
    @asynccontextmanager
    async def lifespan(_):
        threading.Thread(target=loop, daemon=True).start()
        yield
        stop.set()
        for p in [*procs.values(), *talks.values()]:
            p.terminate()

    app = FastAPI(title="Preflight", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db, app.state.setup = db, secrets.token_urlsafe(9)
    locks: dict[str, threading.RLock] = {}
    fails: dict[str, list[float]] = {}
    plock = lambda pid: locks.setdefault(pid, threading.RLock())  # noqa: E731

    # ------------------------------------------------------------ 排队与后台审核
    procs: dict[tuple, subprocess.Popen] = {}
    talks: dict[int, subprocess.Popen] = {}                                        # 正在回答的提问：消息编号 → 进程
    ai = AGENT_NAME[agent] if agent else LLM_NAME.get(llm, llm)
    stop = threading.Event()

    def loop():
        db.run("update versions set state='queued' where state='running'")          # 上次没跑完就关了服务
        db.run("update messages set state='failed', text='服务重启，这次没有答完，请重新提问' where state='running'")
        while not stop.wait(1.0):
            try:
                tick()
            except Exception as e:
                print("排队线程出错：", e, file=sys.stderr, flush=True)

    def tick():
        for (pid, n), p in list(procs.items()):
            rc = p.poll()
            if rc is None:
                continue
            procs.pop((pid, n))
            vd = root(pid) / "versions" / f"v{n}"
            err = "" if rc == 0 else (vd / "error.txt").read_text() if (vd / "error.txt").exists() else f"审核进程异常退出（{rc}）"
            db.run("update versions set state=?, error=?, finished=? where paper_id=? and n=?", "failed" if rc else "done", err, time.time(), pid, n)
            if not rc:
                t = json.loads((vd / "report.json").read_text()).get("title") or ""
                p0 = db.one("select title from papers where id=?", pid)
                if p0 and p0["title"].startswith("\u200b") and t:                   # 作者没填题目，用 PDF 里识别到的
                    db.run("update papers set title=? where id=?", t, pid)
        for m, p in list(talks.items()):
            if p.poll() is not None:
                talks.pop(m)
                settle(db.one("select * from messages where id=?", m))
        for v in db.all("select * from versions where state='queued' order by uploaded")[:max(0, workers - len(procs))]:
            pid, n = v["paper_id"], v["n"]
            vd = root(pid) / "versions" / f"v{n}"
            vd.mkdir(exist_ok=True)
            (vd / "error.txt").unlink(missing_ok=True)
            with open(vd / "worker.log", "w") as log:
                procs[(pid, n)] = subprocess.Popen([sys.executable, "-m", "preflight.web.worker", str(root(pid)), str(n)], stdout=log, stderr=log,
                                                   cwd=Path(__file__).resolve().parents[2], env={**os.environ, "OMP_NUM_THREADS": "2"})
            db.run("update versions set state='running', started=? where paper_id=? and n=?", time.time(), pid, n)

    # ------------------------------------------------------------ 安全
    @app.middleware("http")
    async def headers(req: Request, call_next):
        r = await call_next(req)
        r.headers.update({"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                          "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; font-src 'self'; form-action 'none'; base-uri 'none'"})
        if req.url.path.startswith("/api") and "cache-control" not in r.headers:
            r.headers["Cache-Control"] = "no-store"
        return r

    @app.exception_handler(ValueError)
    async def _ve(_, e):
        return JSONResponse({"detail": str(e)}, 400)

    def me(req: Request) -> dict:
        s = db.one("select s.csrf, s.expires, u.* from sessions s join users u on u.id=s.user_id where s.token=? and u.active=1", sha(req.cookies.get("pf", "")))
        if not s or s["expires"] < time.time():
            raise bad("请先登录", 401)
        if req.method not in ("GET", "HEAD") and not secrets.compare_digest(req.headers.get("x-csrf", "").encode(), s["csrf"].encode()):
            raise bad("页面已过期，请刷新后重试", 403)
        return s

    def admin(u=Depends(me)):
        if not u["admin"]:
            raise bad("只有管理员可以操作", 403)
        return u

    root = lambda pid: data / "papers" / pid  # noqa: E731

    def paper(pid: str, u: dict) -> dict:
        p = db.one("select * from papers where id=?", pid)
        if not p or not (u["admin"] or u["id"] in (p["author_id"], p["advisor_id"])):
            raise bad("没有这篇论文，或你没有权限查看", 404)
        return p

    def login(resp: Response, uid: int):
        t, _ = db.session(uid)
        resp.set_cookie("pf", t, max_age=14 * 86400, httponly=True, samesite="lax", secure=https)

    def new_user(b: dict, role: str, adm=0) -> int:
        lg, nm, pw = (str(b.get(k, "")).strip() for k in ("login", "name", "password"))
        if not re.fullmatch(r"[A-Za-z0-9_.@-]{2,40}", lg):
            raise bad("用户名请用 2–40 位字母、数字或 . _ - @")
        if not 1 < len(nm) <= 30:
            raise bad("请填写真实姓名（用于签名）")
        if len(pw) < 8:
            raise bad("密码至少 8 位")
        with db.lock:
            if db.one("select 1 from users where login=? or name=?", lg, nm):
                raise bad("用户名或姓名已被使用；重名时请在姓名后加标注，如“张三（博22）”")
            db.run("insert into users(login,name,pw,role,admin,created) values(?,?,?,?,?,?)", lg, nm, hash_pw(pw), role, adm, time.time())
            return db.one("select id from users where login=?", lg)["id"]

    # ------------------------------------------------------------ 账号
    @app.get("/api/boot")
    def boot(req: Request):
        try:
            u = me(req)
        except HTTPException:
            u = None
        return {"setup": not db.one("select 1 from users"), "lab": lab, "version": __version__, "llm": ai, "depth": bool(agent),
                "me": u and {k: u[k] for k in ("id", "login", "name", "role", "csrf")} | {"admin": bool(u["admin"])}}

    @app.post("/api/setup")
    def setup(resp: Response, b: dict = Body()):
        with db.lock:
            if db.one("select 1 from users"):
                raise bad("系统已经初始化过了", 403)
            if not secrets.compare_digest(str(b.get("code", "")).strip().encode(), app.state.setup.encode()):
                raise bad("初始化口令不对，请看启动服务的终端", 403)
            login(resp, new_user(b, "advisor" if b.get("role") == "advisor" else "member", 1))
        return {}

    @app.post("/api/login")
    def do_login(req: Request, resp: Response, b: dict = Body()):
        lg = str(b.get("login", "")).strip()
        k = f"{req.client.host if req.client else ''}|{lg.lower()}"
        now = time.time()
        fails[k] = [t for t in fails.get(k, []) if now - t < 600]
        if len(fails[k]) >= 8:
            raise bad("失败次数太多，请 10 分钟后再试", 429)
        u = db.one("select * from users where login=? and active=1", lg)
        if not check_pw(str(b.get("password", "")), u["pw"] if u else DUMMY) or not u:
            fails[k].append(now)
            raise bad("用户名或密码不对", 401)
        fails.pop(k, None)
        login(resp, u["id"])
        return {}

    @app.post("/api/logout")
    def logout(req: Request, resp: Response, u=Depends(me)):
        db.run("delete from sessions where token=?", sha(req.cookies.get("pf", "")))
        resp.delete_cookie("pf")
        return {}

    def _inv(t: str) -> dict:
        i = db.one("select * from invites where token=? and used is null and expires>?", sha(t), time.time())
        if not i:
            raise bad("链接无效、已用过或已过期，请向管理员要新的")
        return i

    @app.get("/api/invite/{t}")
    def invite_info(t: str):
        i = _inv(t)
        return {"role": i["role"], "reset": bool(i["user_id"]), "login": i["user_id"] and db.one("select login from users where id=?", i["user_id"])["login"]}

    @app.post("/api/invite/{t}")
    def invite_use(t: str, resp: Response, b: dict = Body()):
        with db.lock:
            i = _inv(t)
            if i["user_id"]:
                if len(str(b.get("password", ""))) < 8:
                    raise bad("密码至少 8 位")
                db.run("update users set pw=? where id=?", hash_pw(str(b["password"])), i["user_id"])
                db.run("delete from sessions where user_id=?", i["user_id"])
                uid = i["user_id"]
            else:
                uid = new_user(b, i["role"])
            db.run("update invites set used=? where token=?", time.time(), sha(t))
        login(resp, uid)
        return {}

    @app.get("/api/people")
    def people(u=Depends(me)):
        return [{"id": x["id"], "name": x["name"], "role": x["role"], **({"login": x["login"], "admin": x["admin"], "active": x["active"], "created": x["created"]} if u["admin"] else {})}
                for x in db.all("select * from users order by role, name") if x["active"] or u["admin"]]

    @app.post("/api/people/invite")
    def mk_invite(b: dict = Body(), u=Depends(admin)):
        if b.get("user_id"):
            x = db.one("select * from users where id=?", b["user_id"])
            if not x:
                raise bad("没有这个人")
            return {"token": db.invite(x["role"], u["id"], x["id"], 2)}
        if b.get("role") not in ("member", "advisor"):
            raise bad("角色无效")
        return {"token": db.invite(b["role"], u["id"])}

    @app.post("/api/people/{uid}")
    def edit_person(uid: int, b: dict = Body(), u=Depends(admin)):
        if uid == u["id"] and (b.get("active") == 0 or b.get("admin") == 0):
            raise bad("不能停用自己或取消自己的管理员身份")
        for k, ok in (("role", ("member", "advisor")), ("active", (0, 1)), ("admin", (0, 1))):
            if k in b:
                if b[k] not in ok:
                    raise bad("参数无效")
                db.run(f"update users set {k}=? where id=?", b[k], uid)
        if b.get("active") == 0:
            db.run("delete from sessions where user_id=?", uid)
        return {}

    # ------------------------------------------------------------ 论文状态
    def versions(pid):
        return db.all("select v.*, u.name by_name from versions v left join users u on u.id=v.by_id where paper_id=? order by n", pid)

    def status(p: dict, V: list[dict]) -> dict:
        """流程状态 + 现在轮到谁。所有页面都用这一个函数，不各自判断。"""
        v = V[-1]
        if v["state"] in ("queued", "running"):
            return {"key": "running", "zh": "排队中" if v["state"] == "queued" else "审核中", "turn": None}
        if v["state"] == "failed":
            return {"key": "failed", "zh": "审核没有完成", "turn": "author"}
        prj = Project.load(root(p["id"]))
        rep = report.load(prj)
        g, led = evaluate(prj, rep), Ledger(prj)
        st = live(led.state(), rep["checks"])
        fs = [f for c in rep["checks"] for f in c["findings"] if f["severity"] in NEED]
        cl = load_checklist(prj)
        items = items_for(cl, st["tier"])
        dig = checklist_digest(st)
        ok = lambda r: next((s for s in reversed(st["signs"]) if s["role"] == r and s["report_sha"] == rep["sha"] and s["checklist"] == dig), None)  # noqa: E731
        a = ok("first_author")
        ret = next((e for e in reversed(led.events()) if e["type"] in ("return", "sign", "audit")), None)
        ret = ret if ret and ret["type"] == "return" else None
        if g["verdict"] == "PASS":
            s = {"key": "pass", "zh": "可以投稿", "turn": None}
        elif ret:
            s = {"key": "returned", "zh": "退回修改", "turn": "author"}
        elif a:
            s = {"key": "advisor", "zh": "待导师确认", "turn": "advisor"}
        else:
            s = {"key": "author", "zh": "待作者处理", "turn": "author"}
        # 清单或放行规则在审核之后变过（例如系统升级）：签名会被拒，所以一开始就告诉作者
        s["stale"] = {"scope": "full", **(rep.get("policy") or {})} != policy(prj)
        if s["stale"]:
            s |= {"key": "author", "zh": "需要重新审核", "turn": "author"}
        return s | {"need": len(fs), "open": sum(f["fingerprint"] not in st["explain"] for f in fs), "blockers": sum(f["severity"] == "BLOCKER" for f in fs),
                    "answered": sum(bool(st["answers"].get(i["id"], {}).get("value")) for i in items), "items": len(items), "returned": ret and {"text": ret["data"]["text"], "actor": ret["actor"], "ts": ret["ts"]},
                    "_": (prj, rep, g, st, cl, a, ok("advisor"))}

    def card(p, V=None):
        V = V or versions(p["id"])
        try:
            s = {k: v for k, v in status(p, V).items() if k != "_"}
        except Exception as e:                                   # 一篇坏了不能拖垮整个列表
            s = {"key": "failed", "zh": "读取失败", "turn": None, "error": str(e)}
        nm = {u["id"]: u["name"] for u in db.all("select id,name from users")}
        return {**{k: p[k] for k in ("id", "venue", "deadline", "created", "archived", "author_id", "advisor_id", "private")}, "title": p["title"].lstrip("\u200b"),
                "author": nm.get(p["author_id"]), "advisor": nm.get(p["advisor_id"]), "version": V[-1]["n"], "uploaded": V[-1]["uploaded"], "status": s}

    @app.get("/api/papers")
    def papers(u=Depends(me)):
        P = db.all("select * from papers order by created desc") if u["admin"] else db.all("select * from papers where author_id=? or advisor_id=? order by created desc", u["id"], u["id"])
        return [card(p) for p in P]

    def _store(pid: str, n: int, f: UploadFile, u: dict, note: str):
        vdir = root(pid) / "versions"
        vdir.mkdir(parents=True, exist_ok=True)
        dst, size = vdir / f"v{n}.pdf", 0
        tmp = vdir / f"up-{secrets.token_hex(6)}"
        try:
            with open(tmp, "wb") as o:
                while b := f.file.read(1 << 20):
                    size += len(b)
                    if size > MAX_PDF:
                        raise bad("PDF 超过 80 MB，请压缩图片后再传", 413)
                    o.write(b)
            with open(tmp, "rb") as fh:
                if b"%PDF-" not in fh.read(1024):
                    raise bad("这不是 PDF 文件")
            readable(tmp)
            h = sha256_file(tmp)
            last = db.one("select sha, n from versions where paper_id=? and state!='failed' order by n desc limit 1", pid)
            if last and last["sha"] == h:
                raise bad(f"和 v{last['n']} 是同一个文件，没有改动")
            os.replace(tmp, dst)
        finally:
            tmp.unlink(missing_ok=True)
        return h, os.path.basename(f.filename or "paper.pdf")[:120]

    def _depth(p_private, depth) -> str:
        """深度审查（默认）多一步分头预读；没有 AI 时两者没有区别，记为空。"""
        if depth not in ("deep", "quick"):
            raise bad("审核深度不对")
        return "" if p_private or not agent else depth

    def _config(pid, n, private, depth):
        c = {"pdf": f"versions/v{n}.pdf", "scope": "pdf", "llm": "none" if private or agent else llm, "llm_model": "" if private or agent else llm_model, "web": True}
        if agent and not private:
            c |= {"agent": agent, "agent_model": agent_model, "depth": depth}
        (root(pid) / "preflight.yaml").write_text(yaml.safe_dump(c, allow_unicode=True), encoding="utf-8")

    @app.post("/api/papers")
    def create(u=Depends(me), file: UploadFile = File(), title: str = Form(""), venue: str = Form(""), deadline: str = Form(""), advisor_id: int = Form(), private: int = Form(0), depth: str = Form("deep")):
        depth = _depth(private, depth)
        a = db.one("select * from users where id=? and role='advisor' and active=1", advisor_id)
        if not a:
            raise bad("请选择导师或通讯作者")
        if a["id"] == u["id"]:
            raise bad("自己不能审批自己的论文，请选另一位导师")
        if deadline and not re.fullmatch(r"\d{4}-\d\d-\d\d", deadline):
            raise bad("截止日期格式不对")
        pid = secrets.token_hex(5)
        try:
            h, fn = _store(pid, 1, file, u, "")
        except Exception:
            shutil.rmtree(root(pid), ignore_errors=True)
            raise
        _config(pid, 1, private, depth)
        t = title.strip()[:300]
        db.run("insert into papers(id,title,venue,deadline,author_id,advisor_id,created,private) values(?,?,?,?,?,?,?,?)", pid, t or "\u200b" + Path(fn).stem, venue.strip()[:80], deadline, u["id"], a["id"], time.time(), int(bool(private)))
        db.run("insert into versions(paper_id,n,filename,sha,note,by_id,uploaded,state,depth) values(?,1,?,?,'',?,?,'queued',?)", pid, fn, h, u["id"], time.time(), depth)
        return {"id": pid}

    def _author(p, u):
        if p["author_id"] != u["id"]:
            raise bad("只有这篇论文的一作可以操作", 403)

    def _advisor(p, u):
        if p["advisor_id"] != u["id"]:
            raise bad("只有这篇论文的导师可以操作", 403)

    @app.post("/api/papers/{pid}/versions")
    def upload(pid: str, u=Depends(me), file: UploadFile = File(), note: str = Form(""), depth: str = Form("deep")):
        p = paper(pid, u)
        _author(p, u)
        depth = _depth(p["private"], depth)
        with plock(pid):
            v = versions(pid)[-1]
            if v["state"] in ("queued", "running"):
                raise bad("上一版还在审核，请等它结束")
            n = v["n"] + 1
            h, fn = _store(pid, n, file, u, note)
            _config(pid, n, p["private"], depth)
            db.run("insert into versions(paper_id,n,filename,sha,note,by_id,uploaded,state,depth) values(?,?,?,?,?,?,?,'queued',?)", pid, n, fn, h, note.strip()[:500], u["id"], time.time(), depth)
        return {"n": n}

    @app.post("/api/papers/{pid}/deepen")
    def deepen(pid: str, u=Depends(me)):
        """同一份 PDF 再做一次深度审查，记为新的一版。"""
        p = paper(pid, u)
        _author(p, u)
        if not agent or p["private"]:
            raise bad("这篇论文没有启用 AI" if p["private"] else "系统没有启用深度审查")
        with plock(pid):
            v = versions(pid)[-1]
            if v["state"] != "done":
                raise bad("这一版还没有审核完")
            if v["depth"] == "deep":
                raise bad("这一版已经做过深度审查")
            n, d = v["n"] + 1, root(pid) / "versions"
            shutil.copyfile(d / f"v{v['n']}.pdf", d / f"v{n}.pdf")
            _config(pid, n, 0, "deep")
            db.run("insert into versions(paper_id,n,filename,sha,note,by_id,uploaded,state,depth) values(?,?,?,?,?,?,?,'queued','deep')", pid, n, v["filename"], v["sha"], "文件没有改动，改做深度审查", u["id"], time.time())
        return {"n": n}

    @app.post("/api/papers/{pid}/retry")
    def retry(pid: str, u=Depends(me)):
        p = paper(pid, u)
        _author(p, u)
        with plock(pid):
            v = versions(pid)[-1]
            if v["state"] in ("queued", "running"):
                raise bad("正在审核")
            db.run("update versions set state='queued', error='' where paper_id=? and n=?", pid, v["n"])
        return {}

    @app.post("/api/papers/{pid}/meta")
    def meta(pid: str, b: dict = Body(), u=Depends(me)):
        p = paper(pid, u)
        if u["id"] not in (p["author_id"], p["advisor_id"]) and not u["admin"]:
            raise bad("没有权限", 403)
        for k in ("title", "venue", "deadline"):
            if k in b:
                v = str(b[k]).strip()[:300]
                if k == "title" and not v or k == "deadline" and v and not re.fullmatch(r"\d{4}-\d\d-\d\d", v):
                    raise bad("题目或日期不对")
                db.run(f"update papers set {k}=? where id=?", v, pid)
        if "archived" in b:
            db.run("update papers set archived=? where id=?", int(bool(b["archived"])), pid)
        return {}

    # ------------------------------------------------------------ 审阅页
    def vrep(pid, n) -> dict | None:
        f = root(pid) / "versions" / f"v{n}" / "report.json"
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None

    def detail(p, u) -> dict:
        pid = p["id"]
        V = versions(pid)
        n = V[-1]["n"]
        vd = root(pid) / "versions" / f"v{n}"
        s = status(p, V)
        x = s.pop("_", None)
        c = card(p, V) | {"status": s}
        out = {"paper": c, "role": "author" if u["id"] == p["author_id"] else "advisor" if u["id"] == p["advisor_id"] else "viewer",
               "versions": [{k: v[k] for k in ("n", "filename", "sha", "note", "uploaded", "state", "error", "by_name", "depth")} for v in V], "categories": CATEGORIES, "llm": "" if p["private"] else ai, "chat": bool(agent) and not p["private"] and u["id"] in (p["author_id"], p["advisor_id"])}
        pr = vd / "progress.json"
        out["progress"] = json.loads(pr.read_text()) if pr.exists() else {"steps": [], "pages": []}
        out["progress"]["now"] = time.time()
        if not x:
            lv = vd / "live.json"
            out["live"] = json.loads(lv.read_text()) if s["key"] == "running" and V[-1]["state"] == "running" and lv.exists() else []
            return out
        prj, rep, g, st, cl, sa, sv = x
        loc = json.loads((vd / "locate.json").read_text()) if (vd / "locate.json").exists() else {}
        fb = {f["fingerprint"] for f in db.all("select fingerprint from feedback where paper_id=? and user_id=?", pid, u["id"])}
        prev = next((r for k in range(n - 1, 0, -1) if (r := vrep(pid, k))), None)
        old = {f["fingerprint"]: f for c_ in (prev or {"checks": []})["checks"] for f in c_["findings"] if f["severity"] in NEED}
        fs, raw_ex = [], Ledger(prj).state()["explain"]
        told = [x for x in raw_ex.values() if x.get("quotes")]
        now = {f["fingerprint"] for c_ in rep["checks"] for f in c_["findings"]}
        olds = [f for fp, f in old.items() if fp not in now]
        kept = {}                                               # 旧编号 → 换了说法但还是同一处的新发现
        for c_ in rep["checks"]:
            for f in c_["findings"]:
                fp = f["fingerprint"]
                was = match.find(f, olds) if prev and fp not in old else None
                if was:
                    kept[was["fingerprint"]] = fp
                before = {} if fp in st["explain"] else raw_ex.get(fp) or match.find(f, told, lambda x: x["quotes"]) or {}
                fs.append({k: f[k] for k in ("fingerprint", "check", "category", "severity", "severity_zh", "title", "evidence", "location", "benign", "action", "confidence", "repro")}
                          | {"locate": loc.get(fp, []), "explain": st["explain"].get(fp), "waive": st["waive"].get(fp), "earlier": before.get("text", ""), "reported": fp in fb, "is_new": bool(prev) and fp not in old and not was, "check_name": c_["name"]})
        sev = {"BLOCKER": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "INFO": 4}
        fs.sort(key=lambda f: (sev[f["severity"]], f["locate"][0]["page"] if f["locate"] else 999))
        cur = {f["fingerprint"] for f in fs}
        need_w = [f["fingerprint"] for f in fs if f["severity"] in ("HIGH", "BLOCKER") and not f["waive"]]
        chk_w = ["check:" + c_["check"] for c_ in rep["checks"] if c_["required"] and c_["status"] != "ok" and "check:" + c_["check"] not in st["waive"]]
        probs = checklist_problems(cl, st)
        out |= {"report": {k: rep[k] for k in ("sha", "created", "title", "version", "llm")} | {"pdf": rep["inputs"]["pdf"]}, "findings": fs,
                "checks": [{k: c_[k] for k in ("check", "name", "status", "note", "required")} | {"n": sum(f["severity"] in NEED for f in c_["findings"]), "waive": st["waive"].get("check:" + c_["check"])} for c_ in rep["checks"]],
                "diff": prev and {"from": max(v["n"] for v in V[:-1] if vrep(pid, v["n"])), "resolved": [{k: f[k] for k in ("title", "severity", "severity_zh", "location")} for fp, f in old.items() if fp not in cur and fp not in kept], "new": sum(f["is_new"] and f["severity"] in NEED for f in fs),
                                  "still": sum(not f["is_new"] and f["severity"] in NEED for f in fs)},
                "checklist": {"items": items_for(cl, st["tier"]), "tiers": cl["tiers"], "tier": st["tier"], "answers": st["answers"], "ai_stages": cl["ai_stages"], "ai_picked": st["ai_stages"], "ai_note": st["ai_note"], "problems": probs},
                "gate": {k: g[k] for k in ("verdict", "verdict_zh", "block", "incomplete", "review", "notes")}, "sign_author": sa, "sign_advisor": sv,
                "todo": {"explain": [f["fingerprint"] for f in fs if f["severity"] in NEED and not f["explain"]], "checklist": probs, "waive": need_w, "checks": chk_w}}
        return out

    @app.get("/api/papers/{pid}")
    def get_paper(pid: str, u=Depends(me)):
        p = paper(pid, u)
        with plock(pid):
            return detail(p, u)

    @app.get("/api/papers/{pid}/v{n}/p{i}.jpg")
    def page(pid: str, n: int, i: int, u=Depends(me)):
        paper(pid, u)
        f = root(pid) / "versions" / f"v{n}" / f"p{i}.jpg"
        if not f.exists():
            raise bad("没有这一页", 404)
        return FileResponse(f, headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/papers/{pid}/v{n}.pdf")
    def pdf(pid: str, n: int, u=Depends(me)):
        p = paper(pid, u)
        f = root(pid) / "versions" / f"v{n}.pdf"
        if not f.exists():
            raise bad("没有这一版", 404)
        return FileResponse(f, media_type="application/pdf", filename=f"{re.sub(r'[^0-9A-Za-z一-鿿]+', '_', p['title'])[:60].strip('_') or 'paper'}_v{n}.pdf")

    # ------------------------------------------------------------ 问 AI：每人一个会话，别人看不到
    def chat_dir(m):
        return root(m["paper_id"]) / "versions" / f"v{m['n']}" / "chat" / str(m["user_id"])

    def settle(m):
        """把后台写好的回答收进数据库。"""
        f = chat_dir(m) / f"{m['id']}.json"
        o = json.loads(f.read_text()) if f.exists() else {}
        if m["state"] == "running":
            ok = o.get("state") == "done" and o.get("text")
            db.run("update messages set state=?, text=? where id=? and state='running'", "done" if ok else "failed", o["text"] if ok else o.get("error") or "没有答出来，请重试", m["id"])

    def talk(p, u):
        if not agent or p["private"]:
            raise bad("这篇论文没有启用 AI" if p["private"] else "系统没有启用 AI 对话")
        if u["id"] not in (p["author_id"], p["advisor_id"]):
            raise bad("只有这篇论文的作者和导师可以提问", 403)

    def thread(p, u):
        L = []
        for m in db.all("select * from messages where paper_id=? and user_id=? order by id", p["id"], u["id"]):
            x = {k: m[k] for k in ("id", "n", "role", "text", "fp", "fp_title", "state", "ts")}
            if m["state"] == "running":
                f = chat_dir(m) / f"{m['id']}.json"
                o = json.loads(f.read_text()) if f.exists() else {}
                x |= {"text": o.get("text", ""), "act": o.get("act", "")}
            L.append(x)
        return {"messages": L}

    @app.get("/api/papers/{pid}/chat")
    def chat_get(pid: str, u=Depends(me)):
        p = paper(pid, u)
        talk(p, u)
        return thread(p, u)

    @app.post("/api/papers/{pid}/chat")
    def chat_post(pid: str, b: dict = Body(), u=Depends(me)):
        p = paper(pid, u)
        talk(p, u)
        q = str(b.get("text", "")).strip()
        if not q or len(q) > 4000:
            raise bad("请写下问题（不超过 4000 字）")
        with plock(pid):
            v = versions(pid)[-1]
            if v["state"] != "done":
                raise bad("这一版还没有审核完，完成后就可以提问")
            if db.one("select 1 from messages where paper_id=? and user_id=? and state='running'", pid, u["id"]):
                raise bad("上一个问题还在回答")
            if len(talks) >= CHATS:
                raise bad("现在提问的人比较多，请过一会儿再问", 429)
            ctx, f = [], None
            if b.get("fingerprint"):
                f = next((f for c in vrep(pid, v["n"])["checks"] for f in c["findings"] if f["fingerprint"] == b["fingerprint"]), None)
                if not f:
                    raise bad("没有这个问题")
                ex = Ledger(Project.load(root(pid))).state()["explain"].get(f["fingerprint"])
                ctx.append(f"【正在讨论系统报出的这个问题】\n{f['severity_zh']}：{f['title']}\n位置：{f['location']}\n依据：{f['evidence'][:3000]}\n可能没有问题的情况：{f['benign']}" + (f"\n作者写的说明：{ex['text'][:1500]}" if ex else ""))
            if str(b.get("page", "")).isdigit():
                ctx.append(f"（对方现在翻到第 {int(b['page'])} 页）")
            t = time.time()
            db.run("insert into messages(paper_id,n,user_id,role,text,fp,fp_title,state,ts) values(?,?,?,'user',?,?,?,'done',?)", pid, v["n"], u["id"], q, f and f["fingerprint"], f and f["title"], t)
            db.run("insert into messages(paper_id,n,user_id,role,text,state,ts) values(?,?,?,'ai','','running',?)", pid, v["n"], u["id"], t)
            m = db.one("select * from messages where paper_id=? and user_id=? and state='running'", pid, u["id"])
            d = chat_dir(m)
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{m['id']}.in.json").write_text(json.dumps({"agent": agent, "model": agent_model, "who": "论文一作" if u["id"] == p["author_id"] else "导师", "prompt": "\n\n".join([*ctx, q])}, ensure_ascii=False), encoding="utf-8")
            with open(d / "chat.log", "a") as log:
                talks[m["id"]] = subprocess.Popen([sys.executable, "-m", "preflight.web.chat", str(root(pid)), str(v["n"]), str(u["id"]), str(m["id"])], stdout=log, stderr=log, cwd=Path(__file__).resolve().parents[2], env={**os.environ, "OMP_NUM_THREADS": "2"})
        return thread(p, u)

    @app.post("/api/papers/{pid}/chat/stop")
    def chat_stop(pid: str, u=Depends(me)):
        p = paper(pid, u)
        talk(p, u)
        for m in db.all("select * from messages where paper_id=? and user_id=? and state='running'", pid, u["id"]):
            x = talks.pop(m["id"], None)
            if x:
                x.terminate()
            db.run("update messages set state='stopped', text='已停止' where id=?", m["id"])
        return thread(p, u)

    @app.post("/api/papers/{pid}/{op}")
    def act(pid: str, op: str, b: dict = Body(), u=Depends(me)):
        p = paper(pid, u)
        with plock(pid):
            if versions(pid)[-1]["state"] != "done":
                raise bad("这一版还没有审核完")
            s = status(p, versions(pid))
            prj, rep, *_ = s["_"]
            who, d = u["name"], None
            if op in ("answer", "explain", "waive", "return", "sign") and b.get("report") != rep["sha"]:
                raise bad("论文已有新的审核结果，请刷新页面", 409)
            if op == "answer":
                _author(p, u)
                actions.answer(prj, b.get("answers"), b.get("tier"), b.get("ai_stages"), b.get("ai_note"), actor=who)
            elif op == "explain":
                _author(p, u)
                actions.explain(prj, str(b.get("fingerprint")), str(b.get("text", "")), actor=who)
            elif op == "waive":
                _advisor(p, u)
                actions.waive(prj, str(b.get("fingerprint")), str(b.get("text", "")), role="advisor", actor=who)
            elif op == "return":
                _advisor(p, u)
                if len(str(b.get("text", "")).strip()) < 4:
                    raise bad("请写明要作者改什么")
                Ledger(prj).append("return", {"text": str(b["text"]).strip()[:3000], "report_sha": rep["sha"]}, who, "advisor")
            elif op == "sign":
                d = detail(p, u)
                if p["author_id"] == u["id"]:
                    if d["todo"]["explain"]:
                        raise bad(f"还有 {len(d['todo']['explain'])} 个问题没有写说明")
                    actions.sign(prj, "first_author", actor=who, image=str(b.get("image", "")))
                else:
                    _advisor(p, u)
                    if not d["sign_author"]:
                        raise bad("一作还没有签名")
                    if d["todo"]["waive"] or d["todo"]["checks"]:
                        raise bad(f"还有 {len(d['todo']['waive']) + len(d['todo']['checks'])} 项需要你先确认")
                    actions.sign(prj, "advisor", actor=who, image=str(b.get("image", "")))
            elif op == "feedback":
                f = next((f for c in rep["checks"] for f in c["findings"] if f["fingerprint"] == b.get("fingerprint")), None)
                if not f:
                    raise bad("没有这个问题")
                db.run('insert or replace into feedback(paper_id,n,fingerprint,"check",title,user_id,note,ts) values(?,?,?,?,?,?,?,?)', pid, versions(pid)[-1]["n"], f["fingerprint"], f["check"], f["title"], u["id"], str(b.get("note", ""))[:1000], time.time())
            else:
                raise bad("未知操作", 404)
            return detail(p, u)

    @app.get("/api/papers/{pid}/log")
    def history(pid: str, u=Depends(me)):
        paper(pid, u)
        prj = Project.load(root(pid))
        T = {}
        for v in versions(pid):
            T |= {f["fingerprint"]: f["title"] for c in (vrep(pid, v["n"]) or {"checks": []})["checks"] for f in c["findings"]}
            T |= {"check:" + c["check"]: c["name"] for c in (vrep(pid, v["n"]) or {"checks": []})["checks"]}
        led = Ledger(prj)
        E = [{"seq": e["seq"], "ts": e["ts"], "type": e["type"], "actor": "系统" if e["role"] == "system" else e["actor"], "role": ROLES.get(e["role"], ""), "hash": e["hash"][:12], "text": e["data"].get("text", ""),
              "target": T.get(e["data"].get("fingerprint"), ""), "items": sorted(e["data"].get("answers", {})), "counts": e["data"].get("counts")} for e in led.events()]
        return {"events": E[::-1], "problems": led.verify(), "head": E[-1]["hash"] if E else ""}

    @app.get("/api/admin")
    def adm(u=Depends(admin)):
        F = db.all('select f."check", f.title, f.note, f.ts, u.name who, p.title paper from feedback f join users u on u.id=f.user_id join papers p on p.id=f.paper_id order by f.ts desc limit 200')
        return {"feedback": [x | {"paper": x["paper"].lstrip("\u200b")} for x in F], "llm": ai, "llm_model": agent_model if agent else llm_model, "workers": workers, "queue": len(db.all("select 1 from versions where state in ('queued','running')")), "data": str(data)}

    @app.get("/api/{rest:path}")
    def nope(rest: str):
        raise bad("没有这个接口", 404)

    app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
    return app


def serve(data, host="127.0.0.1", port=8800, llm="none", llm_model="", workers=2, lab="", https=False, agent="", agent_model=""):
    import uvicorn
    app = create_app(Path(data), llm, llm_model, workers, lab, https, agent, agent_model)
    print(f"Preflight 网页系统：http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}\n数据目录：{Path(data).expanduser().resolve()}　AI 审读：{AGENT_NAME[agent] + ' Agent' if agent else LLM_NAME.get(llm, llm) or '未启用'}", flush=True)
    if not app.state.db.one("select 1 from users"):
        print(f"首次使用：打开网页创建管理员账号，初始化口令 {app.state.setup}", flush=True)
    uvicorn.run(app, host=host, port=port, log_level="warning")
