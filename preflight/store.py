"""状态存储：一份只追加的台账（ledger.jsonl），所有清单勾选、说明、放行、签名都是其中的事件。

每个事件含前一事件的哈希，改动历史会断链；配置了 roster（组内成员与 SSH 公钥）时，签名与放行必须带有效 SSH 签名。
"""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import yaml

try:
    import fcntl
except ImportError:            # Windows
    fcntl = None

from .context import CODE_EXT, CODE_UNREAD, Project, sha256_file, walk_files
from .models import jsonable

ROLES = {"first_author": "第一作者", "advisor": "导师/通讯作者", "auditor": "组内审核人", "coauthor": "合作者", "system": "系统"}


_SHA: dict[tuple, str] = {}


def _sha_cached(f: Path) -> str:
    """网页每次刷新都要核对摘要；大小、mtime、ctime、inode 都没变才复用。"""
    st = f.stat()
    k = (str(f), st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino)
    if k not in _SHA:
        _SHA[k] = sha256_file(f)
    return _SHA[k]


def tree_digest(root: Path | None, exts: set[str] | None = None) -> str:
    """目录内容摘要。检查会读到的文件（≤512 MB）全文哈希；更大的取 大小 + 首尾，且会在覆盖检查里列为未读。"""
    if not root:
        return ""
    h = hashlib.sha256()
    base = root if root.is_dir() else root.parent
    skipped: list = []
    for f in walk_files(root, exts, skipped=skipped):
        n = f.stat().st_size
        h.update(f"{f.relative_to(base)}|{n}|".encode("utf-8", "surrogateescape"))
        try:
            if n <= 512 << 20:
                h.update(bytes.fromhex(_sha_cached(f)))
            else:
                with open(f, "rb") as fh:
                    h.update(fh.read(1 << 20))
                    fh.seek(-(1 << 20), 2)
                    h.update(fh.read())
        except OSError:
            h.update(b"unreadable")
    for p, why in skipped:
        h.update(f"{p}|{why}".encode("utf-8", "surrogateescape"))
    return h.hexdigest()


def input_digests(prj: Project) -> dict[str, str]:
    d = {"pdf": prj.paper.sha256}
    tex = prj.paper.tex and (prj.paper.tex if prj.paper.tex.is_dir() else prj.paper.tex.parent)      # 检查读的是整个源码目录
    for k, roots, ex in (("tex", [tex], None), ("code", [prj.code], CODE_EXT | CODE_UNREAD), ("data", prj.data, None), ("logs", prj.logs, None)):
        r = [tree_digest(x, ex) for x in roots if x]
        if r:
            d[k] = hashlib.sha256("|".join(r).encode()).hexdigest()
    mf = prj.workdir / "archive_manifest.json"
    if mf.exists():
        d["manifest"] = sha256_file(mf)
    return d


class Ledger:
    def __init__(self, prj: Project):
        self.dir = prj.workdir
        self.path = self.dir / "ledger.jsonl"
        self.mirror = Path(prj.config["mirror"]).expanduser() if prj.config.get("mirror") else None
        rp = prj.config.get("roster")
        self.roster = []
        if rp:
            q = Path(str(rp)).expanduser()
            q = q if q.is_absolute() else prj.workdir.parent / q
            self.roster = yaml.safe_load(q.read_text())["members"]

    @property
    def strict(self) -> bool:
        return bool(self.roster)

    def events(self) -> list[dict]:
        return [json.loads(x) for x in self.path.read_text(encoding="utf-8").split("\n") if x.strip()] if self.path.exists() else []

    @staticmethod
    def _hash(e: dict) -> str:
        return hashlib.sha256(json.dumps({k: v for k, v in e.items() if k not in ("hash", "sig")}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def _id(ev: list[dict]) -> str:
        """项目身份 = 首条记录的哈希；与文件夹叫什么无关。"""
        return ev[0]["hash"][:16] if ev else ""

    def _mirror_file(self, ev: list[dict]) -> Path | None:
        return next(iter(sorted(self.mirror.glob(f"*-{self._id(ev)}.jsonl"))), None) if self.mirror and ev else None

    @contextmanager
    def _lock(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / "ledger.lock", "w") as f:
            if fcntl:
                fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def append(self, type_: str, data: dict, actor: str = "", role: str = "system", ssh_key: str | None = None) -> dict:
        with self._lock():                       # 命令行与网页可能同时写
            return self._append(type_, data, actor, role, ssh_key)

    def _append(self, type_: str, data: dict, actor: str = "", role: str = "system", ssh_key: str | None = None) -> dict:
        ev = self.events()
        e = {"seq": len(ev), "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "type": type_, "actor": actor or getpass.getuser(), "role": role, "data": data,
             "prev": ev[-1]["hash"] if ev else ""}
        if self.mirror:
            e["mirrored"] = True
            if ev and any(x.get("mirrored") for x in ev) and not self._mirror_file(ev):
                raise RuntimeError(f"组内镜像 {self.mirror} 中找不到本项目的台账，请先恢复镜像目录")
        e["hash"] = self._hash(e)
        if ssh_key:
            r = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", os.path.expanduser(ssh_key), "-n", "preflight"], input=e["hash"], capture_output=True, text=True)
            if r.returncode:
                raise RuntimeError(f"SSH 签名失败：{r.stderr.strip()}")
            e["sig"] = r.stdout
        elif self.strict and type_ in ("sign", "waive"):
            raise RuntimeError("本项目配置了成员名册（roster），签名与放行必须附带 SSH 私钥：--ssh-key ~/.ssh/id_ed25519")
        if self.strict and type_ in ("sign", "waive") and not self.authentic(e):
            raise RuntimeError(f"签名与名册不符：{e['actor']}（{ROLES.get(role, role)}）")
        line = json.dumps(e, ensure_ascii=False) + "\n"
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(line)
        if self.mirror:
            self.mirror.mkdir(parents=True, exist_ok=True)
            m = self._mirror_file(ev)
            new = m is None
            m = m or self.mirror / f"{self.dir.parent.name}-{self._id(ev + [e])}.jsonl"
            with open(m, "a", encoding="utf-8") as f:
                f.write("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in ev) + line if new else line)
        return e

    def verify(self) -> list[str]:
        """返回问题列表；空列表 = 台账完整。"""
        bad, prev = [], ""
        for i, e in enumerate(self.events()):
            if e["prev"] != prev or e["seq"] != i or self._hash(e) != e["hash"]:
                bad.append(f"第 {i} 条台账记录被改动或缺失前序")
                break
            prev = e["hash"]
        ev = self.events()
        if ev and any(x.get("mirrored") for x in ev):
            m = self._mirror_file(ev)
            if not self.mirror:
                bad.append("本项目曾启用组内镜像（mirror），现在的配置里没有了")
            elif not m:
                bad.append(f"组内镜像 {self.mirror} 中找不到本项目的台账")
            elif [x["hash"] for x in ev] != [json.loads(x)["hash"] for x in m.read_text(encoding="utf-8").split("\n") if x.strip()]:
                bad.append("本地台账与组内镜像不一致")
        return bad

    def authentic(self, e: dict) -> bool:
        """严格模式下校验 SSH 签名与角色；未配置名册时只能信任填写的姓名。"""
        if not self.strict:
            return True
        m = next((x for x in self.roster if x["name"] == e["actor"] and e["role"] in ([x["role"]] if isinstance(x["role"], str) else x["role"])), None)
        if not m or not e.get("sig"):
            return False
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            (t / "allowed").write_text(f"member {' '.join(m['key'].split()[:2])}\n")
            (t / "sig").write_text(e["sig"])
            r = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", str(t / "allowed"), "-I", "member", "-n", "preflight", "-s", str(t / "sig")],
                               input=e["hash"], capture_output=True, text=True)
        return r.returncode == 0

    # ---------------------------------------------------------------- 由事件折叠出的当前状态
    def state(self) -> dict:
        s = {"tier": "standard", "answers": {}, "ai_stages": [], "ai_note": "", "explain": {}, "waive": {}, "signs": [], "audit": None, "archives": [], "had_roster": False}
        for e in self.events():
            d, t = e["data"], e["type"]
            s["had_roster"] |= bool(e.get("sig"))
            who = {"actor": e["actor"], "role": e["role"], "ts": e["ts"]}
            if t == "answer":
                s["answers"].update(d.get("answers", {}))
                for k in ("tier", "ai_stages", "ai_note"):
                    if k in d:
                        s[k] = d[k]
            elif t == "explain":
                s["explain"][d["fingerprint"]] = {**d, **who}
            elif t == "waive" and self.authentic(e):
                s["waive"][d["fingerprint"]] = {**d, **who}
            elif t == "sign" and self.authentic(e):
                s["signs"].append({**d, **who, "hash": e["hash"], "ssh": bool(e.get("sig"))})
            elif t == "audit":
                s["audit"] = {**d, **who}
                s["had_roster"] |= bool((d.get("policy") or {}).get("roster"))
            elif t == "archive":
                s["archives"].append({**d, **who})
        return s


def rel_key(prj: Project, f: Path) -> str:
    """清单里用相对项目目录的路径，整个文件夹搬走或复制后仍核对自己这一份。"""
    root = prj.workdir.resolve().parent
    a = Path(os.path.abspath(f))
    return str(a.relative_to(root)) if a.is_relative_to(root) else str(a)


def write_manifest(prj: Project, roots: list[Path], readonly: bool) -> tuple[Path, int]:
    """为原始数据/日志生成 SHA256 清单并登记到台账；重新归档时，与上一版不同的文件会被记下来。"""
    prj.workdir.mkdir(parents=True, exist_ok=True)
    out = prj.workdir / "archive_manifest.json"
    old = json.loads(out.read_text(encoding="utf-8"))["files"] if out.exists() else {}
    fs = {}
    for r in roots:
        for f in walk_files(r):
            fs[rel_key(prj, f)] = {"sha256": sha256_file(f), "size": f.stat().st_size}
            if readonly:
                f.chmod(f.stat().st_mode & ~0o222)
    out.write_text(json.dumps(jsonable({"created": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "readonly": readonly, "files": fs}), ensure_ascii=False, indent=1), encoding="utf-8")
    Ledger(prj).append("archive", jsonable({"manifest": sha256_file(out), "files": len(fs), "changed": sorted(k for k in old if k in fs and fs[k]["sha256"] != old[k]["sha256"])[:200],
                                            "removed": sorted(k for k in old if k not in fs)[:200]}))
    return out, len(fs)
