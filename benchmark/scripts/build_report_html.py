"""把报告正文 report.md 和标注表合成一个离线 HTML。在仓库根目录运行：
python benchmark/scripts/build_report_html.py benchmark/scripts/report.md benchmark/labels/errors.csv docs/实验过程与结果.html
不带错误清单的普通文档，第二个参数写 -：
python benchmark/scripts/build_report_html.py docs/开发文档.md - docs/开发文档.html"""
import json,re,html,csv,sys,collections
md=open(sys.argv[1]).read()
PLAIN=sys.argv[2]=='-'; rows=[] if PLAIN else list(csv.DictReader(open(sys.argv[2],encoding='utf-8-sig')))
T='论文诚信自查系统：实验过程与结果'
if md.startswith('# '): T,md=md[2:].split('\n',1)
code=[]
md=re.sub(r'^```\w*\n(.*?)^```$',lambda m:(code.append(m[1]),f'<!-- code {len(code)-1} -->')[1],md,flags=re.S|re.M)
E=html.escape
def inl(s):
    s=E(s,quote=False); s=re.sub(r'`([^`]+)`',r'<code>\1</code>',s); s=re.sub(r'\*\*(.+?)\*\*',r'<strong>\1</strong>',s)
    return re.sub(r'\[([^\]]+)\]\((https?://[^)]+)\)',r'<a href="\2">\1</a>',s)
def chart():
    T=[r for r in rows if r['题组']=='test']; C=collections.OrderedDict()
    for r in T: C.setdefault(r['错误类型'],collections.Counter())[r['最终版']]+=1
    L=sorted(C.items(),key=lambda z:z[1]['检出']/sum(z[1].values())); k=21; o=[]
    for i,(n,c) in enumerate(L):
        y=66+i*36; x=130; N=sum(c.values()); o.append(f'<text x="118" y="{y+17}" text-anchor="end">{n}</text>')
        for st,cl in (('检出','hit'),('标轻','light'),('未发现','miss')):
            w=c[st]*k
            if w: o.append(f'<rect class="{cl}" x="{x}" y="{y}" width="{w}" height="24"><title>{n}：{st} {c[st]} 处</title></rect>'); x+=w
        o.append(f'<text x="{x+10}" y="{y+17}">{c["检出"]}/{N}（{c["检出"]/N:.0%}）</text>')
    lg=''.join(f'<rect class="{c}" x="{x}" y="30" width="12" height="12"/><text class="q" x="{x+18}" y="41">{t}</text>' for x,c,t in((130,'hit','检出'),(200,'light','发现了但标成轻微'),(350,'miss','没有发现')))
    h=66+36*len(L)
    return f'<figure><figcaption>图和实验设置最容易漏：25 处只检出 8 处</figcaption><div class="scroll"><svg viewBox="0 0 720 {h}" role="img" aria-label="各错误类型的检出情况"><text class="q" x="0" y="14">留出集 99 处真实错误，单位：处；按检出率从低到高排列</text>{lg}{"".join(o)}</svg></div></figure>'
out=[]; toc=[]; B=[b for b in re.split(r'\n\s*\n',md) if b.strip()]
for b in B:
    b=b.strip('\n'); L=b.split('\n')
    if (m:=re.match(r'(#{2,3}) (.+)',b)):
        n=len(m[1]); i=f's{len(toc)+1}'
        if n==2: out.append(('</section>' if toc else '')+f'<section id="{i}">'); toc.append((i,m[2]))
        out.append(f'<h{n}>{inl(m[2])}</h{n}>')
    elif L[0].startswith('|'):
        R=[[c.strip() for c in re.split(r'(?<!\\)\|',l.strip()[1:-1] if l.strip().endswith('|') else l.strip()[1:])] for l in L]; al=['n' if c.endswith(':') else '' for c in R[1]]
        cell=lambda t,c,a:f'<{t}{" class=n" if a else ""}>{inl(c)}</{t}>'
        out.append('<div class="scroll"><table><thead><tr>'+''.join(cell('th',c,a) for c,a in zip(R[0],al))+'</tr></thead><tbody>'+''.join('<tr>'+''.join(cell('td',c,a) for c,a in zip(r,al))+'</tr>' for r in R[2:])+'</tbody></table></div>')
    elif L[0].startswith('- '): out.append('<ul>'+''.join(f'<li>{inl(l[2:])}</li>' for l in L)+'</ul>')
    elif re.match(r'1\. ',L[0]): out.append('<ol>'+''.join(f'<li>{inl(re.sub(r"^[0-9]+[.] ","",l))}</li>' for l in L)+'</ol>')
    elif b=='<!-- chart -->': out.append(chart())
    elif (m:=re.fullmatch(r'<!-- code (\d+) -->',b)): out.append(f'<pre class="scroll"><code>{E(code[int(m[1])])}</code></pre>')
    else: out.append(f'<p>{inl(b)}</p>')
G={'dev':'开发集','test':'留出集','fake_refs':'自造假引用','planted':'植入错误'}
if PLAIN: out.append('</section>')
else:
    data=[[G[r['题组']],r['错误编号'],r['细分'] or r['错误类型'],r['错误类型'],r['位置'],r['错误描述'],r['能否从PDF判断'],r['直接问模型'],r['0.3.0'],r['最终版'],r['漏检原因']] for r in rows]; assert len(data)==279
    i='browse'; toc.append((i,'全部错误清单'))
    types=list(dict.fromkeys(d[3] for d in data))
    out.append(f'''</section><section id="browse"><h2>全部错误清单</h2><p>五组题里已标注的 279 处错误，可以筛选和搜索。开发集没有测直接问模型和最终版，对应格是空白。位置开头的数字是页码。</p>
<div class="bar"><label>题组<select id="f0"><option value="">全部</option>{''.join(f'<option>{g}</option>' for g in G.values())}</select></label><label>错误类型<select id="f1"><option value="">全部</option>{''.join(f'<option>{t}</option>' for t in types)}</select></label><label>最终版结果<select id="f2"><option value="">全部</option><option>检出</option><option>标轻</option><option>未发现</option></select></label><label>搜索<input id="f3" type="search" placeholder="编号或关键词"></label><span id="cnt" aria-live="polite"></span></div>
<div class="scroll tall"><table id="tb"><thead><tr><th>编号</th><th>题组</th><th>类型</th><th class="d">错误描述</th><th>PDF 可判断</th><th>直接问</th><th>0.3.0</th><th>最终版</th><th>漏检原因</th></tr></thead><tbody></tbody></table></div></section>''')
CSS='''
:root{--bg:#fff;--fg:#1c2024;--q:#5d6670;--line:#dfe3e7;--soft:#f5f7f8;--acc:#1f63b5;--hit:#b9bfc5;--light:#a3c4ea;--bad:#a63232}
@media(prefers-color-scheme:dark){:root{--bg:#15181b;--fg:#e4e7ea;--q:#9aa4ae;--line:#30363c;--soft:#1d2125;--acc:#6fa8ea;--hit:#5a636c;--light:#36577f;--bad:#ee9090}}
*{box-sizing:border-box}html{scroll-behavior:smooth;scroll-padding-top:16px}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.75 -apple-system,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans CJK SC",sans-serif}
.wrap{display:grid;grid-template-columns:220px minmax(0,860px);gap:56px;max-width:1200px;margin:0 auto;padding:40px 24px 96px}
nav{position:sticky;top:32px;align-self:start;font-size:14px;line-height:1.5}nav a{display:block;padding:6px 0 6px 12px;border-left:2px solid var(--line);color:var(--q);text-decoration:none}nav a:hover,nav a:focus-visible{color:var(--acc);border-color:var(--acc)}
h1{font-size:30px;line-height:1.3;margin:0 0 4px;text-wrap:balance}h2{font-size:23px;line-height:1.4;margin:56px 0 12px;padding-top:20px;border-top:1px solid var(--line)}h3{font-size:17px;margin:32px 0 8px}header p{color:var(--q);margin:0}p,ul,ol{margin:12px 0;max-width:44em}ul,ol{padding-left:1.4em}li{margin:6px 0}a{color:var(--acc)}
code{font:.88em ui-monospace,Menlo,Consolas,monospace;background:var(--soft);padding:1px 5px;border-radius:4px;overflow-wrap:anywhere}
pre{background:var(--soft);padding:12px 14px;border-radius:6px;line-height:1.6;font-size:14.5px}pre code{padding:0;overflow-wrap:normal}td:first-child code{white-space:nowrap}
.scroll{overflow-x:auto;margin:16px 0}.tall{max-height:70vh;overflow:auto;border:1px solid var(--line);border-radius:6px}
table{border-collapse:collapse;width:100%;font-size:14.5px;line-height:1.6;font-variant-numeric:tabular-nums}th,td{text-align:left;vertical-align:top;padding:8px 12px;border-bottom:1px solid var(--line)}th{font-weight:600;background:var(--soft);white-space:nowrap}.n{text-align:right;white-space:nowrap}
.tall th{position:sticky;top:0;z-index:1}#tb{font-size:13px;min-width:820px}#tb th,#tb td{padding:7px 8px}#tb td:not(.d){white-space:nowrap}#tb .d{min-width:250px}#tb small{color:var(--q);display:block}.bad{color:var(--bad)}.ok{color:var(--q)}
figure{margin:20px 0}figcaption{font-weight:600}svg{width:100%;min-width:560px;font-size:13px;fill:var(--fg)}svg .q{fill:var(--q)}.hit{fill:var(--hit)}.light{fill:var(--light)}.miss{fill:var(--acc)}
.bar{display:flex;flex-wrap:wrap;gap:12px;align-items:end;font-size:14px}.bar label{display:grid;gap:2px;color:var(--q)}select,input{font:inherit;color:var(--fg);background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:6px 8px}select:focus-visible,input:focus-visible{outline:2px solid var(--acc)}#cnt{padding:7px 0;color:var(--q)}
@media(max-width:900px){.wrap{display:block;padding:24px 16px 64px}nav{position:static;margin:0 0 28px;columns:2}h1{font-size:25px}}
@media print{nav,.bar,#browse{display:none}.wrap{display:block;padding:0;max-width:none}body{font-size:11pt}h2{break-after:avoid}tr,figure{break-inside:avoid}}
'''
JS='''const D=JSON.parse(document.getElementById('data').textContent),q=i=>document.getElementById(i),b=document.querySelector('#tb tbody');
function td(t,c,s){const e=document.createElement('td');e.textContent=t;if(c)e.className=c;if(s){const m=document.createElement('small');m.textContent=s;e.append(m)}return e}
function draw(){const g=q('f0').value,t=q('f1').value,r=q('f2').value,k=q('f3').value.trim().toLowerCase();b.textContent='';let n=0;for(const d of D){if(g&&d[0]!==g||t&&d[3]!==t||r&&d[9]!==r||k&&!d.join(' ').toLowerCase().includes(k))continue;n++;const R=document.createElement('tr'),v=x=>td(x,x==='检出'?'ok':x?'bad':'');R.append(td(d[1]),td(d[0]),td(d[2]),td(d[5],'d',d[4]&&'位置：'+d[4]),td(d[6]),v(d[7]),v(d[8]),v(d[9]),td(d[10]));b.append(R)}q('cnt').textContent=n+' 处'+(n?'':'，没有符合条件的错误')}
for(const i of['f0','f1','f2','f3'])q(i).addEventListener('input',draw);draw();'''
tail='' if PLAIN else f'<script type="application/json" id="data">{json.dumps(data,ensure_ascii=False).replace("<",chr(92)+"u003c")}</script><script>{JS}</script>'
page=f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{T}</title><style>{CSS}</style></head><body><div class="wrap"><nav aria-label="目录">{"".join(f"<a href=#{i}>{E(t)}</a>" for i,t in toc)}</nav><main><header><h1>{T}</h1><p>2026-12-27</p></header>{"".join(out)}</main></div>{tail}</body></html>'
open(sys.argv[3],'w').write(page); print(len(page),toc)
