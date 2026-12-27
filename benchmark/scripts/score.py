"""由 results/ 里的逐条判分和提醒抽查，重算报告里的检出率和误判率。用法：python benchmark/scripts/score.py"""
import collections
import json
import random
from pathlib import Path

B = Path(__file__).resolve().parents[1]
load = lambda p: json.loads((B / p).read_text(encoding="utf-8"))  # noqa: E731


def interval(hits: dict, n=2000):
    """按论文重复抽样的 95% 区间。"""
    P, R, o = list(hits.values()), random.Random(0), []
    for _ in range(n):
        s = [x for h in R.choices(P, k=len(P)) for x in h]
        o.append(sum(s) / len(s))
    o.sort()
    return o[int(n * .025)], o[int(n * .975)]


for title, split, judged in (("真实错误·测试集", "test", "test"), ("自造假引用", "fake_refs", "test"), ("植入错误", "planted", "planted"), ("真实错误·开发集", "dev", "dev")):
    ids = {x["iid"]: k["id"] for k in load(f"splits/{split}.json") for x in k["items"]}
    V = collections.defaultdict(lambda: collections.defaultdict(list))
    for r in load(f"results/judged_{judged}.json"):
        if r["item"] in ids:
            V[r["arm"]][ids[r["item"]]].append(r["level"] >= 2)          # “需核对”及以上才算检出
    print(f"\n{title}，{len(ids)} 处")
    for arm, h in V.items():
        x = [i for v in h.values() for i in v]
        assert len(x) == len(ids), (arm, len(x))
        lo, hi = interval(h)
        print(f"  {arm}：{sum(x)}（{sum(x) / len(x):.0%}，区间 {lo:.0%}–{hi:.0%}）")
print("\n提醒抽查（误判率 = 不成立 ÷ 能判断的）")
for f in sorted((B / "results").glob("precision_*.json")):
    c = collections.Counter(x["verdict"] for x in json.loads(f.read_text(encoding="utf-8")))
    good, bad = c["correct"], c["wrong"] + c["trivial"]                  # “属实但不值得改”也按不成立算
    print(f"  {f.stem[10:]}：成立 {good}，不成立 {bad}，判断不了 {c['cannot_tell']}，误判率 {bad / (good + bad):.0%}")
