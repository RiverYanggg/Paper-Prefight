"""书目检索：arXiv / Crossref / OpenAlex / DBLP / Semantic Scholar。

* 只发送参考文献的标题 / DOI / arXiv 编号，不发送论文正文，不携带任何用户身份信息。
* 所有响应落盘缓存；任何一个源失败都会记录，绝不把"没查到"和"没查成"混为一谈。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import requests
from rapidfuzz import fuzz

from . import dblp_local
from .refs import norm

UA = "preflight-citation-checker/0.1"
# 各站公开的匿名限额：Crossref 1 次/秒且并发 1；arXiv 3 秒 1 次；OpenAlex 匿名每日约 100 次检索（设 OPENALEX_API_KEY 可提高）
RATE = {"api.openalex.org": 0.15, "api.crossref.org": 1.05, "api2.openreview.net": 0.6, "export.arxiv.org": 3.1,
        "api.semanticscholar.org": 1.2, "doi.org": 0.3}


class SourceDown(Exception):
    pass


@dataclass
class Rec:
    title: str
    authors: list[str]          # 姓氏（norm）
    year: int | None
    doi: str = ""
    arxiv: str = ""
    source: str = ""
    url: str = ""
    retracted: bool = False
    names: list[str] = field(default_factory=list)


class Http:
    def __init__(self, cache: Path):
        cache.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(cache, check_same_thread=False, timeout=60)
        self.db.execute("create table if not exists c(k text primary key, t real, s int, b text)")
        self.lock = threading.Lock()
        self.host_lock: dict[str, threading.Lock] = {}
        self.last: dict[str, float] = {}
        self.fail: dict[str, int] = {}
        self.sess = requests.Session()
        self.sess.headers["User-Agent"] = UA

    def get(self, url: str, params=None, ttl=30 * 86400, headers=None, tries=3) -> tuple[int, str]:
        k = hashlib.sha256((url + json.dumps(params or {}, sort_keys=True)).encode()).hexdigest()
        with self.lock:
            row = self.db.execute("select t,s,b from c where k=?", (k,)).fetchone()
        if row and time.time() - row[0] < ttl:
            return row[1], row[2]
        host = url.split("/")[2]
        if self.fail.get(host, 0) >= 8:
            raise SourceDown(host)
        with self.lock:
            hl = self.host_lock.setdefault(host, threading.Lock())
        err = ""
        for a in range(tries):
            with hl:
                w = RATE.get(host, 0.3) - (time.time() - self.last.get(host, 0))
                if w > 0:
                    time.sleep(w)
                self.last[host] = time.time()
                try:                          # 持锁请求：每个站点并发为 1
                    r = self.sess.get(url, params=params, timeout=30, headers=headers or {})
                except requests.RequestException as e:
                    r, err = None, type(e).__name__
            if r is None:
                time.sleep(1.5 * (a + 1))
                continue
            if r.status_code in (200, 404, 400):
                with self.lock:
                    self.db.execute("insert or replace into c values(?,?,?,?)", (k, time.time(), r.status_code, r.text))
                    self.db.commit()
                self.fail[host] = 0
                return r.status_code, r.text
            err = str(r.status_code)
            ra = float(r.headers.get("Retry-After", 0) or 0) if (r.headers.get("Retry-After") or "0").replace(".", "").isdigit() else 0
            if ra > 120:                      # 日额度用尽，本次运行不再尝试
                self.fail[host] = 99
                raise SourceDown(f"{host}: 限额已用尽")
            time.sleep(min(20, ra or 2.5 * (a + 1)))
        self.fail[host] = self.fail.get(host, 0) + 1
        raise SourceDown(f"{host}: {err}")


def _last(name: str) -> str:
    n = name.split(",")[0] if "," in name else (name.split() or [""])[-1]
    n = re.sub(r"\s+\d{4}$", "", n)
    return norm(n)


class Biblio:
    def __init__(self, cache: Path):
        self.h = Http(cache)
        self.s2key = os.environ.get("S2_API_KEY", "")
        self.oakey = os.environ.get("OPENALEX_API_KEY", "")
        self.mailto = os.environ.get("PREFLIGHT_MAILTO", "")     # 仅当用户主动设置时才附带（Crossref 礼貌池）

    # -- 按标识符
    def arxiv_ids(self, ids: list[str]) -> dict[str, Rec | None]:
        out: dict[str, Rec | None] = {}
        ids = list(dict.fromkeys(ids))
        for i in range(0, len(ids), 40):
            ch = ids[i:i + 40]
            while ch:
                s, txt = self.h.get("https://export.arxiv.org/api/query", {"id_list": ",".join(ch), "max_results": len(ch)})
                if s == 200:
                    recs = self._atom(txt)
                    out |= {a: next((r for r in recs if r.arxiv == a), None) for a in ch}
                    break
                # 只要有一个编号格式不对，arXiv 就整批拒绝：剔掉它再查其余的，不能当成全都不存在
                m = re.search(r"incorrect id format for ([^\s<]+)", txt)
                if not m or m.group(1) not in ch:
                    raise SourceDown(f"export.arxiv.org: {s}")
                out[m.group(1)] = None
                ch = [a for a in ch if a != m.group(1)]
        return out

    @staticmethod
    def _atom(txt: str) -> list[Rec]:
        ns = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
        try:
            root = ET.fromstring(txt)
        except ET.ParseError as e:
            raise SourceDown(f"arxiv 响应无法解析 {e}") from e
        out = []
        for e in root.findall("a:entry", ns):
            t = re.sub(r"\s+", " ", e.findtext("a:title", "", ns)).strip()
            u = e.findtext("a:id", "", ns)
            if t == "Error" or not u:
                continue
            aid = re.sub(r"v\d+$", "", u.split("/abs/")[-1])
            names = [x.findtext("a:name", "", ns) for x in e.findall("a:author", ns)]
            y = e.findtext("a:published", "", ns)[:4]
            out.append(Rec(t, [_last(n) for n in names], int(y) if y else None, e.findtext("x:doi", "", ns) or "", aid, "arXiv",
                           f"https://arxiv.org/abs/{aid}", names=names))
        return out

    def doi(self, doi: str) -> Rec | None:
        s, txt = self.h.get(f"https://api.crossref.org/works/{requests.utils.quote(doi, safe='')}")
        if s == 200:
            return self._cr(json.loads(txt)["message"])
        # 非 Crossref 注册机构（DataCite 等）
        s, txt = self.h.get(f"https://doi.org/api/handles/{doi}")
        if s == 200 and json.loads(txt).get("responseCode") == 1:
            try:                                  # 数据集、软件多登记在 DataCite
                s, txt = self.h.get(f"https://api.datacite.org/dois/{requests.utils.quote(doi, safe='')}")
                a = json.loads(txt)["data"]["attributes"] if s == 200 else {}
                if a.get("titles"):
                    au = [c.get("familyName") or c.get("name") or "" for c in a.get("creators", [])]
                    return Rec(a["titles"][0]["title"], [_last(x) for x in au], a.get("publicationYear"), doi, source="DataCite",
                               url=f"https://doi.org/{doi}", names=[c.get("name", "") for c in a.get("creators", [])])
            except (SourceDown, KeyError, ValueError):
                pass
            return Rec("", [], None, doi, source="doi.org", url=f"https://doi.org/{doi}")
        return None

    @staticmethod
    def _cr(m) -> Rec:
        t = " ".join(m.get("title") or [])
        if m.get("subtitle") and len(t) < 200:
            t += ": " + " ".join(m["subtitle"])
        au = m.get("author") or m.get("editor") or []
        y = next((m[k]["date-parts"][0][0] for k in ("published-print", "published", "published-online", "issued", "created")
                  if m.get(k, {}).get("date-parts", [[None]])[0][0]), None)
        return Rec(re.sub(r"<[^>]+>|\s+", " ", t).strip(), [norm(a.get("family") or a.get("name") or "") for a in au], y, m.get("DOI", "").lower(),
                   source="Crossref", url=m.get("URL", ""), names=[f"{a.get('given', '')} {a.get('family', a.get('name', ''))}".strip() for a in au],
                   retracted=any(u.get("type") == "retraction" for u in m.get("updated-by", []) or []))

    # -- 按标题
    def openalex(self, title: str) -> list[Rec]:
        q = re.sub(r"[^\w\s\-]", " ", title)
        q = re.sub(r"\s+", " ", q).strip()[:240]
        s, txt = self.h.get("https://api.openalex.org/works", {
            "filter": f"title.search:{q}", "per-page": 6,
            "select": "id,doi,title,publication_year,authorships,is_retracted,ids"} | ({"api_key": self.oakey} if self.oakey else {}))
        if s != 200:
            return []
        out = []
        for w in json.loads(txt).get("results", []):
            names = [a["author"].get("display_name") or a.get("raw_author_name") or "" for a in w.get("authorships", [])]
            raw = [a.get("raw_author_name") or "" for a in w.get("authorships", [])]
            out.append(Rec(w.get("title") or "", [_last(n) for n in names] + [_last(n) for n in raw if n], w.get("publication_year"),
                           (w.get("doi") or "").replace("https://doi.org/", "").lower(), source="OpenAlex", url=w.get("id", ""),
                           retracted=bool(w.get("is_retracted")), names=names))
        return out

    def crossref(self, text: str) -> list[Rec]:
        s, txt = self.h.get("https://api.crossref.org/works", {
            "query.bibliographic": text[:400], "rows": 5,
            "select": "DOI,title,subtitle,author,editor,issued,published,URL,updated-by"} | ({"mailto": self.mailto} if self.mailto else {}))
        return [self._cr(m) for m in json.loads(txt)["message"]["items"]] if s == 200 else []

    def dblp(self, title: str) -> list[Rec]:
        """本地 DBLP 索引（preflight build-dblp）。"""
        if not dblp_local.available():
            raise SourceDown("本地 DBLP 索引未安装")
        return [Rec(t, [_last(n) for n in au], y, source="DBLP", url=f"https://dblp.org/rec/{k}", names=au)
                for t, au, y, k in dblp_local.search(title)]

    def openreview(self, title: str) -> list[Rec]:
        s, txt = self.h.get("https://api2.openreview.net/notes/search", {"term": norm(title)[:200], "limit": 5, "content": "title"})
        if s != 200:
            return []
        out = []
        for n in json.loads(txt).get("notes", []):
            c = n.get("content", {})
            val = lambda k: (c.get(k) or {}).get("value") if isinstance(c.get(k), dict) else c.get(k)  # noqa: E731
            names = [x if isinstance(x, str) else str(x.get("fullname") or x.get("name") or "") for x in (val("authors") or [])]
            names = [x for x in names if x.strip()]
            ts = n.get("pdate") or n.get("cdate") or 0
            out.append(Rec(val("title") or "", [_last(x) for x in names], time.gmtime(ts / 1000).tm_year if ts else None,
                           source="OpenReview", url=f"https://openreview.net/forum?id={n.get('forum', '')}", names=names))
        return out

    def arxiv_title(self, title: str, author: str = "") -> list[Rec]:
        # arXiv 检索会把停用词当成“必须命中却没有索引”，带上就返回 0 条
        w = [x for x in dict.fromkeys(norm(title).split()) if len(x) > 2 and x not in STOP and x.isascii()][:10]
        if not w:
            return []
        q = " AND ".join(f"ti:{x}" for x in w)
        if author.isascii() and len(author) > 2 and author.isalpha():      # 题名被改过时，靠一作 + 部分词找回原文
            q = f"({q}) OR (au:{author} AND ({' OR '.join('ti:' + x for x in sorted(w, key=len, reverse=True)[:6])}))"
        _, txt = self.h.get("https://export.arxiv.org/api/query", {"search_query": q, "max_results": 10})
        return self._atom(txt)

    def s2(self, title: str) -> list[Rec]:
        s, txt = self.h.get("https://api.semanticscholar.org/graph/v1/paper/search/match",
                            {"query": title[:250], "fields": "title,authors,year,externalIds,url"},
                            headers={"x-api-key": self.s2key} if self.s2key else None, tries=2)
        if s != 200:
            return []
        out = []
        for p in json.loads(txt).get("data", []):
            names = [a.get("name") or "" for a in p.get("authors", [])]
            e = p.get("externalIds") or {}
            out.append(Rec(p.get("title") or "", [_last(n) for n in names], p.get("year"), (e.get("DOI") or "").lower(), e.get("ArXiv", ""),
                           "SemanticScholar", p.get("url", ""), names=names))
        return out


STOP = set("a an the of on in to for with and or by from via as at is are be can do does how what when why not no it its their your our we you using use towards toward "
           "into over under without within between through beyond than that this these those all".split())


def title_diff(cited: str, true: str) -> list[str]:
    """引用题名里有、真实题名里没有的实词（容忍拼写变体、连写、省略副标题）。"""
    from rapidfuzz.distance import Levenshtein
    A, B = norm(cited).split(), norm(true).split()
    jb = "".join(B)
    out = []
    for i, w in enumerate(A):
        if len(w) < 4 or w in STOP or w in jb or w.rstrip("s") in jb:
            continue
        if any(len(x) > 3 and (Levenshtein.distance(w, x) <= (1 if len(w) < 7 else 2) or x[:5] == w[:5] and abs(len(x) - len(w)) <= 4) for x in B):
            continue
        if (A[i - 1] if i else "") + w in jb or w + (A[i + 1] if i + 1 < len(A) else "") in jb:
            continue
        out.append(w)
    return out


_NEG = {"non", "not", "no", "without", "un", "never"}


def title_flip(cited: str, true: str) -> str:
    """字面几乎一样、意思却变了的改动：否定词增删，或两处关键词对调。"""
    A, B = norm(cited).split(), norm(true).split()
    na, nb = sorted(w for w in A if w in _NEG), sorted(w for w in B if w in _NEG)
    ja, jb = "".join(A), "".join(B)
    if na != nb and ja != jb and abs(len(A) - len(B)) <= 2:          # 题名完整可比时才判断，省略副标题的不算
        return f"否定词不一致（引用：{'/'.join(na) or '无'}；原题：{'/'.join(nb) or '无'}）"
    ca, cb = ([w.rstrip("s") for w in X if len(w) > 3 and w not in STOP] for X in (A, B))
    if ca != cb and len(ca) >= 4 and sorted(ca) == sorted(cb):
        sw = [w for w, v in zip(ca, cb) if w != v]
        if len(sw) == 2:
            return f"关键词位置对调：{sw[0]} ↔ {sw[1]}"
    return ""


def title_sim(a: str, b: str) -> float:
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    s = fuzz.ratio(a, b)
    # 省略副标题
    short, long = sorted((a, b), key=len)
    if len(short.split()) >= 4 and long.startswith(short):
        s = max(s, 95)
    # 断词/空格差异
    s = max(s, fuzz.ratio(a.replace(" ", ""), b.replace(" ", "")))
    return s
