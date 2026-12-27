"""后台审核进程：python -m preflight.web.worker <论文目录> <版本号>。

只读写文件，不碰数据库。先出页面图，作者等待时就能翻看；再跑程序检查，然后交给 Agent 通读；
每发现一处就写进 live.json，网页立刻能看到。最后算高亮位置并登记报告。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

LOCK = threading.Lock()                          # 联网检查在多个线程里同时汇报进度
KEEP = ("fingerprint", "check", "category", "severity", "severity_zh", "title", "evidence", "location", "benign", "action")


def save(p: Path, o):
    with LOCK:
        t = p.with_suffix(p.suffix + ".tmp")
        t.write_text(json.dumps(o, ensure_ascii=False), encoding="utf-8")
        os.replace(t, p)


def main(root: Path, n: int):
    from .. import prng, report
    from ..context import Project
    from ..registry import in_scope, load_all
    from ..runner import run_checks
    from ..store import input_digests
    from .locate import Index, locate
    prng.search.__kwdefaults__["workers"] = 2
    prj = Project.load(root)
    vd = root / "versions" / f"v{n}"
    vd.mkdir(exist_ok=True)
    kind = prj.config.get("agent") or ""
    pg = {"started": time.time(), "steps": [], "pages": [], "agent": {"state": "wait", "act": "", "items": {}, "viewed": 0} if kind else None}
    sel = [c for c in load_all().values() if in_scope(c.id, prj.scope) and not (kind and c.id.startswith("logic."))]
    pg["steps"] = [{"id": c.id, "name": c.name, "state": "wait", "n": 0} for c in sel]
    live: list[dict] = []
    save(vd / "live.json", live)
    save(vd / "progress.json", pg)
    doc = prj.paper.doc
    if len(doc) > 300:
        raise ValueError(f"PDF 有 {len(doc)} 页，超过 300 页上限")
    for i, p in enumerate(doc):
        z = min(2.0, 1500 / max(1, p.rect.width))
        p.get_pixmap(matrix=__import__("pymupdf").Matrix(z, z)).save(str(vd / f"p{i + 1}.jpg"), jpg_quality=82)
        pg["pages"].append([round(p.rect.width), round(p.rect.height)])
        if i % 8 == 7:
            save(vd / "progress.json", pg)
    save(vd / "progress.json", pg)

    ix, mu = Index(prj.paper), threading.RLock()

    def where(f: dict) -> list:
        try:
            return locate(ix, f)
        except Exception:                        # 高亮失败只影响显示
            return []

    def add(fs):
        """检查还没全部跑完时先给作者看的发现；位置稍后再精确计算也可以，但不能出错。"""
        with mu:
            have = {x["fingerprint"] for x in live}
            new = [{k: f.to_dict()[k] for k in KEEP} | {"locate": []} for f in fs if f.severity >= 2 and f.fingerprint not in have]
            live.extend(new)
            if new:
                save(vd / "live.json", live)

    def prog(c, r):
        s = next(x for x in pg["steps"] if x["id"] == c.id)
        s.update(state=r.status, n=sum(f.severity >= 2 for f in r.findings))
        add(r.findings)
        save(vd / "progress.json", pg)
    before = input_digests(prj)
    res = run_checks(prj, exclude=["logic."] if kind else None, progress=prog)
    if kind:
        res = read_through(prj, kind, res, vd, pg, live, add, where)
    if input_digests(prj) != before:
        raise ValueError("审核过程中文件被改动，请重新审核")
    rep = report.build(prj, res, before)
    save(vd / "locate.json", {f["fingerprint"]: where(f) for c in rep["checks"] for f in c["findings"]})
    save(vd / "report.json", rep)
    report.register(prj, rep)
    pg["finished"] = time.time()
    save(vd / "progress.json", pg)


def read_through(prj, kind, res, vd: Path, pg: dict, live: list, add, where):
    """交给 Agent 通读复核，边审边把动作、清单进度和新发现写出来。"""
    from ..agent.run import activity, agent_audit
    from ..agent.state import issue_finding
    a, last = pg["agent"], [0.0]
    for f in live:                               # 固定检查已结束，页面索引可以放心使用
        f["locate"] = where(f)
    save(vd / "live.json", live)
    a["state"] = "run"
    save(vd / "progress.json", pg)

    def sync():
        try:
            s = json.loads((vd / "agent" / "state.json").read_text())
        except (OSError, ValueError):
            return
        a["items"] = {k: v["status"] for k, v in s["items"].items()}
        a["viewed"] = len(s["viewed"])
        gone = {issue_finding(i).fingerprint for i in s["issues"] if i["withdrawn"]}
        n0 = len(live)
        live[:] = [f for f in live if f["fingerprint"] not in gone]
        add([issue_finding(i) for i in s["issues"] if not i["withdrawn"]])
        for f in live:
            if f["check"].endswith(".agent") and not f["locate"]:
                f["locate"] = where(f)
        if len(live) != n0 or gone:
            save(vd / "live.json", live)

    def on(ev):
        t = activity(ev)
        if t:
            a["act"] = t
        if t or time.time() - last[0] > 2:
            last[0] = time.time()
            sync()
            save(vd / "progress.json", pg)
    out, info = agent_audit(prj, kind, prj.config.get("agent_model") or "", [r.to_dict() for r in res], vd / "agent", on=on)
    (vd / "agent" / "session.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    prj.llm, prj.llm_model = kind, info["model"] or ""                         # 报告里写明由谁通读
    a.update(state=out[-1].status, act="", seconds=info["seconds"])
    sync()
    save(vd / "progress.json", pg)
    return out


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]), int(sys.argv[2]))
    except Exception as e:
        import traceback
        traceback.print_exc()
        (Path(sys.argv[1]) / "versions" / f"v{sys.argv[2]}" / "error.txt").write_text(str(e) if isinstance(e, (ValueError, FileNotFoundError)) else f"{type(e).__name__}: {e}", encoding="utf-8")
        sys.exit(1)
