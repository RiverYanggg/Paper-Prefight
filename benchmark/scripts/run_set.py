"""批量审核一个 PDF 目录（只看 PDF），结果逐篇写成 JSON。系统只拿到匿名 PDF 本身；答案文件 KEY.json 不会被读取。

用法：python benchmark/scripts/run_set.py <pdf 目录> <输出目录> [--llm deepseek] [--jobs 4] [--ids D001,D002] [--only citation,numeric] [--cache-db f.sqlite]
"""
import argparse, json, shutil, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def one(pdf, out, a):
    from preflight import prng
    from preflight.context import Paper, Project
    from preflight.runner import run_checks
    prng.search.__kwdefaults__["workers"] = 2
    out = Path(out)
    old = json.loads(out.read_text()) if out.exists() else {"checks": {}}
    with tempfile.TemporaryDirectory() as td:                       # 复制成 paper.pdf，路径里不带任何线索
        p = Path(td) / "paper.pdf"
        shutil.copy(pdf, p)
        prj = Project(Paper(p), llm=a["llm"], llm_model=a["llm_model"], workdir=Path(td) / "w", config={"cache_db": a["cache_db"]}, scope="pdf")
        prj.workdir.mkdir()
        t = time.time()
        for r in run_checks(prj, a["only"], a["exclude"]):
            old["checks"][r.check] = r.to_dict()
    old["seconds"] = round(old.get("seconds", 0) + time.time() - t)
    out.write_text(json.dumps(old, ensure_ascii=False, indent=1))
    bad = [f"{c['check']}:{c['status']}" for c in old["checks"].values() if c["status"] == "error"]
    return f"{out.stem} {time.time() - t:.0f}s {' '.join(bad)}"


def spawn(pdf, out, a):
    """每篇一个独立进程，互不影响。"""
    r = subprocess.run([sys.executable, __file__, "--one", json.dumps([pdf, out, a])], capture_output=True, text=True, timeout=3600)
    if r.returncode:
        raise RuntimeError(r.stderr[-300:])
    return r.stdout.strip()


if __name__ == "__main__":
    if sys.argv[1] == "--one":
        print(one(*json.loads(sys.argv[2])))
        sys.exit()
    ap = argparse.ArgumentParser()
    ap.add_argument("src"); ap.add_argument("out")
    for k in ("llm", "llm-model", "ids", "only", "exclude", "cache-db"):
        ap.add_argument("--" + k, default="none" if k == "llm" else "")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--redo", action="store_true", help="已有结果也重跑")
    a = ap.parse_args()
    sp = lambda s: [x for x in s.split(",") if x] or None
    o = dict(llm=a.llm, llm_model=a.llm_model, only=sp(a.only), exclude=sp(a.exclude), cache_db=a.cache_db)
    Path(a.out).mkdir(parents=True, exist_ok=True)
    P = [p for p in sorted(Path(a.src).glob("*.pdf")) if (not a.ids or p.stem in a.ids.split(",")) and (a.redo or a.only or not (Path(a.out) / f"{p.stem}.json").exists())]
    with ThreadPoolExecutor(a.jobs) as ex:
        fs = {ex.submit(spawn, str(p), f"{a.out}/{p.stem}.json", o): p.stem for p in P}
        for i, f in enumerate(as_completed(fs)):
            try:
                print(f"[{i + 1}/{len(fs)}] {f.result()}", flush=True)
            except Exception as e:
                print(f"[{i + 1}/{len(fs)}] {fs[f]} FAILED {type(e).__name__}: {e}", flush=True)
