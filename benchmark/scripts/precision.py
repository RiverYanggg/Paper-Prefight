"""抽检告警准不准：随机抽“需核对”及以上的告警，把论文相关页的图和文字交给 Codex 独立复核。用法：python benchmark/scripts/precision.py 名称=结果目录 pdf目录 --key 答案.json --n 80 --out x.json"""
import argparse,json,random,re,subprocess,tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pymupdf
H=Path(__file__).parent; L={"INFO":0,"LOW":1,"MEDIUM":2,"HIGH":3,"BLOCKER":4}
ap=argparse.ArgumentParser(); ap.add_argument("arm"); ap.add_argument("pdf"); ap.add_argument("--key",required=True); ap.add_argument("--only",default=""); ap.add_argument("--group",default="all"); ap.add_argument("--split",default="blind"); ap.add_argument("--n",type=int,default=80); ap.add_argument("--out",required=True); ap.add_argument("--seed",type=int,default=5); a=ap.parse_args()
n,d=a.arm.split("=",1); K=json.loads(Path(a.key).read_text())
P=[]
for k in K:
    p=Path(d)/f"{k['id']}.json"
    if p.exists(): P+=[(k["id"],f) for c in json.loads(p.read_text())["checks"].values() for f in c["findings"] if L[f["severity"]]>=2 and (not a.only or f["check"].endswith(a.only))]
random.Random(a.seed).shuffle(P); total=len(P); P=P[:a.n]
Q="""You are independently verifying one alarm raised by an automated paper checker. Page images are attached and page text is below. Decide whether the alarm's factual claim about the paper is right.
- "correct": the paper really contains this inconsistency / error / missing item / image reuse / suspicious pattern as described, and an author should fix or explain it.
- "trivial": factually right but so minor or conventional that a careful author would not need to act.
- "wrong": the checker misread the paper, miscalculated, or the paper explains it.
- "cannot_tell": not decidable from what is given (e.g. needs a database lookup or raw data).
Recompute numbers yourself. Do not use web search. Reply JSON only: {"verdict":"...","why":"<=30 words"}
"""
def go(x):
    i,f=x; doc=pymupdf.open(Path(a.pdf)/f"{i}.pdf"); T=[re.sub(r"\s+"," ",p.get_text()) for p in doc]; pg={int(z)-1 for z in re.findall(r"p\.(\d+)",f["location"])}
    for q in re.findall(r"「(.+?)」",f["evidence"],re.S):
        s=re.sub(r"\s+"," ",q)[:40]; pg|={j for j,t in enumerate(T) if s in t}
    for m in re.findall(r"(?:Table|Figure|Fig\.|表|图)\s*(\d+)",f["title"]+f["evidence"])[:3]: pg|={j for j,t in enumerate(T) if re.search(rf"(Table|Figure|Fig\.?)\s*{m}\s*[:.|]",t)}
    pg=sorted(j for j in pg if j<len(doc))[:7]
    with tempfile.TemporaryDirectory() as t:
        im=[]
        for j in pg: q=f"{t}/p{j+1}.png"; doc[j].get_pixmap(dpi=130).save(q); im+=["-i",q]
        pr=Q+f"\nALARM ({f['severity']}): {f['title']}\nLOCATION: {f['location']}\nEVIDENCE: {f['evidence'][:2500]}\n\nPAGES GIVEN: {[j+1 for j in pg]}\n"+"\n".join(f"=== page {j+1} ===\n{T[j][:7000]}" for j in pg)
        for _ in range(2):
            try:
                subprocess.run(["codex","exec","--skip-git-repo-check","--sandbox","read-only","-c","model_reasoning_effort=\"medium\"","-o",f"{t}/o",*im,"-"],input=pr,capture_output=True,text=True,timeout=900,cwd=t); s=Path(f"{t}/o").read_text(); r=json.loads(s[s.index("{"):s.rindex("}")+1]); break
            except Exception as e: r=dict(verdict="error",why=str(e)[:200])
    return dict(id=i,check=f["check"],severity=f["severity"],title=f["title"],location=f["location"],**r)
with ThreadPoolExecutor(8) as ex: O=list(ex.map(go,P))
Path(a.out).write_text(json.dumps(dict(arm=n,group=a.group,split=a.split,total=total,sample=O),ensure_ascii=False,indent=1))
import collections; print(n,a.split,a.group,"总告警",total,"抽",len(O),collections.Counter(o["verdict"] for o in O)); print({s:dict(collections.Counter(o["verdict"] for o in O if o["severity"]==s)) for s in ("MEDIUM","HIGH","BLOCKER")})
