"""Retraction Watch（Crossref 公开数据）本地索引：按 DOI / 标题查撤稿状态。"""
from __future__ import annotations

import csv
import gzip
import io
from functools import lru_cache
from pathlib import Path

from .refs import norm

DB = Path(__file__).parent / "data" / "retraction_index.tsv.gz"
URL = "https://gitlab.com/crossref/retraction-watch-data/-/raw/main/retraction_watch.csv"


def build(csv_path: Path, out: Path = DB) -> int:
    n = 0
    csv.field_size_limit(10 ** 9)
    with open(csv_path, encoding="utf-8", errors="replace", newline="") as f, gzip.open(out, "wt", encoding="utf-8", compresslevel=9) as g:
        for r in csv.DictReader(f):
            doi = (r["OriginalPaperDOI"] or "").strip().lower()
            doi = "" if doi in {"unavailable", "n/a"} else doi
            reason = ";".join(x.strip("+ ") for x in (r["Reason"] or "").split(";") if x.strip())[:160]
            row = [doi, norm(r["Title"])[:200], (r["RetractionDate"] or "").split(" ")[0], r["RetractionNature"], reason,
                   (r["RetractionDOI"] or "").strip().lower()]
            g.write("\t".join(c.replace("\t", " ").replace("\n", " ") for c in row) + "\n")
            n += 1
    return n


def update(out: Path = DB) -> int:
    import tempfile

    import requests
    with tempfile.NamedTemporaryFile(suffix=".csv") as tmp:
        with requests.get(URL, stream=True, timeout=120) as r:
            r.raise_for_status()
            for c in r.iter_content(1 << 20):
                tmp.write(c)
        tmp.flush()
        return build(Path(tmp.name), out)


@lru_cache(maxsize=1)
def _index():
    by_doi: dict[str, list] = {}
    by_title: dict[str, list] = {}
    if not DB.exists():
        return by_doi, by_title
    with io.TextIOWrapper(gzip.open(DB, "rb"), encoding="utf-8") as f:
        for line in f:
            doi, title, date, nature, reason, notice = line.rstrip("\n").split("\t")
            rec = {"date": date, "nature": nature, "reason": reason, "notice": notice, "title": title, "doi": doi}
            if doi:
                by_doi.setdefault(doi, []).append(rec)
            if len(title.split()) >= 6:
                by_title.setdefault(title, []).append(rec)
    return by_doi, by_title


def size() -> int:
    return sum(len(v) for v in _index()[0].values())


def lookup(doi: str = "", title: str = "") -> dict | None:
    """返回当前有效状态；若其后已 Reinstatement 则视为未撤稿。"""
    by_doi, by_title = _index()
    recs = by_doi.get(doi.lower().strip()) if doi else None
    how = "DOI"
    if not recs and title and not doi:
        recs = by_title.get(norm(title)[:200])
        how = "标题"
    if not recs:
        return None

    def key(r):
        m, d, y = (r["date"].split("/") + ["0", "0", "0"])[:3]
        return int(y or 0), int(m or 0), int(d or 0)
    recs = sorted(recs, key=key)
    if recs[-1]["nature"] == "Reinstatement":
        return None
    order = {"Retraction": 0, "Expression of concern": 1, "Correction": 2, "Reinstatement": 3}
    return min(recs, key=lambda r: order.get(r["nature"], 9)) | {"matched_by": how}
