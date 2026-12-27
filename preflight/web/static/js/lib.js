// 小工具：建 DOM（文字一律走 textContent，不拼 HTML）、请求、提示、时间
export const h = (tag, attrs, ...kids) => {
  const [t, ...cls] = tag.split('.'), e = document.createElement(t || 'div');
  if (cls.length) e.className = cls.join(' ');
  if (attrs && (typeof attrs !== 'object' || attrs instanceof Node || Array.isArray(attrs))) { kids.unshift(attrs); attrs = null; }
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'class') e.className += ' ' + v;
    else if (k in e && !['list', 'form', 'style'].includes(k)) e[k] = v;
    else e.setAttribute(k, v);
  }
  return put(e, kids, true);
};
// 替换（或追加）子节点；null / false 直接略过，方便写条件渲染
export function put(e, kids, add) { const L = [kids].flat(9).filter(x => x != null && x !== false && x !== ''); add ? e.append(...L) : e.replaceChildren(...L); return e; }
export const app = () => document.getElementById('app');
export const set = (e, ...k) => put(e, k), render = (...k) => put(app(), k);
export const S = { me: null, boot: null };
export async function api(path, body, method) {
  const o = { method: method || (body ? 'POST' : 'GET'), headers: { 'X-CSRF': S.me?.csrf || '' } };
  if (body instanceof FormData) o.body = body; else if (body) { o.body = JSON.stringify(body); o.headers['Content-Type'] = 'application/json'; }
  let r;
  try { r = await fetch('/api' + path, o); } catch { throw new Error('连不上服务器，请检查网络'); }
  const d = await r.json().catch(() => ({}));
  if (!r.ok) {
    if (r.status === 401 && S.me) { S.me = null; location.hash = '#/login'; }
    throw Object.assign(new Error(typeof d.detail === 'string' ? d.detail : '请求有误，请检查填写内容'), { status: r.status });
  }
  return d;
}
export const toast = (m, bad) => { const t = h('div.toast' + (bad ? '.bad' : ''), m); document.getElementById('toasts').append(t); setTimeout(() => t.remove(), bad ? 6000 : 2600); };
export const busy = async (btn, f) => { btn.disabled = true; try { return await f(); } catch (e) { toast(e.message, true); } finally { btn.disabled = false; } };
const two = n => String(n).padStart(2, '0');
export const DEPTH = { deep: '深度审查', quick: '快速检查' };
// 审核深度的选择；没有启用 AI 时不显示
export const depthPick = (cur = 'deep') => h('fieldset.depth', h('legend', '审核方式'), [['deep', '深度审查', '约 10–20 分钟。先从数字、公式、图、实验设计四个角度分头通读，再逐条核实。查得更全，提醒也更多。投稿前用这个。'], ['quick', '快速检查', '约 5–10 分钟。只通读一遍，提醒较少，适合改稿途中看一眼。']].map(([v, t, s]) => h('label.check', h('input', { type: 'radio', name: 'depth', value: v, checked: v === cur }), h('span', t, h('span.sub.small', { style: 'display:block' }, s)))));

export const when = t => { const d = new Date(typeof t === 'number' ? t * 1000 : t.replace(/([+-]\d\d)(\d\d)$/, '$1:$2')); return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}:${two(d.getMinutes())}`; };
export const due = s => { if (!s) return null; const d = Math.round((new Date(s + 'T00:00') - new Date(new Date().toDateString())) / 864e5); return d < 0 ? `已过截止 ${-d} 天` : d === 0 ? '今天截止' : `${s.slice(5).replace('-', '/')} 截止，还有 ${d} 天`; };
export const statusEl = s => h('span.st.' + s.key, s.zh);
export function modal(title, body, actions) {
  const d = h('dialog', h('h2', { style: 'margin-bottom:.9rem' }, title), body, h('div.row', { style: 'justify-content:flex-end;margin-top:1.2rem' }, h('button.btn', { type: 'button', onclick: () => d.close() }, '取消'), actions(() => d.close())));
  d.addEventListener('close', () => d.remove()); document.body.append(d); d.showModal(); return d;
}
export function dropzone(onfile) {
  const inp = h('input', { type: 'file', accept: 'application/pdf,.pdf' }), z = h('label.drop', inp);
  const show = f => { z.classList.toggle('has', !!f); z.replaceChildren(inp, f ? h('div.row', h('div.grow', h('b', f.name), h('div.sub.small', (f.size / 1048576).toFixed(1) + ' MB')), h('span.linkbtn', '换一个文件')) : h('div', h('h2', '把论文 PDF 拖到这里'), h('p.sub', '或点击选择文件，最大 80 MB'))); };
  const take = f => { if (!f) return; if (!/\.pdf$/i.test(f.name)) return toast('请选择 PDF 文件', true); show(f); onfile(f); };
  inp.onchange = () => take(inp.files[0]);
  z.ondragover = e => { e.preventDefault(); z.classList.add('over'); }; z.ondragleave = () => z.classList.remove('over');
  z.ondrop = e => { e.preventDefault(); z.classList.remove('over'); take(e.dataTransfer.files[0]); };
  show(null); return z;
}
export const topbar = on => h('header.top', h('a.brand', { href: '#/' }, h('img', { src: 'icon.svg', alt: '' }), '投稿前审核'),
  h('nav', h('a' + (on === 'papers' ? '.on' : ''), { href: '#/' }, '论文'), S.me.admin && h('a' + (on === 'settings' ? '.on' : ''), { href: '#/settings' }, '成员与设置')),
  h('span.grow'), h('span.sub.small.who', S.me.name, S.me.role === 'advisor' ? '（导师）' : ''),
  h('button.btn.quiet.sm', { onclick: async () => { await api('/logout', {}); location.hash = '#/login'; location.reload(); } }, '退出'));
