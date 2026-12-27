import { makeChat } from './chat.js';
import { DEPTH, S, api, busy, depthPick, dropzone, due, h, modal, statusEl, toast, when, render, set } from './lib.js';

const NEED = ['MEDIUM', 'HIGH', 'BLOCKER'], need = f => NEED.includes(f.severity);
const SEV = { BLOCKER: 0, HIGH: 1, MEDIUM: 2 };
const ITEMS = [['numbers', '摘要与结论的数字'], ['tables', '结果表'], ['calc', '百分比与提升幅度'], ['setup', '实验设置'], ['figures', '图与图注'], ['formulas', '公式与算法'], ['design', '实验设计与结论'], ['stats', '统计检验'], ['text', '残留文字与单位'], ['machine', '复核程序发现']];
const KINDS = ['已改正，会上传新版', '内容没有错，原因是', '系统误报，原因是'];

export async function review(pid, tab) {
  let D, sel = null, cat = '', onlyOpen = false, zoom = 1, timer, dead = false, mode = 'side', openSteps = false;
  const drafts = new Map(), pdfBox = h('div.pdf', { tabIndex: 0, 'aria-label': '论文页面' }), side = h('aside.side'), head = h('header.rv-h');
  const body = h('div.rv-b', { 'data-m': mode }, h('div.pdf-w', pdfBox, h('div.zoom', h('button.btn.quiet.sm', { title: '缩小', onclick: () => setZoom(zoom / 1.2) }, '−'), h('button.btn.quiet.sm', { title: '适合宽度', onclick: () => setZoom(1) }, '适合宽度'), h('button.btn.quiet.sm', { title: '放大', onclick: () => setZoom(zoom * 1.2) }, '＋'))), side);
  render(h('div.rv', head, body));
  const setZoom = z => { zoom = Math.min(3, Math.max(.5, z)); const r = pdfBox.scrollTop / (pdfBox.scrollHeight || 1); inner.style.width = zoom === 1 ? '' : 100 * zoom + '%'; inner.style.maxWidth = zoom === 1 ? '1000px' : 'none'; pdfBox.scrollTop = r * pdfBox.scrollHeight; };
  let inner = h('div.pdf-in');
  const isA = () => D.role === 'author', isB = () => D.role === 'advisor', V = () => D.versions[D.versions.length - 1];
  const F = () => D.findings || D.live || [];
  const curPage = () => { const y = pdfBox.scrollTop + pdfBox.clientHeight * .4; let n = 1; pdfBox.querySelectorAll('.pg').forEach((p, i) => { if (p.offsetTop <= y) n = i + 1; }); return n; };
  const chat = makeChat(pid, { data: () => D, page: curPage, goPage: n => { const p = pdfBox.querySelector('#pg' + n); if (!p) return; if (matchMedia('(max-width:900px)').matches) { mode = 'pdf'; body.dataset.m = mode; drawHead(); } pdfBox.scrollTo({ top: p.offsetTop - 12, behavior: 'smooth' }); p.classList.add('flash'); setTimeout(() => p.classList.remove('flash'), 1400); }, goIssue: fp => { if (D.findings?.some(f => f.fingerprint === fp)) go('issues', fp)(); else toast('这个问题在当前版本里已经不存在'); } });
  const act = async (op, b) => { D = await api(`/papers/${pid}/${op}`, { ...b, report: D.report.sha }); draw(); };

  // ---------------------------------------------------------- PDF 页面与高亮
  function drawPdf() {
    inner = h('div.pdf-in', { style: 'max-width:1000px' }, D.progress.pages.map(([w, ht], i) => h('div.pg', { id: 'pg' + (i + 1), style: `aspect-ratio:${w}/${ht}` }, h('img', { src: `/api/papers/${pid}/v${V().n}/p${i + 1}.jpg`, loading: 'lazy', alt: `第 ${i + 1} 页` }), h('span', `${i + 1} / ${D.progress.pages.length}`))));
    pdfBox.replaceChildren(D.progress.pages.length ? inner : h('div.empty', '正在生成页面图…')); marks();
  }
  function marks() {
    pdfBox.querySelectorAll('.hl').forEach(e => e.remove());
    for (const f of [...F()].reverse()) {
      if (!need(f) && f.fingerprint !== sel) continue;
      for (const l of f.locate) for (const [x0, y0, x1, y1] of l.rects) pdfBox.querySelector('#pg' + l.page)?.append(h('div.hl.' + f.severity + (l.role === 'fig' ? '.fig' : '') + (f.fingerprint === sel ? '.sel' : ''),
        { title: f.title, onclick: () => { mode = 'side'; body.dataset.m = mode; tab = 'issues'; cat = ''; onlyOpen = false; pick(f.fingerprint, false); }, style: `left:${x0 * 100}%;top:${y0 * 100}%;width:${(x1 - x0) * 100}%;height:${(y1 - y0) * 100}%` }));
    }
  }
  function pick(fp, scroll = true) {
    sel = fp; marks(); drawSide();
    side.querySelector(`[data-fp="${fp}"]`)?.scrollIntoView({ block: 'nearest' });
    const f = F().find(x => x.fingerprint === fp), l = f?.locate[0];
    if (scroll && l) goto(l);
  }
  function goto(l) { const p = pdfBox.querySelector('#pg' + l.page); if (p) pdfBox.scrollTo({ top: p.offsetTop + l.rects[0][1] * p.offsetHeight - pdfBox.clientHeight * .25, behavior: 'smooth' }); }

  // ---------------------------------------------------------- 顶部
  function drawHead() {
    const p = D.paper; document.title = p.title + ' - 投稿前审核';
    set(head, h('a.btn.quiet.sm', { href: '#/', 'aria-label': '回到论文列表' }, '← 论文'), h('div.grow', h('h1', { title: p.title }, p.title), h('div.meta', { style: 'margin:0' }, p.venue && h('span', p.venue), p.deadline && h('span', due(p.deadline)), h('span', '一作 ' + p.author), h('span', '导师 ' + p.advisor))),
      h('div.seg.mtabs', ['side', 'pdf'].map(m => h('button', { class: body.dataset.m === m ? 'on na' : '', onclick: () => { body.dataset.m = m; drawHead(); } }, m === 'pdf' ? '原文' : '审核'))), statusEl(p.status),
      h('a.btn.sm.wide', { href: `/api/papers/${pid}/v${V().n}.pdf`, title: `v${V().n}：${V().filename}` }, '下载 v' + V().n),
      D.role !== 'viewer' && h('button.btn.sm.wide', { onclick: info }, '论文信息'),
      isA() && p.status.key !== 'running' && h('button.btn.sm', { onclick: newVersion }, '上传新版'),
      p.status.key === 'pass' && h('a.btn.pri.sm', { href: `#/papers/${pid}/release` }, '放行单'));
  }
  function info() {
    const p = D.paper, t = h('input', { type: 'text', value: p.title }), v = h('input', { type: 'text', value: p.venue || '' }), d = h('input', { type: 'date', value: p.deadline || '' });
    modal('论文信息', h('div.col', h('label.f', h('span', '题目'), t), h('div.two', h('label.f', h('span', '目标会议 / 期刊'), v), h('label.f', h('span', '截止日期'), d)), h('div', h('button.linkbtn', { type: 'button', onclick: async () => { await api(`/papers/${pid}/meta`, { archived: !p.archived }); location.hash = '#/'; document.querySelector('dialog')?.close(); } }, p.archived ? '从归档中恢复' : '归档这篇论文（不再显示在列表里，记录保留）'))),
      close => h('button.btn.pri', { type: 'button', onclick: e => busy(e.target, async () => { await api(`/papers/${pid}/meta`, { title: t.value, venue: v.value, deadline: d.value }); close(); await load(); }) }, '保存'));
  }
  function newVersion() {
    let file; const dp = S.boot.depth && !D.paper.private && depthPick(), note = h('textarea', { placeholder: '例如：改正了表 2 的平均值，替换了 3 条查不到的引用' });
    modal('上传新版', h('div.col', dropzone(f => { file = f; }), h('label.f', h('span', '改了什么（给导师看）'), note), dp, h('p.sub.small', '上传后会重新审核。清单会保留，同一处问题可以沿用写过的说明，但签名需要重签。')), close => h('button.btn.pri', { type: 'button', onclick: e => busy(e.target, async () => {
      if (!file) throw new Error('请先选择文件'); const d = new FormData(); d.append('file', file); d.append('note', note.value); if (dp) d.append('depth', dp.querySelector(':checked').value); await api(`/papers/${pid}/versions`, d); close(); sel = null; await load();
    }) }, '上传并审核'));
  }

  const shallow = () => S.boot.depth && !D.paper.private && V().state === 'done' && V().depth !== 'deep';
  function deepen() {
    modal('再做一次深度审查', h('div.col', h('p', '用同一份 PDF 重新审一遍，约 10–20 分钟，会记为新的一版。'), h('p.sub.small', '清单会保留，同一处问题可以沿用写过的说明；如果已经签名，需要重签。')), close => h('button.btn.pri', { type: 'button', onclick: e => busy(e.target, async () => { await api(`/papers/${pid}/deepen`, {}); close(); sel = null; await load(); }) }, '开始深度审查'));
  }
  const depthNote = () => shallow() && D.paper.status.key !== 'pass' ? h('div.note.row', { style: 'margin-bottom:.8rem' }, h('span.grow', V().depth ? '这一版只做了快速检查。投稿前建议再做一次深度审查，通常能多找出一些问题。' : '这一版是用旧版系统审的。投稿前建议用深度审查重审一次。'), isA() && h('button.btn.sm', { onclick: deepen }, '深度审查')) : null;

  // ---------------------------------------------------------- 右侧
  function drawSide() {
    const keep = side.querySelector('.pane')?.scrollTop, same = side.dataset.tab === tab, fo = side.contains(document.activeElement) && document.activeElement.dataset.k, at = fo && document.activeElement.selectionStart;
    if (!D.report) { set(side, waiting()); return; }
    const T = [['issues', '问题', D.findings.filter(need).length, D.todo.explain.length], D.chat && ['chat', '问 AI'], ['list', '自查清单', null, D.checklist.problems.length], ['sign', '确认与签名'], ['scope', '检查范围']].filter(Boolean);
    if (!T.some(t => t[0] === tab)) tab = isB() && D.paper.status.key === 'advisor' ? 'sign' : 'issues';
    const c = D.paper.status;
    const tabs = h('div.tabs', { role: 'tablist' }, T.map(([k, zh, n, left]) => h('button', { role: 'tab', 'aria-selected': String(tab === k), onclick: () => { tab = k; drawSide(); if (k === 'chat') chat.open(); } }, zh,
      k === 'issues' ? h('i' + (left ? '.dot' : '.done'), String(n)) : k === 'list' ? h('i' + (left ? '.dot' : '.done'), `${c.answered}/${c.items}`) : null)));
    if (tab === 'chat') { if (side.lastChild === chat.el) side.firstChild.replaceWith(tabs); else { set(side, tabs, chat.el); if (!same) chat.open(); } side.dataset.tab = tab; return; }
    set(side, tabs, h('div.pane', { role: 'tabpanel' }, { issues, list, sign, scope }[tab]()), nextBar());
    side.dataset.tab = tab; const p = side.querySelector('.pane'); if (same && keep) p.scrollTop = keep; const fe = fo && side.querySelector(`[data-k="${fo}"]`); if (fe) { fe.focus({ preventScroll: true }); fe.setSelectionRange(at, at); } if (tab === 'sign') side.querySelector('canvas') && initPad(side.querySelector('canvas'));
  }
  const go = (t, f) => () => { tab = t; if (f) { onlyOpen = false; cat = ''; pick(f); } else drawSide(); };
  function nextBar() {
    const t = D.todo, k = D.paper.status.key; let m, b;
    if (D.paper.status.stale) m = '检查清单或规则更新过，这一版要重新审核才能签名。清单会保留，说明可以一键沿用。' + (isA() ? '' : `请 ${D.paper.author} 操作。`), b = isA() && h('button.btn.pri', { onclick: e => busy(e.target, async () => { await api(`/papers/${pid}/retry`, {}); sel = null; await load(); }) }, '重新审核');
    else if (k === 'pass') m = '两人都已签名，这一版可以投稿。', b = h('a.btn.pri', { href: `#/papers/${pid}/release` }, '查看放行单');
    else if (isA()) {
      if (t.explain.length) m = `还有 ${t.explain.length} 个问题没有处理`, b = h('button.btn.pri', { onclick: go('issues', t.explain[0]) }, '处理下一个');
      else if (t.checklist.length) m = '问题都处理了，接着完成自查清单', b = tab !== 'list' && h('button.btn.pri', { onclick: go('list') }, '去填清单');
      else if (k === 'advisor') m = `已签名，等 ${D.paper.advisor} 确认`;
      else m = k === 'returned' ? '导师退回了这篇论文，处理后重新签名提交' : '都填好了，可以签名提交给导师', b = tab !== 'sign' && h('button.btn.pri', { onclick: go('sign') }, '去签名');
    } else if (isB()) {
      if (k !== 'advisor') m = k === 'returned' ? `已退回，等 ${D.paper.author} 修改` : `${D.paper.author} 还在处理，签名提交后会轮到你`;
      else { const n = t.waive.length + t.checks.length; m = n ? `有 ${n} 项需要你确认` : '没有待确认的问题，可以签名'; b = n && t.waive.length ? h('button.btn.pri', { onclick: go('issues', t.waive[0]) }, '看下一个') : n ? tab !== 'scope' && h('button.btn.pri', { onclick: go('scope') }, '去确认') : tab !== 'sign' && h('button.btn.pri', { onclick: go('sign') }, '去签名'); }
    } else m = '你可以查看，但不能修改这篇论文';
    return h('div.next', h('p', m), b);
  }
  function waiting() {
    const p = D.progress, st = D.paper.status, done = p.steps.filter(s => s.state !== 'wait').length;
    if (st.key === 'failed') return h('div.wait.col', h('h2', '这一版没有审核完'), h('div.err', V().error || st.error || '未知错误'), isA() && h('div.row', h('button.btn.pri', { onclick: e => busy(e.target, async () => { await api(`/papers/${pid}/retry`, {}); await load(); }) }, '重新审核'), h('button.btn', { onclick: newVersion }, '换一个文件')));
    if (st.zh === '排队中') return h('div.wait', h('h2', '正在排队'), h('p.sub', '前面还有论文在审核，轮到后会自动开始。可以关掉页面。'));
    const a = p.agent, L = D.live || [], secs = p.started ? Math.max(0, p.now - p.started) : 0, fixed = p.steps.length ? done / p.steps.length : 0, got = a ? Object.keys(a.items).length : 0;
    const pct = a ? 35 * fixed + 65 * Math.min(1, got / ITEMS.length * .7 + (D.progress.pages.length ? a.viewed / D.progress.pages.length * .3 : 0)) : 100 * fixed, all = done === p.steps.length;
    return h('div.pane.live', h('div.live-h', h('h2.grow', '正在审核'), h('span.sub.num', `${Math.floor(secs / 60)}:${String(Math.floor(secs % 60)).padStart(2, '0')}`)), h('div.bar', h('i', { style: `width:${Math.max(2, pct)}%` })),
      h('p.sub.small', `${V().depth === 'deep' ? '深度审查，一般 10–20 分钟' : V().depth === 'quick' ? '快速检查，一般 5–10 分钟' : '一般几分钟'}。可以先翻看论文，也可以关掉页面，结果会保留。`),
      h('details.stage' + (all ? '.ok' : '.now'), { open: openSteps, ontoggle: e => { openSteps = e.target.open; } }, h('summary', h('b', '程序检查'), h('span.sub.small', all ? `${p.steps.length} 项已完成` : `${done}/${p.steps.length}　正在${(p.steps.find(s => s.state === 'wait') || {}).name || '收尾'}`)), p.steps.map(s => s.state === 'skipped' ? h('div.tick', h('i.todo', '–'), h('div.faint', s.name, h('span', '　没有启用'))) : tick(s.name, s.state, s.n ? `${s.n} 处` : ''))),
      a && h('section.stage' + (a.state === 'wait' ? '' : a.state === 'run' ? '.now' : '.ok'), h('div.stage-t', h('b', 'AI 通读全文'), h('span.sub.small', a.state === 'wait' ? '程序检查完成后开始' : a.act || '正在读论文')), h('div.chk', ITEMS.map(([k, zh]) => h('span' + (a.items[k] ? '.on' : ''), zh)))),
      h('div.group', L.length ? `已发现 ${L.length} 处` : '还没有发现问题', L.length ? h('span.faint.small', { style: 'font-weight:400' }, '审核完成后再处理，结果可能还会调整') : null), [...L].sort((x, y) => SEV[x.severity] - SEV[y.severity]).map(liveIssue));
  }
  function liveIssue(f) {
    const on = sel === f.fingerprint;
    return h('article.iss' + (on ? '.sel' : ''), { 'data-fp': f.fingerprint }, h('button.iss-h', { 'aria-expanded': String(on), onclick: () => on ? (sel = null, marks(), drawSide()) : pick(f.fingerprint) }, h('span.sv.' + f.severity, f.severity_zh), h('b', f.title), h('em', f.locate[0] ? 'p.' + f.locate[0].page : f.location.replace(/\s*\(p.*$/, '').slice(0, 14))), on && h('div.iss-b', evidence(f.evidence)));
  }
  const tick = (name, st, note, extra) => h('div.tick', h('i.' + ({ ok: 'ok', partial: 'part', skipped: 'off', error: 'off', none: 'todo' }[st] || 'todo'), { ok: '✓', partial: '△', skipped: '✕', error: '✕', none: '–' }[st] || '○'), h('div', name, note && h('span.sub', '　' + note), extra));

  function issues() {
    const all = D.findings.filter(need), minor = D.findings.filter(f => !need(f)), cats = [...new Set(all.map(f => f.category))], open = f => !f.explain || (isB() && ['HIGH', 'BLOCKER'].includes(f.severity) && !f.waive);
    if (cat && !cats.includes(cat)) cat = '';
    const L = all.filter(f => (!cat || f.category === cat) && (!onlyOpen || open(f) || f.fingerprint === sel)), d = D.diff;
    return [D.paper.status.returned && h('div.note.warn', { style: 'margin-bottom:.8rem;white-space:pre-wrap' }, h('b', `${D.paper.status.returned.actor} 退回：`), D.paper.status.returned.text), depthNote(),
      d && h('details.note', { style: 'margin-bottom:.8rem' }, h('summary', { style: 'cursor:pointer' }, `和 v${d.from} 相比：${d.resolved.length} 个不再出现，${d.new} 个新增，${d.still} 个还在`), d.resolved.map(f => h('div', { style: 'margin-top:.3rem' }, h('span.sv.' + f.severity, f.severity_zh), ' ', h('s', f.title)))),
      reuse(all),
      all.length ? h('div.chips', h('button.chip' + (!cat ? '.on' : ''), { onclick: () => { cat = ''; drawSide(); } }, `全部 ${all.length}`), cats.map(c => h('button.chip' + (cat === c ? '.on' : ''), { onclick: () => { cat = c; drawSide(); } }, `${{ citation: '参考文献', randomness: '曲线', numeric: '表格数字', figure: '图片', text: '正文', logic: '前后一致' }[c] || D.categories[c]} ${all.filter(f => f.category === c).length}`)), h('label.check.small', { style: 'margin-left:auto;align-items:center' }, h('input', { type: 'checkbox', style: 'margin:0', checked: onlyOpen, onchange: e => { onlyOpen = e.target.checked; drawSide(); } }), '只看未处理'))
        : h('div.note.ok', '没有发现需要处理的问题。这不等于没有问题：系统查不到的部分写在“检查范围”里。'),
      all.length && !L.length ? h('p.sub', { style: 'margin-top:1rem' }, '这里的问题都处理完了。') : null, L.map(issue),
      minor.length ? h('details', { open: minor.some(f => f.fingerprint === sel) }, h('summary.group', { style: 'cursor:pointer' }, `另有 ${minor.length} 条提示，不用写说明`), minor.map(issue)) : null];
  }
  function reuse(all) {
    const L = isA() ? all.filter(f => !f.explain && f.earlier && !drafts.get(f.fingerprint)?.touched) : [];
    return L.length ? h('div.note', { style: 'margin-bottom:.8rem' }, h('div.row', h('span.grow', `有 ${L.length} 个问题和上次审核的是同一处，你上次写的说明还在。`), h('button.btn.sm', { onclick: e => busy(e.target, async () => {
      for (const f of L) { await api(`/papers/${pid}/explain`, { fingerprint: f.fingerprint, text: f.earlier, report: D.report.sha }); drafts.delete(f.fingerprint); }
      await load(); toast(`沿用了 ${L.length} 条说明`);
    }) }, '全部沿用'))) : null;
  }
  function evidence(t) {
    const m = t.match(/^([\s\S]*?)\nAI 复核：(成立|可能是误报|无法判断)。([\s\S]*)$/);
    return m ? [quoted(m[1]), h('div.rev', h('b.' + { 成立: 'y', 可能是误报: 'n', 无法判断: 'u' }[m[2]], 'AI 复核：' + m[2]), h('p', m[3]))] : quoted(t);
  }
  function quoted(t) { return h('div.ev', t.split(/([「“][^」”\n]{6,}[」”])/).map((s, i) => i % 2 ? h('q', s) : s)); }
  function issue(f) {
    const fp = f.fingerprint, on = sel === fp, bySup = ['HIGH', 'BLOCKER'].includes(f.severity);
    const pages = [...new Set(f.locate.map(l => l.page))];
    const el = h('article.iss' + (on ? '.sel' : '') + (f.explain && (!bySup || f.waive || isA()) ? '.done' : ''), { 'data-fp': fp },
      h('button.iss-h', { 'aria-expanded': String(on), onclick: () => on ? (sel = null, marks(), drawSide()) : pick(fp) }, h('span.sv.' + f.severity, f.severity_zh), h('b', f.title), h('em', f.waive ? '已放行' : f.explain ? '已说明' : f.is_new ? '新增' : pages.length ? 'p.' + pages[0] : f.location.replace(/\s*\(p.*$/, '').slice(0, 14))));
    if (!on) return el;
    const B = h('div.iss-b', f.locate.length > 1 && h('div.chips', f.locate.map((l, i) => h('button.chip', { onclick: () => goto(l) }, `第 ${l.page} 页`))), !f.locate.length && h('p.sub.small', '位置：' + (f.location || '全文') + '（无法在页面上精确标出）'), evidence(f.evidence),
      f.benign && h('p.kv', h('b', '可能没有问题的情况'), f.benign), f.action && h('p.kv', h('b', '建议'), f.action));
    if (D.role !== 'viewer') B.append(h('div.iss-f', D.chat && h('button.btn.sm.ask', { onclick: () => { side.dataset.tab = tab = 'chat'; drawSide(); chat.open(f); } }, '问 AI'), f.reported ? h('span.faint.small', '已反馈误报') : h('button.btn.quiet.sm', { onclick: () => report(f) }, '反馈误报')));
    if (f.explain) B.append(h('div.said', h('small', `${f.explain.actor}，${when(f.explain.ts)}`), f.explain.text));
    if (f.waive) B.append(h('div.said', h('small', `${f.waive.actor} 放行，${when(f.waive.ts)}`), f.waive.text));
    if (isA() && need(f)) B.append(explainForm(f));
    if (isB() && bySup && !f.waive) B.append(f.explain ? waiveForm(fp, '核对过什么、为什么可以放行') : h('p.sub.small', '一作还没有写说明，暂时不能放行。'));
    el.append(B); return el;
  }
  const fill = (d, t) => { const m = KINDS.findIndex(k => t.startsWith(k)); if (m >= 0) d.k = m; d.t = m >= 0 ? t.slice(KINDS[m].length).replace(/^：/, '') : t; };
  function explainForm(f) {
    const fp = f.fingerprint, d = drafts.get(fp) || { k: 0, t: '', open: !f.explain }; if (!drafts.has(fp) && f.earlier) fill(d, f.earlier); drafts.set(fp, d);
    if (!d.open) return h('div', h('button.btn.sm', { onclick: () => { d.open = true; fill(d, f.explain.text); drawSide(); } }, '修改说明'));
    const ta = h('textarea', { value: d.t, placeholder: ['改了哪里、改成什么', '核对了什么数据，为什么这样是对的', '系统哪里看错了'][d.k], oninput: e => { d.t = e.target.value; d.touched = true; }, 'aria-label': '说明' });
    return h('div.col', f.earlier && h('p.sub.small', '上次审核时你对这一处写过说明，已填在下面，核对后再保存。'), f.severity === 'BLOCKER' && h('div.note.warn', '底线问题要改正后上传新版。只有确认是误报，才写明理由交给导师确认。'),
      h('div.chips', KINDS.map((k, i) => h('button.chip' + (d.k === i ? '.on' : ''), { type: 'button', onclick: () => { d.k = i; drawSide(); } }, k.replace('，原因是', '').replace('，会上传新版', '')))), ta,
      h('div.row', h('button.btn.pri.sm', { onclick: e => busy(e.target, async () => { if (d.t.trim().length < 4) throw new Error('请写几个字说明依据'); await api_explain(fp, KINDS[d.k] + '：' + d.t.trim()); }) }, '保存说明'), f.explain && h('button.btn.quiet.sm', { onclick: () => { drafts.delete(fp); drawSide(); } }, '取消')));
  }
  async function api_explain(fp, text) { drafts.delete(fp); try { await act('explain', { fingerprint: fp, text }); toast('已保存'); } catch (e) { drafts.set(fp, { k: Math.max(0, KINDS.findIndex(k => text.startsWith(k))), t: text.replace(/^[^：]*：/, ''), open: true }); throw e; } }
  function waiveForm(fp, ph) {
    const d = drafts.get('w' + fp) || { t: '' }; drafts.set('w' + fp, d);
    return h('div.col', h('textarea', { value: d.t, placeholder: ph, 'aria-label': '放行理由', oninput: e => { d.t = e.target.value; } }), h('div', h('button.btn.pri.sm', { onclick: e => busy(e.target, async () => { if (d.t.trim().length < 4) throw new Error('请写明放行理由'); await act('waive', { fingerprint: fp, text: d.t.trim() }); drafts.delete('w' + fp); toast('已放行'); }) }, '确认放行')));
  }
  function report(f) {
    const t = h('textarea', { placeholder: '系统哪里判断错了（可以不填）' });
    modal('标记为误报', h('div.col', h('p.sub', '只用来改进检查规则，不代表这个问题已经处理，说明仍然要写。'), t), close => h('button.btn.pri', { type: 'button', onclick: e => busy(e.target, async () => { await act('feedback', { fingerprint: f.fingerprint, note: t.value }); close(); toast('已记录'); }) }, '提交'));
  }

  // 清单保存：先在本地生效，再按顺序发给服务器；全部存完才用服务器的结果刷新，点得再快也不会互相覆盖
  let chain = Promise.resolve(), pend = 0;
  function save(b, redraw = true) {
    const c = D.checklist; Object.assign(c.answers, b.answers || {}); if (b.ai_stages) c.ai_picked = b.ai_stages; if ('ai_note' in b) c.ai_note = b.ai_note; if (redraw) drawSide();
    pend++; chain = chain.then(() => api(`/papers/${pid}/answer`, { ...b, report: D.report.sha })).then(r => { if (!--pend && !dead) { D = r; draw(); } }, async e => { pend--; toast(e.message, true); if (!pend && !dead) await load(); });
  }
  // 输入框：停顿 0.7 秒或离开时保存；页面刷新时保留没存完的字和光标
  function field(tag, k, saved, commit, attrs) {
    let timer; const key = 'c' + k, flush = () => { clearTimeout(timer); const v = drafts.get(key); if (v == null) return; drafts.delete(key); if (v !== saved) commit(saved = v); };
    return h(tag, { ...attrs, 'data-k': k, value: drafts.get(key) ?? saved, oninput: e => { drafts.set(key, e.target.value); clearTimeout(timer); timer = setTimeout(flush, 700); }, onblur: flush });
  }

  function list() {
    const c = D.checklist, ro = !isA(), secs = [...new Set(c.items.map(i => i.section))];
    return [h('div.row', { style: 'margin-bottom:.4rem' }, h('p.sub.grow.small', ro ? `由 ${D.paper.author} 填写` : '逐项确认，自动保存。签名后再改动，需要重新签名。'), h('select', { style: 'width:auto', disabled: ro, 'aria-label': '清单级别', onchange: e => save({ tier: e.target.value }) }, Object.entries(c.tiers).map(([k, t]) => h('option', { value: k, selected: k === c.tier }, t.name)))),
      secs.map(s => [h('h3', { style: 'margin:1.2rem 0 .3rem' }, s), c.items.filter(i => i.section === s).map(i => {
        const a = c.answers[i.id] || {}, rel = D.findings.filter(f => need(f) && (i.auto || []).some(x => f.check.startsWith(x))), choose = (v, note, re) => save({ answers: { [i.id]: { value: v, note: note ?? D.checklist.answers[i.id]?.note ?? '' } } }, re);
        const ask = a.value === 'yes' ? i.evidence : a.value === 'na' ? '为什么不适用' : a.value === 'no' ? '目前的情况' : null;
        return h('div.citem', h('p', i.text), rel.length ? h('button.linkbtn', { onclick: () => { tab = 'issues'; cat = ''; pick(rel[0].fingerprint); } }, `系统在这一项发现 ${rel.length} 处，先看看`) : null,
          h('div', h('div.seg', { role: 'group' }, [['yes', '是'], ['no', '否'], ['na', '不适用']].map(([v, zh]) => h('button' + (a.value === v ? '.on.' + v : ''), { disabled: ro, 'aria-pressed': String(a.value === v), onclick: () => a.value !== v && choose(v) }, zh)))),
          ask && field('input', i.id, a.note || '', t => choose(a.value, t, false), { type: 'text', placeholder: ask + (a.value === 'no' ? '（可不填）' : ''), 'aria-label': ask, disabled: ro }), a.value === 'no' && h('p.small', { style: 'color:var(--b);margin-top:.3rem' }, '选“否”就不能放行，请先解决再改为“是”。'));
      })]),
      h('h3', { style: 'margin:1.6rem 0 .5rem' }, 'AI 参与了哪些环节'), h('div.chips', c.ai_stages.map(s => { const on = c.ai_picked.includes(s), none = '未使用 AI'; return h('button.chip' + (on ? '.on' : ''), { disabled: ro, 'aria-pressed': String(on), onclick: () => save({ ai_stages: on ? c.ai_picked.filter(x => x !== s) : s === none ? [none] : [...c.ai_picked.filter(x => x !== none), s] }) }, s); })),
      field('textarea', 'ai', c.ai_note, t => save({ ai_note: t }, false), { style: 'margin-top:.6rem', disabled: ro, placeholder: '用了哪些工具、怎么复核的', 'aria-label': 'AI 使用说明' }),
      c.problems.length ? h('details.note', { style: 'margin-top:1.2rem' }, h('summary', { style: 'cursor:pointer' }, '还差什么'), c.problems.map(p => h('div', p))) : h('div.note.ok', { style: 'margin-top:1.2rem' }, '清单已填完。')];
  }

  let pad = null;
  function initPad(c) {
    const r = c.getBoundingClientRect(), k = 2; c.width = r.width * k; c.height = r.height * k; const g = c.getContext('2d'); g.scale(k, k); g.lineWidth = 2.2; g.lineCap = g.lineJoin = 'round'; g.strokeStyle = '#1a211d'; let on = false; pad = { c, used: false, clear: () => { g.clearRect(0, 0, r.width, r.height); pad.used = false; } };
    const at = e => { const q = c.getBoundingClientRect(); return [e.clientX - q.left, e.clientY - q.top]; };
    c.onpointerdown = e => { on = true; c.setPointerCapture(e.pointerId); g.beginPath(); g.moveTo(...at(e)); }; c.onpointermove = e => { if (on) { g.lineTo(...at(e)); g.stroke(); pad.used = true; } }; c.onpointerup = () => { on = false; };
  }
  const signBox = txt => h('div.col', { style: 'margin-top:.6rem' }, h('canvas.pad', { 'aria-label': '手写签名区' }), h('div.row', h('span.sub.small.grow', `在框里手写签名（可不写），以 ${S.me.name} 的账号签署`), h('button.linkbtn', { onclick: () => pad?.clear() }, '清空')), h('p.small', txt), h('div', h('button.btn.pri', { onclick: e => busy(e.target, async () => { await act('sign', { image: pad?.used ? pad.c.toDataURL('image/png') : '' }); toast('已签名'); }) }, '签名')));
  function sign() {
    const t = D.todo, a = D.sign_author, b = D.sign_advisor, k = D.paper.status.key, all = D.findings.filter(need).length, ready = !t.explain.length && !t.checklist.length, w = t.waive.length + t.checks.length;
    const li = (n, ok, now, title, ...c) => h('li' + (ok ? '.ok' : now ? '.now' : ''), { 'data-n': n }, h('h3', title), c);
    const done = s => h('div.sub.small', `${s.actor}，${when(s.ts)}`, s.image && h('img', { src: s.image, alt: s.actor + ' 的签名', style: 'display:block;height:56px;margin-top:.3rem' }));
    const again = isA() && k === 'returned';
    return h('ol.steps',
      li(1, !t.explain.length, true, '处理系统发现的问题', h('p.sub.small', all ? `${all - t.explain.length}/${all} 已处理` : '没有需要处理的问题')),
      li(2, !t.checklist.length, !t.explain.length, '一作完成自查清单', h('p.sub.small', `${D.paper.status.answered}/${D.paper.status.items} 已填写`)),
      li(3, a && !again, ready, '一作签名', a && !again ? done(a) : isA() ? ready ? signBox('我确认：清单如实填写，说明有据可查，论文中的数据和图表真实。我对这一版 PDF 负责。') : h('p.sub.small', '前两步完成后可以签名。') : h('p.sub.small', '等待 ' + D.paper.author)),
      li(4, b, a && !again, '导师确认', b ? done(b) : isB() && k === 'advisor' ? [w ? h('p.small', `先确认 ${w} 项：${t.waive.length ? `${t.waive.length} 个严重问题` : ''}${t.waive.length && t.checks.length ? '，' : ''}${t.checks.length ? `${t.checks.length} 项没有查全的检查` : ''}。`) : signBox('我看过这一版论文、系统发现的问题和一作的说明，同意投稿。'), returnBox()] : h('p.sub.small', '等待 ' + D.paper.advisor)),
      li(5, k === 'pass', b, '放行单', k === 'pass' ? h('a', { href: `#/papers/${pid}/release` }, '查看并打印') : h('p.sub.small', '两人签名后生成，只对这一份 PDF 有效。')));
  }
  function returnBox() {
    const t = h('textarea', { placeholder: '需要作者改什么' });
    return h('details', { style: 'margin-top:1rem' }, h('summary', { style: 'cursor:pointer;color:var(--b)' }, '退回给作者修改'), h('div.col', { style: 'margin-top:.5rem' }, t, h('div', h('button.btn.warn.sm', { onclick: e => busy(e.target, async () => { await act('return', { text: t.value }); toast('已退回'); }) }, '退回'))));
  }
  function scope() {
    const log = h('div', h('button.linkbtn', { onclick: async e => { try { const r = await api(`/papers/${pid}/log`); set(log, r.problems.length ? h('div.err', r.problems.join('；')) : h('p.small.sub', `记录完整，共 ${r.events.length} 条。末条校验码 `, h('span.mono', r.head.slice(0, 16))), h('ul.tl', r.events.map(ev))); } catch (x) { toast(x.message, true); } } }, '查看全部操作记录'));
    const ev = e => h('li', h('span.sub.num', when(e.ts) + '　'), h('b', { style: 'font-weight:550' }, e.actor), ' ', { audit: '完成自动审核', answer: '填写清单 ' + e.items.join('、'), explain: '说明：' + e.target, waive: '放行：' + e.target, return: '退回', sign: '以' + e.role + '身份签名' }[e.type] || e.type, e.text && h('div.sub', e.text));
    const bad = D.checks.filter(c => c.status !== 'ok'), ok = D.checks.filter(c => c.status === 'ok');
    return [bad.length ? [h('h3', '没有执行或没有查全'), h('div', { style: 'margin:.3rem 0 1.4rem' }, bad.map(c => tick(c.name, c.status === 'skipped' && !c.required ? 'none' : c.status, c.required ? '' : '（可选项）', [h('div.sub.small', c.note), c.waive ? h('div.said', { style: 'margin-top:.4rem' }, h('small', `${c.waive.actor} 确认，${when(c.waive.ts)}`), c.waive.text) : c.required && isB() ? h('div', { style: 'margin-top:.4rem' }, waiveForm('check:' + c.check, '这一项是怎么人工核对的')) : c.required ? h('div.small', { style: 'color:var(--h)' }, '需要导师确认人工核对过') : null])))] : null,
      h('h3', '已执行'), h('div', { style: 'margin:.3rem 0 1.4rem' }, ok.map(c => tick(c.name, 'ok', c.n ? c.n + ' 处' : '', c.note && h('div.sub.small', c.note)))),
      h('h3', '系统查不到的'), h('ul.small.sub', { style: 'padding-left:1.2em;margin:.3rem 0 1.4rem' }, ['数据是不是真的做出来的：系统只看 PDF，看不到原始数据、日志和代码', '和其他论文的文字重复：请用正式查重工具', '和其他论文共用的图片', 'Western blot 条带、显微照片里的局部复制、拼接和细微重叠：这类图请用专门的图像查重工具', '参考文献内容是否真的支持文中的说法'].map(x => h('li', x))), D.llm && h('p.small.sub', { style: 'margin-bottom:1.2rem' }, `${D.llm} 通读了全文和含图页面。它报出的每一条都带原文引用，由程序核对过引文确实存在，但判断仍可能有错。`),
      h('h3', '版本'), h('ul.tl', { style: 'margin-bottom:1.4rem' }, [...D.versions].reverse().map(v => h('li', h('a', { href: `/api/papers/${pid}/v${v.n}.pdf` }, 'v' + v.n), `　${when(v.uploaded)}　${v.filename}${DEPTH[v.depth] ? '　' + DEPTH[v.depth] : ''}`, v.note && h('div.sub', v.note), h('div.faint.mono', v.sha.slice(0, 24))))), h('h3', '操作记录'), log];
  }

  // ---------------------------------------------------------- 刷新
  const draw = () => { drawHead(); marks(); drawSide(); };
  async function load() {
    const n = D && V().n, np = D?.progress.pages.length; D = await api('/papers/' + pid); if (dead) return;
    drawHead(); if (n !== V().n || np !== D.progress.pages.length) drawPdf(); else marks(); drawSide();
    clearTimeout(timer); if (D.paper.status.key === 'running') timer = setTimeout(() => load().catch(() => { timer = setTimeout(load, 5000); }), 2000);
  }
  const key = e => { if (!D?.report || /INPUT|TEXTAREA|SELECT/.test(e.target.tagName) || document.querySelector('dialog') || !'jk'.includes(e.key) || tab !== 'issues') return; const L = [...side.querySelectorAll('.pane>.iss')].map(x => x.dataset.fp), i = L.indexOf(sel); const f = L[e.key === 'j' ? Math.min(L.length - 1, i + 1) : Math.max(0, i - 1)]; f && pick(f); };
  document.addEventListener('keydown', key);
  await load();
  return () => { dead = true; chat.close(); clearTimeout(timer); document.removeEventListener('keydown', key); };
}
