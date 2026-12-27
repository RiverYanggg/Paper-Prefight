"""DBLP 本地索引：由官方 dump（https://dblp.org/xml/dblp.xml.gz，CC0）构建，约 800 万条。

好处：不受在线接口限流影响、毫秒级、并且不会把未发表论文的引用列表发给任何第三方。
"""
from __future__ import annotations

import gzip
import html
import os
import re
import sqlite3
import threading
from pathlib import Path

from .refs import norm

URL = "https://dblp.org/xml/dblp.xml.gz"
DEFAULT = Path(os.environ.get("PREFLIGHT_HOME", Path.home() / ".cache" / "preflight")) / "dblp.sqlite"
TYPES = ("article", "inproceedings", "proceedings", "book", "incollection", "phdthesis", "mastersthesis", "data")
_local = threading.local()


def _records(fp):
    """逐条产出原始 XML 片段。dblp.xml 每个字段一行，用文本切分比 DTD 解析稳健得多。"""
    start = re.compile(r"<(" + "|".join(TYPES) + r")\s[^>]*key=\"([^\"]+)\"")
    buf, key, typ = [], None, None
    for line in fp:
        while line:
            if key is None:
                m = start.search(line)
                if not m:
                    break
                typ, key = m.group(1), m.group(2)
                buf, line = [], line[m.end():]
            end = line.find(f"</{typ}>")
            if end < 0:
                buf.append(line)
                break
            buf.append(line[:end])
            yield key, "".join(buf)
            line = line[end + len(typ) + 3:]
            key = None


def build(src: Path, out: Path = DEFAULT, progress=print) -> int:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript("""pragma journal_mode=off; pragma synchronous=off;
        create table pub(id integer primary key, nt text, title text, authors text, year int, key text);
        create virtual table ft using fts5(nt, content='', detail='none', columnsize=0);""")
    tag = re.compile(r"<(author|editor|title|year)(?:\s[^>]*)?>(.*?)</\1>", re.S)
    n, A, B = 0, [], []
    with gzip.open(src, "rt", encoding="iso-8859-1") as fp:
        for key, x in _records(fp):
            au, ti, yr, ed = [], "", None, []
            for t, v in tag.findall(x):
                v = html.unescape(re.sub(r"</?(?:i|sub|sup|tt|ref)[^>]*>", "", v)).strip()
                if t == "author":
                    au.append(re.sub(r"\s+\d{4}$", "", v))
                elif t == "editor":
                    ed.append(re.sub(r"\s+\d{4}$", "", v))
                elif t == "title":
                    ti = re.sub(r"\s+", " ", v).rstrip(".")
                elif t == "year" and v.isdigit():
                    yr = int(v)
            nt = norm(ti)
            if not nt or nt == "home page":
                continue
            n += 1
            A.append((n, nt, ti, ";".join((au or ed)[:80]), yr, key))
            B.append((n, nt))
            if len(A) >= 50000:
                db.executemany("insert into pub values(?,?,?,?,?,?)", A)
                db.executemany("insert into ft(rowid,nt) values(?,?)", B)
                A, B = [], []
                if n % 1000000 == 0:
                    progress(f"  {n} 条")
    db.executemany("insert into pub values(?,?,?,?,?,?)", A)
    db.executemany("insert into ft(rowid,nt) values(?,?)", B)
    db.execute("create index i_nt on pub(nt)")
    db.execute("insert into ft(ft) values('optimize')")
    db.commit()
    db.close()
    tmp.replace(out)
    return n


def available(path: Path | None = None) -> bool:
    return (path or DEFAULT).exists()


def _db(path: Path):
    c = getattr(_local, "db", None)
    if c is None or getattr(_local, "path", None) != path:
        c = _local.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        _local.path = path
    return c


def search(title: str, path: Path | None = None, limit: int = 12) -> list[tuple]:
    """返回 (title, [authors], year, key)。先精确，再用最有区分度的词做全文检索。"""
    from rapidfuzz import fuzz
    db = _db(path or DEFAULT)
    nt = norm(title)
    rows = db.execute("select title,authors,year,key from pub where nt=? limit 20", (nt,)).fetchall()
    if not rows:
        w = [x for x in dict.fromkeys(nt.split()) if len(x) >= 3 and x not in
             {"the", "and", "for", "with", "from", "via", "using", "based", "towards", "toward", "are", "can", "learning", "model", "models"}]
        w = sorted(w, key=len, reverse=True)[:7]
        tried = []
        if len(w) >= 2:
            tried.append(w)
            tried += [w[:i] + w[i + 1:] for i in range(len(w))] if len(w) >= 4 else []
        # 连字符差异：pre-training ↔ pretraining
        aw = nt.split()
        qs = [" AND ".join(f'"{x}"' for x in q) for q in tried]
        for a, b in zip(aw, aw[1:]):
            rest = [x for x in w if x not in (a, b)][:4]
            if len(a) <= 6 and len(a + b) >= 6 and rest:
                qs.append(" AND ".join(f'"{x}"' for x in [a + b] + rest))
        ids: set[int] = set()
        for q in qs:
            try:
                ids |= {r[0] for r in db.execute("select rowid from ft where ft match ? limit 300", (q,))}
            except sqlite3.OperationalError:
                continue
            if len(ids) > 1500:
                break
        cand = []
        ids_l = list(ids)
        for i in range(0, len(ids_l), 500):
            ch = ids_l[i:i + 500]
            cand += db.execute(f"select nt,title,authors,year,key from pub where id in ({','.join('?' * len(ch))})", ch).fetchall()
        cand.sort(key=lambda r: -fuzz.ratio(nt, r[0]))
        rows = [r[1:] for r in cand[:limit]]
    return [(t, a.split(";") if a else [], y, k) for t, a, y, k in rows]
