"""账号、论文索引和版本队列（SQLite）。勾选、说明、放行、签名不在这里，仍写入每篇论文自己的只追加台账。"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
create table if not exists users(id integer primary key, login text unique not null collate nocase, name text unique not null, pw text not null, role text not null, admin int not null default 0, active int not null default 1, created real);
create table if not exists invites(token text primary key, role text not null, user_id int, by_id int, expires real, used real);
create table if not exists sessions(token text primary key, user_id int not null, csrf text not null, expires real not null);
create table if not exists papers(id text primary key, title text not null, venue text, deadline text, author_id int not null, advisor_id int not null, created real, archived int not null default 0, private int not null default 0);
create table if not exists versions(paper_id text, n int, filename text, sha text, note text, by_id int, uploaded real, state text not null, error text, started real, finished real, depth text not null default '', primary key(paper_id, n));
create table if not exists feedback(id integer primary key, paper_id text, n int, fingerprint text, "check" text, title text, user_id int, note text, ts real, unique(paper_id, fingerprint, user_id));
create table if not exists messages(id integer primary key, paper_id text not null, n int not null, user_id int not null, role text not null, text text not null, fp text, fp_title text, state text not null, ts real);
"""


def sha(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


def hash_pw(p: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    return salt.hex() + "$" + hashlib.scrypt(p.encode(), salt=salt, n=2 ** 14, r=8, p=1).hex()


def check_pw(p: str, h: str) -> bool:
    return hmac.compare_digest(hash_pw(p, bytes.fromhex(h.split("$")[0])), h)


DUMMY = hash_pw(secrets.token_hex(8))          # 账号不存在时也算一次，避免从耗时看出账号是否存在


class DB:
    def __init__(self, path: Path):
        self.c = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.c.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.c.execute("pragma journal_mode=wal")
        self.c.executescript(SCHEMA)
        if "depth" not in {r[1] for r in self.c.execute("pragma table_info(versions)")}:      # 0.3 及更早的数据：没有审核深度，留空
            self.c.execute("alter table versions add column depth text not null default ''")
        path.chmod(0o600)

    def all(self, q, *a) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.c.execute(q, a).fetchall()]

    def one(self, q, *a) -> dict | None:
        r = self.all(q, *a)
        return r[0] if r else None

    def run(self, q, *a) -> int:
        with self.lock:
            return self.c.execute(q, a).rowcount

    def session(self, uid: int, days=14) -> tuple[str, str]:
        t, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        self.run("delete from sessions where expires<?", time.time())
        self.run("insert into sessions values(?,?,?,?)", sha(t), uid, csrf, time.time() + days * 86400)
        return t, csrf

    def invite(self, role: str, by: int | None, user_id: int | None = None, days=7) -> str:
        t = secrets.token_urlsafe(24)
        self.run("insert into invites values(?,?,?,?,?,null)", sha(t), role, user_id, by, time.time() + days * 86400)
        return t
