"""命令行入口。`preflight <命令> --help` 查看用法。"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

from . import __version__

C = {"BLOCKER": 31, "HIGH": 33, "MEDIUM": 36, "LOW": 37, "INFO": 90}
MARK = {"ok": "✓", "partial": "△", "skipped": "–"}
YAML = """# Preflight 项目配置；路径相对本文件。没有的材料先留空，对应检查会显示“未执行”，不会算作通过。
# 签名、清单、名册、镜像这些放行规则会写进报告，改动后须重新审核并签名。
pdf: {pdf}
tex: {tex}          # LaTeX 源目录（强烈建议：表格与参考文献解析更准）
code: {code}        # 训练/评测/作图代码
data: {data}        # 图表源数据
logs: {logs}        # 评测原始日志
gallery: []         # 组内历史论文/图库目录
llm: none           # none | claude | codex | anthropic | openai（会把论文发给对应服务商，保密稿件请先确认）
llm_model: ""
signers: [first_author, advisor]     # 这两个角色必签，可再加 auditor、coauthor
# roster: ../lab/roster.yaml     # 组内成员与 SSH 公钥；配置后签名与放行必须带 SSH 签名
# mirror: /shared/preflight      # 台账镜像目录
"""


def color(s, c):
    return f"\033[{c}m{s}\033[0m" if sys.stdout.isatty() else s


def _prj(a, **kw):
    from .context import Project
    return Project.load(Path(a.path), **kw)


def cmd_init(a):
    d = Path(a.path).resolve()
    y = d / "preflight.yaml"
    if y.exists():
        raise ValueError(f"{y} 已存在")
    pdfs = sorted((p for p in d.rglob("*.pdf") if len(p.relative_to(d).parts) <= 2), key=lambda p: -p.stat().st_size)
    main = next((p for p in pdfs if p.stem in ("main", "paper", "ms", "manuscript")), pdfs[0] if len(pdfs) == 1 else None)

    def has(*n):
        return next((x for x in n if (d / x).is_dir()), "")
    tex = next((str(p.parent.relative_to(d)) or "." for p in d.rglob("*.tex") if "\\documentclass" in p.read_text(errors="replace")), "")
    dat, log = has("data", "source_data", "raw_data"), has("logs", "log", "results", "outputs")
    q = lambda v: json.dumps(str(v), ensure_ascii=False) if v else ""  # noqa: E731
    y.write_text(YAML.format(pdf=q(main.relative_to(d) if main else ""), tex=q(tex), code=q(has("code", "src", "scripts")), data=f"[{q(dat)}]", logs=f"[{q(log)}]"), encoding="utf-8")
    print(f"已生成 {y}\n请核对路径，然后运行：preflight audit {a.path}")


def cmd_audit(a):
    from . import report
    from .runner import run_checks
    from .store import input_digests
    prj = _prj(a, llm=a.llm, llm_model=a.llm_model, offline=a.offline or None, code=a.code and os.path.abspath(a.code), data=[os.path.abspath(x) for x in a.data],
               logs=[os.path.abspath(x) for x in a.logs], gallery=[os.path.abspath(x) for x in a.gallery], tex=a.tex and os.path.abspath(a.tex))
    if a.only or a.exclude:
        print("提示：只运行了部分检查，结果只打印，不写入正式报告。")
    t = time.time()

    def prog(c, r):
        n = sum(f.severity >= 2 for f in r.findings)
        print(f"  {MARK.get(r.status, '✗')} {c.name}" + (f"  {n} 条需处理" if n else "") + (f"  （{r.note}）" if r.status != "ok" else ""), flush=True)
    before = {} if a.only or a.exclude else input_digests(prj)
    res = run_checks(prj, a.only, a.exclude, prog)
    fs = sorted((f for r in res for f in r.findings if f.severity >= 2), key=lambda f: -f.severity)
    print()
    for f in fs[:40]:
        print(color(f"[{f.severity.zh}]", C[f.severity.name]), f.title, f"（{f.location}，{f.fingerprint}）")
    if a.only or a.exclude:
        return 1 if any(f.severity == 4 for f in fs) else 0
    if input_digests(prj) != before:
        raise ValueError("审核过程中论文或材料被改动，本次结果作废，请重新运行")
    rep = report.build(prj, res, before)
    v = report.register(prj, rep)
    print(f"\n用时 {time.time() - t:.0f} 秒。报告：{prj.workdir / 'report.html'}\n下一步：preflight web {a.path}（填清单、写说明、签名）")
    return _show_gate(v["gate"])


def _show_gate(g):
    from .gate import EXIT
    print(f"\n论文 {g['pdf_sha256'][:12]}　清单级别 {g['tier']}　必签 {'、'.join(g['signers'])}　名册 {'已启用' if g['roster'] else '未配置'}　镜像 {'已启用' if g['mirror'] else '未配置'}", end="")
    print(f"\n结论：{color(g['verdict_zh'], {'PASS': 32, 'BLOCK': 31}.get(g['verdict'], 33))}（{g['verdict']}）")
    for t, k in (("底线", "block"), ("未完成", "incomplete"), ("待处理", "review"), ("备注", "notes")):
        for x in g[k][:12]:
            print(f"  {t}：{x}")
        if len(g[k]) > 12:
            print(f"  {t}：……共 {len(g[k])} 条")
    return EXIT[g["verdict"]]


def cmd_gate(a):
    from . import report
    prj = _prj(a)
    return _show_gate(report.write(prj)["gate"])


def cmd_web(a):
    from .server import serve
    serve(lambda: _prj(a), a.port, not a.no_browser)


def cmd_serve(a):
    if a.env_file:                              # 密钥放在单独的私有文件里，不写进命令行
        for ln in Path(a.env_file).expanduser().read_text().splitlines():
            k, _, v = ln.strip().removeprefix("export ").partition("=")
            if v and not k.startswith("#"):
                os.environ.setdefault(k.strip(), v.strip().strip("'\""))
    try:
        from .web.app import serve
    except ImportError as e:
        raise RuntimeError(f"缺少网页系统的依赖（{e.name}），请运行：pip install -e '.[web]'") from e
    if a.llm == "deepseek" and not os.environ.get("DEEPSEEK_API_KEY"):
        raise ValueError("启用 DeepSeek 需要 DEEPSEEK_API_KEY，可写在 --env-file 指定的文件里")
    if a.agent:
        if a.agent == "deepseek":
            _agent_env()
            if not os.environ.get("DEEPSEEK_API_KEY"):
                raise ValueError("DeepSeek Agent 需要 DEEPSEEK_API_KEY，可写在 --env-file 指定的文件里")
        exe = "codex" if a.agent == "codex" else "claude"
        if not shutil.which(exe):
            raise ValueError(f"没有找到 {exe} 命令；Agent 审核需要先安装 {'Codex' if exe == 'codex' else 'Claude Code'}")
    serve(a.data, a.host, a.port, a.llm, a.llm_model, a.workers, a.lab, a.https, a.agent, a.agent_model)


def cmd_explain(a):
    from . import actions, report
    prj = _prj(a)
    actions.explain(prj, a.fingerprint, a.text, actor=a.name)
    report.write(prj)


def cmd_waive(a):
    from . import actions, report
    prj = _prj(a)
    actions.waive(prj, a.fingerprint, a.text, role=a.role, actor=a.name, ssh_key=a.ssh_key)
    report.write(prj)


def cmd_checklist(a):
    """终端逐项勾选。"""
    from . import actions, report
    from .gate import items_for, load_checklist, related
    from .store import Ledger
    prj = _prj(a)
    cl, st = load_checklist(prj), Ledger(prj).state()
    tier = a.tier or st["tier"]
    fs = [f for c in (report.load(prj) or {"checks": []})["checks"] for f in c["findings"] if f["severity"] in ("MEDIUM", "HIGH", "BLOCKER")]
    ans = {}
    for i in items_for(cl, tier):
        old = st["answers"].get(i["id"], {})
        if old.get("value") and not a.all:
            continue
        print(f"\n{i['section']}\n[{i['id']} {i['level']}] {i['text']}")
        for f in related(i, fs)[:5]:
            print(color(f"   机器提示 [{f['severity_zh']}] {f['title']}", 33))
        v = ""
        while v not in ("y", "n", "a"):
            v = input("  y 是 / n 否 / a 不适用：").strip().lower()
        note = input(f"  {'凭证：' + i['evidence'] if i.get('evidence') and v == 'y' else '理由/备注'}：").strip()
        ans[i["id"]] = {"value": {"y": "yes", "n": "no", "a": "na"}[v], "note": note}
    print("\nAI 参与环节：" + "  ".join(f"{k + 1}.{x}" for k, x in enumerate(cl["ai_stages"])))
    s = input("  输入编号，用空格分隔：").split()
    stages = [cl["ai_stages"][int(x) - 1] for x in s if x.isdigit() and 0 < int(x) <= len(cl["ai_stages"])]
    actions.answer(prj, ans, tier, stages or None, input("  具体用了什么、如何复核：") or None, actor=a.name)
    report.write(prj)
    print("已保存。签名：preflight sign --name 姓名 --role first_author")


def cmd_sign(a):
    from . import actions, report
    prj = _prj(a)
    actions.sign(prj, a.role, actor=a.name, ssh_key=a.ssh_key)
    print("已签名。")
    return _show_gate(report.write(prj)["gate"])


def cmd_archive(a):
    from .store import write_manifest
    prj = _prj(a)
    roots = list(prj.data) + list(prj.logs)
    if not roots:
        raise ValueError("preflight.yaml 中没有 data: 或 logs:")
    p, n = write_manifest(prj, roots, a.readonly)
    print(f"已登记 {n} 个文件 → {p}" + ("，并去掉写权限" if a.readonly else "（加 --readonly 可同时设为只读）"))


def cmd_dblp(a):
    from . import dblp_local
    src = Path(a.source) if a.source else dblp_local.DEFAULT.parent / "dblp.xml.gz"
    if not src.exists():
        print(f"请先下载官方数据包（约 1.1 GB）：\n  curl -L -C - -o {src} {dblp_local.URL}")
        return 3
    t = time.time()
    n = dblp_local.build(src)
    print(f"已建立本地 DBLP 索引：{n} 条，用时 {time.time() - t:.0f} 秒 → {dblp_local.DEFAULT}")


def cmd_update(a):
    from . import retraction
    print(f"撤稿库已更新：{retraction.update()} 条")


def cmd_doctor(a):
    from . import dblp_local, retraction
    from .llm import _find
    ok = lambda b: "✓" if b else "✗"  # noqa: E731
    print(f"preflight {__version__}  Python {sys.version.split()[0]}")
    print(ok(dblp_local.available()), "本地 DBLP 索引", dblp_local.DEFAULT if dblp_local.available() else "（未建立：preflight build-dblp；缺少它引用核验会较慢）")
    print(ok(True), f"撤稿库 {retraction.size()} 条")
    try:
        import rapidocr_onnxruntime  # noqa: F401
        print(ok(True), "OCR")
    except ImportError:
        print(ok(False), "OCR 未安装")
    for n in ("claude", "codex"):
        print(ok(_find(n)), f"LLM 后端 {n}", _find(n) or "未找到")


class Parser(argparse.ArgumentParser):
    def error(self, message):              # argparse 默认退出码 2 与“待处理”撞车
        self.print_usage(sys.stderr)
        self.exit(4, f"错误：{message}\n")


def _agent_env():
    """DeepSeek 密钥没有在环境变量里时，从本机私有配置文件读取。"""
    f = Path.home() / ".config" / "preflight" / "env"
    if "DEEPSEEK_API_KEY" not in os.environ and f.exists():
        for l in f.read_text().splitlines():
            k, _, v = l.strip().removeprefix("export ").partition("=")
            if k == "DEEPSEEK_API_KEY": os.environ[k] = v.strip().strip("'\"")


def cmd_mcp(a):
    from .agent.server import build
    build()[0].run()


def cmd_agent(a):
    """后台启动现成的 Agent 审一篇 PDF，结果写进报告。"""
    from . import report
    _agent_env()
    from .agent.run import agent_audit
    from .agent.server import workdir
    from .context import Paper, Project
    pdf = Path(a.path).expanduser().resolve(); w = workdir(pdf); w.mkdir(parents=True, exist_ok=True)
    prj = Project(Paper(pdf), workdir=w, scope="pdf", config={"depth": "quick" if a.quick else "deep"})
    res, info = agent_audit(prj, a.agent, a.model or "", work=w)
    (w / "session.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    report.register(prj, report.build(prj, res))
    for f in sorted((f for r in res for f in r.findings if f.severity >= 2), key=lambda f: -f.severity):
        print(f"[{f.severity.zh}] {f.location} {f.title}")
    print(f"\n用时 {info['seconds']} 秒；报告：{w}/report.html\n继续追问：preflight ask {a.path} \"第 3 条怎么改？\"")


def cmd_ask(a):
    _agent_env()
    from .agent.run import ask
    from .agent.server import workdir
    print(ask(workdir(Path(a.path).expanduser().resolve()), a.question)["text"])


def main(argv=None):
    p = Parser(prog="preflight", description="投稿前科研诚信审核：自动检查 + 一作自查清单 + 签名放行")
    p.add_argument("--version", action="version", version=__version__)
    sp = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_, path=True):
        q = sp.add_parser(name, help=help_)
        q.set_defaults(fn=fn)
        if path:
            q.add_argument("path", nargs="?", default=".", help="项目目录（含 preflight.yaml）或论文 PDF")
        return q
    add("init", cmd_init, "在论文目录生成 preflight.yaml")
    q = add("audit", cmd_audit, "运行全部自动检查并生成报告")
    q.add_argument("--llm", choices=["none", "claude", "codex", "deepseek", "anthropic", "openai"])
    q.add_argument("--llm-model")
    q.add_argument("--offline", action="store_true", help="不联网（引用只查本地库，不足以判定的会标为未核实）")
    for k in ("code", "tex"):
        q.add_argument(f"--{k}")
    for k in ("data", "logs", "gallery"):
        q.add_argument(f"--{k}", action="append", default=[])
    q.add_argument("--only", action="append", help="只运行某类检查，如 citation、randomness")
    q.add_argument("--exclude", action="append")
    q = add("web", cmd_web, "打开本机网页：看报告、填清单、写说明、签名")
    q.add_argument("--port", type=int, default=8765)
    q.add_argument("--no-browser", action="store_true")
    q = add("serve", cmd_serve, "启动组内多人使用的网页系统", False)
    q.add_argument("--data", default="preflight_data", help="数据目录（账号、论文、报告都在里面）")
    q.add_argument("--host", default="127.0.0.1", help="组内访问用 0.0.0.0")
    q.add_argument("--port", type=int, default=8800)
    q.add_argument("--llm", choices=["none", "claude", "codex", "deepseek", "anthropic", "openai"], default="none")
    q.add_argument("--llm-model", default="")
    q.add_argument("--agent", choices=["claude", "deepseek", "codex"], default="", help="用 Agent 通读复核并开启“问 AI”（推荐）")
    q.add_argument("--agent-model", default="")
    q.add_argument("--env-file", default="", help="存放 API 密钥的文件")
    q.add_argument("--workers", type=int, default=2, help="同时审核几篇")
    q.add_argument("--lab", default="", help="课题组名称")
    q.add_argument("--https", action="store_true", help="前面有 HTTPS 反向代理时加上")
    add("mcp", cmd_mcp, "给 Claude Code / Codex 用的审核工具服务（配合 preflight-audit Skill）", False)
    q = add("agent", cmd_agent, "启动现成的 Agent 审一篇 PDF")
    q.add_argument("--agent", choices=["claude", "deepseek", "codex"], default="claude")
    q.add_argument("--model")
    q.add_argument("--quick", action="store_true", help="快速检查：不做分头预读，用时约减半，查得少一些")
    q = add("ask", cmd_ask, "接着上次的审核会话追问")
    q.add_argument("question")
    q = add("checklist", cmd_checklist, "在终端逐项填写自查清单")
    q.add_argument("--tier", choices=["quick", "standard", "full"])
    q.add_argument("--all", action="store_true", help="重新填写所有项")
    q.add_argument("--name", default="")
    for n, fn, h in (("explain", cmd_explain, "作者对某条发现写说明"), ("waive", cmd_waive, "导师/审核人放行某条发现或某项未执行的检查")):
        q = add(n, fn, h)
        q.add_argument("fingerprint", help="发现编号；未执行的检查用 check:<检查id>")
        q.add_argument("text")
        q.add_argument("--name", required=True)
        if n == "waive":
            q.add_argument("--role", choices=["advisor", "auditor"], default="advisor")
            q.add_argument("--ssh-key")
    q = add("sign", cmd_sign, "签名（绑定当前论文、清单与报告）")
    q.add_argument("--name", required=True)
    q.add_argument("--role", choices=["first_author", "advisor", "auditor", "coauthor"], default="first_author")
    q.add_argument("--ssh-key")
    add("gate", cmd_gate, "给出放行结论；退出码 0 通过 / 1 底线 / 2 待处理 / 3 未完成 / 4 程序或参数错误")
    q = add("archive", cmd_archive, "为原始数据与日志生成 SHA256 归档清单")
    q.add_argument("--readonly", action="store_true")
    q = add("build-dblp", cmd_dblp, "由官方数据包建立本地 DBLP 索引", False)
    q.add_argument("source", nargs="?")
    add("update-db", cmd_update, "更新撤稿数据库", False)
    add("doctor", cmd_doctor, "检查运行环境", False)
    a = p.parse_args(argv)
    try:
        return a.fn(a) or 0
    except (ValueError, FileNotFoundError, RuntimeError, FileExistsError) as e:
        print(f"错误：{e}", file=sys.stderr)
        return 4
    except Exception as e:                 # Python 默认退出码 1 与“底线”撞车
        import traceback
        traceback.print_exc()
        print(f"错误：{type(e).__name__}: {e}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())
