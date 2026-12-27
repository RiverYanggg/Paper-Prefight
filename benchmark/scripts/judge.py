"""逐条判定：某一处已知问题有没有被指出。裁判用 Codex（既不是 DeepSeek 也不是 Claude），各系统的结果打乱匿名后一起给它看。
用法：python benchmark/scripts/judge.py 名称=结果目录 [名称=目录 ...] --key 答案.json --out judged.json [--ids ...] [--jobs 8]
"""
import argparse,json,random,re,subprocess,tempfile,hashlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
H=Path(__file__).parent; L={"INFO":0,"LOW":1,"MEDIUM":2,"HIGH":3,"BLOCKER":4}
RULE="""You are scoring paper-checking systems. For each KNOWN PROBLEM decide, for each anonymous system, which of its reported findings (if any) points out that same problem.
A finding counts only if BOTH hold:
1. same place: it concerns the same figure/table/equation/sentence/reference as the known problem (or explicitly quotes one of the two conflicting statements);
2. same defect: it says what is wrong in substantially the same way (e.g. "these two panels show the same image", "this mean is wrong", "3 vs 5 seeds"). For synthetic/random-number data, a finding that the curve/points match a pseudo-random generator, or that curves share noise or are copies, in that same figure counts.
Does NOT count: a different error in the same table or figure; only saying the passage is unrelated to the paper; generic suspicion; a finding that concludes this item is fine.
If the known problem lists only a location with no detail (marked LOCATION-ONLY), a finding that claims an objective error at that exact location counts.
If several findings match choose the best match. Do not use any tools or files; everything needed is below.
Reply with JSON only: {"results":[{"item":<item no>,"system":"<letter>","finding":<finding no or null>,"why":"<at most 20 words>"}]} covering every item x system pair.
"""
def findings(d,i):
    p=Path(d)/f"{i}.json"
    if not p.exists(): return None
    F=[f for c in json.loads(p.read_text())["checks"].values() for f in c["findings"] if L[f["severity"]]>=1]
    return F
def rel(F,items):
    """文献类太多时只留可能相关的，其余类型全部保留。"""
    keep=[]; T=" ".join(x["desc"]+" ".join(x.get("where") or []) for x in items).lower()
    for f in F:
        if f["check"].startswith("citation.verify") and not any(w in T for w in re.findall(r"[a-z]{7,}",f["title"].lower())): continue
        keep.append(f)
    return keep
def call(prompt):
    with tempfile.TemporaryDirectory() as t:
        subprocess.run(["codex","exec","--skip-git-repo-check","--sandbox","read-only","-c","model_reasoning_effort=\"medium\"","-o",f"{t}/o","-"],input=prompt,capture_output=True,text=True,timeout=900,cwd=t)
        s=Path(f"{t}/o").read_text(); return json.loads(s[s.index("{"):s.rindex("}")+1])["results"]
def one(k,arms,cache):
    its=[x for x in k["items"] if x.get("use",True)]
    A=[(n,findings(d,k["id"])) for n,d in arms]; A=[(n,rel(F,its)) for n,F in A if F is not None]
    if not A or not its: return []
    random.Random(k["id"]).shuffle(A); P=[RULE,"\nKNOWN PROBLEMS"]
    for j,x in enumerate(its): P.append(f"[{j+1}] ({x['type']}) {'LOCATION-ONLY ' if x.get('loc_only') else ''}{x['desc']} | where: {', '.join(x.get('where') or []) or '-'}")
    for s,(n,F) in enumerate(A):
        P.append(f"\n===== SYSTEM {chr(65+s)} =====")
        P+= [f"({j+1}) {f['title']} | {f['location']}\n    {re.sub(chr(92)+'s+',' ',f['evidence'])[:700]}" for j,f in enumerate(F)] or ["(no findings)"]
    pr="\n".join(P); c=cache/(hashlib.sha1(pr.encode()).hexdigest()+".json")
    if c.exists(): R=json.loads(c.read_text())
    else:
        for t in range(3):
            try: R=call(pr); break
            except Exception as e: err=e; R=None
        if R is None: print(k["id"],"裁判失败",err,flush=True); return []
        c.write_text(json.dumps(R,ensure_ascii=False))
    out=[]; got={(r["item"],r["system"]):r for r in R}
    for s,(n,F) in enumerate(A):
        for j,x in enumerate(its):
            r=got.get((j+1,chr(65+s))) or {}; f=r.get("finding"); f=F[f-1] if isinstance(f,int) and 0<f<=len(F) else None
            out.append(dict(id=k["id"],item=x["iid"],arm=n,level=L[f["severity"]] if f else -1,check=f["check"] if f else "",title=f["title"] if f else "",why=r.get("why",""),missing=not r))
    return out
if __name__=="__main__":
    ap=argparse.ArgumentParser(); ap.add_argument("arms",nargs="+"); ap.add_argument("--out",required=True); ap.add_argument("--ids",default=""); ap.add_argument("--jobs",type=int,default=8); ap.add_argument("--key",required=True)
    a=ap.parse_args(); arms=[x.split("=",1) for x in a.arms]; K=[k for k in json.loads(Path(a.key).read_text()) if k["items"] and (not a.ids or k["id"] in a.ids.split(","))]; cache=H/"judge_cache"; cache.mkdir(exist_ok=True)
    with ThreadPoolExecutor(a.jobs) as ex: R=[r for x in ex.map(lambda k:one(k,arms,cache),K) for r in x]
    Path(a.out).write_text(json.dumps(R,ensure_ascii=False,indent=1))
    for n,_ in arms:
        q=[r for r in R if r["arm"]==n]; print(n,sum(r["level"]>=2 for r in q),"/",len(q))
