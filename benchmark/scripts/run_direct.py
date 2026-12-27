"""对照组：把整篇论文（文字 + 每页截图）一次性交给大模型，问它有什么错。没有工具、清单和程序检查。

用法：python benchmark/scripts/run_direct.py <pdf 目录> <输出目录> [--jobs 8] [--ids A,B] [--model M]
"""
import argparse, json, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from preflight.agent.run import PLAIN                                   # 与“无 Skill 的 Agent”同一段任务说明，只去掉工具
ASK = PLAIN.split("用 read_pages")[0] + """
每个错误给出：title（一句话说清哪里错、错成什么样）、location（页码和图表/公式编号）、evidence（引用原文或数值，说明为什么是错）、severity（HIGH=确定有错且影响结论，MEDIUM=很可能有错，LOW=小问题或拿不准）。"""
S = {"type": "string"}
SCHEMA = {"type": "object", "properties": {"issues": {"type": "array", "items": {"type": "object", "properties": {"title": S, "location": S, "evidence": S, "severity": {"type": "string", "enum": ["LOW", "MEDIUM", "HIGH", "other"]}}, "required": ["title", "location", "evidence", "severity"]}}}, "required": ["issues"]}


def one(pdf, out, model):
    import pymupdf
    from preflight.llm import LLM
    t = time.time(); d = pymupdf.open(pdf)
    with tempfile.TemporaryDirectory() as td:
        im = []
        for i, p in enumerate(d):
            if i < 40: im.append(Path(td) / f"{i + 1:03d}.png"); p.get_pixmap(dpi=100).save(im[-1])
        txt = "\n".join(f"=== 第 {i + 1} 页 ===\n{p.get_text()}" for i, p in enumerate(d))
        m = LLM("deepseek", model, cache=Path(td) / "c"); r = m.ask(ASK + "\n\n论文全文如下，前面的图片依次是每一页的截图。\n\n" + txt, SCHEMA, im)
    F = [dict(check="direct", severity=x["severity"] if x["severity"] != "other" else "MEDIUM", title=x["title"], location=x["location"], evidence=x["evidence"]) for x in r["issues"]]
    Path(out).write_text(json.dumps(dict(checks={"direct": dict(check="direct", status="ok", findings=F, stats={"tokens": m.usage})}, seconds=round(time.time() - t)), ensure_ascii=False, indent=1))
    print(Path(out).stem, f"{time.time() - t:.0f}s {len(F)} 条 {m.usage}")


if __name__ == "__main__":
    if sys.argv[1] == "--one": one(*sys.argv[2:]); sys.exit()
    ap = argparse.ArgumentParser(); ap.add_argument("src"); ap.add_argument("out"); ap.add_argument("--jobs", type=int, default=8); ap.add_argument("--ids", default=""); ap.add_argument("--model", default="")
    a = ap.parse_args(); Path(a.out).mkdir(parents=True, exist_ok=True)
    P = [p for p in sorted(Path(a.src).glob("*.pdf")) if (not a.ids or p.stem in a.ids.split(",")) and not (Path(a.out) / f"{p.stem}.json").exists()]
    def go(p):
        r = subprocess.run([sys.executable, __file__, "--one", str(p), f"{a.out}/{p.stem}.json", a.model], capture_output=True, text=True)
        return r.stdout.strip() or f"{p.stem} FAILED {r.stderr[-300:]}"
    with ThreadPoolExecutor(a.jobs) as ex:
        for i, f in enumerate(as_completed([ex.submit(go, p) for p in P])): print(f"[{i + 1}/{len(P)}] {f.result()}", flush=True)
