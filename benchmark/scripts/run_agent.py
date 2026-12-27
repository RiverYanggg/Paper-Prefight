"""批量用 Agent 审核一个 PDF 目录。固定检查的结果可以共用，这样不同 Agent 之间只差 AI 这一步。

用法：python benchmark/scripts/run_agent.py <pdf 目录> <输出目录> --fixed <固定检查结果目录> --agent deepseek [--model M] [--jobs 5] [--ids A,B]
"""
import argparse, json, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def one(pdf, out, fixed, agent, model, cache, mode=""):
    from preflight.agent.run import agent_audit
    from preflight.context import Paper, Project
    out = Path(out); w = out.parent / "work" / out.stem
    prj = Project(Paper(Path(pdf)), workdir=w, config={"cache_db": cache, "depth": "quick" if mode == "quick" else "deep"}, scope="pdf")
    fx = [c for c in json.loads(Path(fixed).read_text())["checks"].values() if not c["check"].startswith("logic.")]
    t = time.time(); res, info = agent_audit(prj, agent, model, fx, w, plain=mode == "plain")
    out.write_text(json.dumps(dict(checks={r.check: r.to_dict() for r in res}, seconds=round(time.time() - t), info=info), ensure_ascii=False, indent=1))
    r = res[-1]; print(out.stem, f"{info['seconds']}s {info['turns']}步 {info['rounds']}轮 提交{r.stats['submitted']} 退回{r.stats['quote_rejected']} {r.status} {r.note[:160]}")


if __name__ == "__main__":
    if sys.argv[1] == "--one": one(*sys.argv[2:]); sys.exit()
    ap = argparse.ArgumentParser(); ap.add_argument("src"); ap.add_argument("out"); ap.add_argument("--fixed", required=True); ap.add_argument("--agent", default="deepseek")
    ap.add_argument("--model", default=""); ap.add_argument("--jobs", type=int, default=5); ap.add_argument("--ids", default=""); ap.add_argument("--cache-db", default=""); ap.add_argument("--mode", choices=["deep", "quick", "plain"], default="deep", help="deep 默认；quick 不做预读；plain 对照组：不给 Skill、清单和程序检查")
    a = ap.parse_args(); Path(a.out).mkdir(parents=True, exist_ok=True)
    P = [p for p in sorted(Path(a.src).glob("*.pdf")) if (not a.ids or p.stem in a.ids.split(",")) and not (Path(a.out) / f"{p.stem}.json").exists()]
    def go(p):
        r = subprocess.run([sys.executable, __file__, "--one", str(p.resolve()), str(Path(a.out).resolve() / f"{p.stem}.json"), str(Path(a.fixed).resolve() / f"{p.stem}.json"), a.agent, a.model, a.cache_db and str(Path(a.cache_db).resolve()), a.mode], capture_output=True, text=True)
        return r.stdout.strip() or f"{p.stem} FAILED {r.stderr[-400:]}"
    with ThreadPoolExecutor(a.jobs) as ex:
        for i, f in enumerate(as_completed([ex.submit(go, p) for p in P])): print(f"[{i + 1}/{len(P)}] {f.result()}", flush=True)
