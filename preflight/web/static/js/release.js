import { DEPTH, api, h, topbar, when, render } from './lib.js';

export async function release(pid) {
  const D = await api('/papers/' + pid), p = D.paper, v = D.versions[D.versions.length - 1], ok = p.status.key === 'pass';
  if (!D.report) throw new Error('这一版还没有审核完');
  const L = await api(`/papers/${pid}/log`), W = D.findings.filter(f => f.waive), E = D.findings.filter(f => f.explain && !f.waive), C = D.checks.filter(c => c.waive), tr = (a, ...b) => h('tr', h('th', a), h('td', b));
  document.title = '放行单 ' + p.title;
  render(topbar('papers'), h('main.page', h('div.row.noprint', { style: 'max-width:800px;margin:0 auto 1rem' }, h('a.btn.quiet.sm', { href: '#/papers/' + pid }, '← 回到论文'), h('span.grow'), h('button.btn.pri.sm', { onclick: () => print() }, '打印 / 存为 PDF')),
    h('article.sheet', h('div.stamp' + (ok ? '' : '.no'), ok ? '可以投稿' : '尚未放行'), h('p.sub', '投稿前审核放行单'), h('h1', { style: 'margin:.3rem 0 1.2rem;padding-right:9rem' }, p.title),
      h('table', tr('版本', `v${v.n}，${v.filename}`), tr('文件 SHA-256', h('span.mono', D.report.pdf)), tr('投稿去向', p.venue || '未填写', p.deadline ? `（${p.deadline} 截止）` : ''), tr('审核完成', D.report.created.slice(0, 16)), tr('AI 审读', D.report.llm ? (D.llm || D.report.llm) + (DEPTH[v.depth] ? `，${DEPTH[v.depth]}` : '') : '未使用'), tr('AI 参与环节', D.checklist.ai_picked.join('、') || '未填写', D.checklist.ai_note && h('div.sub', D.checklist.ai_note))),
      h('div.signs', [['第一作者', D.sign_author], ['导师 / 通讯作者', D.sign_advisor]].map(([r, s]) => h('div', h('div.sub.small', r), s ? [s.image && h('img', { src: s.image, alt: '' }), h('b', s.actor), h('div.sub.small', when(s.ts))] : h('span.sub', '未签名')))),
      h('h2', '导师放行的严重问题'), W.length || C.length ? h('table', W.map(f => tr(f.severity_zh, h('b', f.title), h('div', '作者：' + f.explain.text), h('div', `${f.waive.actor}：${f.waive.text}`))), C.map(c => tr('没有查全', h('b', c.name), h('div.sub', c.note), h('div', `${c.waive.actor}：${c.waive.text}`)))) : h('p.sub', '无'),
      E.length ? [h('h2', '作者已说明的问题'), h('table', E.map(f => tr(f.severity_zh, f.title, h('div.sub', f.explain.text))))] : null,
      h('h2', '自查清单'), h('table', D.checklist.items.map(i => { const a = D.checklist.answers[i.id] || {}; return h('tr', h('td', i.text, a.note && h('div.sub', a.note)), h('td', { style: 'width:4.5em' }, { yes: '是', no: '否', na: '不适用' }[a.value] || '未填')); })),
      h('h2', '适用范围'), h('p.small', '本次只审核了论文 PDF。原始数据、代码和日志由一作在清单中确认，系统没有核对。放行表示流程完成、问题都有说明，不证明论文没有错误。PDF 只要改动一个字节，本单即失效。'),
      h('p.faint.mono', { style: 'margin-top:1rem' }, `报告 ${D.report.sha.slice(0, 16)}　台账 ${L.head.slice(0, 16)}（${L.events.length} 条${L.problems.length ? '，记录不完整' : ''}）`))));
}
