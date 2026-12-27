import { S, api, busy, depthPick, dropzone, due, h, statusEl, topbar, when, render } from './lib.js';

const progress = s => {
  if (s.need == null) return h('span.sub.small', s.key === 'running' ? '审核中，完成后可以处理' : s.error || '打开查看原因');
  const tot = s.need + s.items, done = s.need - s.open + s.answered;
  return h('div', h('div.bar', h('i', { style: `width:${tot ? 100 * done / tot : 100}%` })), h('div.sub.small.num', { style: 'margin-top:.3rem' }, `问题 ${s.need - s.open}/${s.need}　清单 ${s.answered}/${s.items}`));
};
const item = p => h('a.pitem', { href: '#/papers/' + p.id }, h('div', h('h3', p.title), h('div.meta', p.venue && h('span', p.venue), p.deadline && h('span', due(p.deadline)), h('span', p.author_id === S.me.id ? '导师 ' + p.advisor : '一作 ' + p.author), h('span', `v${p.version}，${when(p.uploaded).slice(5)}`))), progress(p.status), h('div', statusEl(p.status)));

export async function papers() {
  let timer;
  const draw = async () => {
    const P = await api('/papers'), mine = p => (p.status.turn === 'author' && p.author_id === S.me.id) || (p.status.turn === 'advisor' && p.advisor_id === S.me.id);
    const live = P.filter(p => !p.archived), A = live.filter(mine), B = live.filter(p => !mine(p) && p.status.key !== 'pass'), C = live.filter(p => !mine(p) && p.status.key === 'pass'), D = P.filter(p => p.archived);
    const sec = (t, L, sub) => L.length ? [h('div.sec', h('h2', t), h('span.sub.small', sub || L.length + ' 篇')), h('div.card.plist', L.map(item))] : [];
    render(topbar('papers'), h('main.page', h('div.row', h('h1.grow', '论文'), h('a.btn.pri', { href: '#/new' }, '提交论文')),
      P.length ? [sec('轮到你处理', A), sec('进行中', B), sec('可以投稿', C), D.length ? h('details', { style: 'margin-top:2rem' }, h('summary.sub', { style: 'cursor:pointer' }, `已归档 ${D.length} 篇`), h('div.card.plist', { style: 'margin-top:.7rem' }, D.map(item))) : null]
        : h('div.card.empty', { style: 'margin-top:1.6rem' }, h('h2', S.me.role === 'advisor' ? '还没有论文交到你这里' : '还没有论文'), h('p', S.me.role === 'advisor' ? '学生提交论文并选你为导师后，会出现在这里。' : '准备投稿时，把编译好的 PDF 传上来，系统会先查一遍，再带你完成自查和签名。'), S.me.role !== 'advisor' && h('p', { style: 'margin-top:1.2rem' }, h('a.btn.pri', { href: '#/new' }, '提交论文')))));
    clearTimeout(timer); if (P.some(p => p.status.key === 'running')) timer = setTimeout(() => draw().catch(() => {}), 5000);
  };
  await draw(); return () => { clearTimeout(timer); timer = null; };
}

export async function submit() {
  const adv = (await api('/people')).filter(p => p.role === 'advisor' && p.id !== S.me.id); let file = null;
  const b = h('button.btn.pri', { type: 'submit' }, '开始审核'), dp = S.boot.depth && depthPick();
  render(topbar('papers'), h('main.page', { style: 'max-width:680px' }, h('h1', { style: 'margin-bottom:1.3rem' }, '提交论文'),
    h('form.col', { style: 'gap:1.15rem', onsubmit: e => { e.preventDefault(); busy(b, async () => {
      if (!file) throw new Error('请先选择论文 PDF');
      const d = new FormData(e.target); d.append('file', file); const r = await api('/papers', d); location.hash = '#/papers/' + r.id;
    }); } },
      dropzone(f => { file = f; }),
      h('label.f', h('span', '论文题目'), h('input', { type: 'text', name: 'title' }), h('small', '可以不填，系统会从 PDF 里读取')),
      h('div.two', h('label.f', h('span', '目标会议 / 期刊'), h('input', { type: 'text', name: 'venue', placeholder: '例如 ACL 2027' })), h('label.f', h('span', '截止日期'), h('input', { type: 'date', name: 'deadline' }))),
      h('label.f', h('span', '由谁确认放行'), adv.length ? h('select', { name: 'advisor_id', required: true }, adv.length > 1 && h('option', { value: '' }, '请选择导师'), adv.map(a => h('option', { value: a.id }, a.name))) : h('div.note.warn', '系统里还没有其他导师账号，请管理员先邀请导师加入。')),
      h('div.note', '核对参考文献时，会把文献题名和作者发给 Crossref、DBLP、arXiv 等公开数据库。', S.boot.llm && ` 通读全文时，会把论文内容和页面图发给 ${S.boot.llm}。`),
      S.boot.llm && h('label.check', h('input', { type: 'checkbox', name: 'private', value: '1', onchange: e => { if (dp) dp.hidden = e.target.checked; } }), h('span', '这是保密稿件，不要发给外部 AI', h('span.sub.small', { style: 'display:block' }, '系统只做程序检查，不做 AI 通读，也不能问 AI；正文和图表是否一致，需要导师确认已由人工核对过'))),
      dp, h('div', b))));
}
