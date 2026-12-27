import { S, api, h, render } from './lib.js';
import { login, setup, invite } from './auth.js';
import { papers, submit } from './papers.js';
import { review } from './review.js';
import { release } from './release.js';
import { settings } from './settings.js';

let leave = null;
async function route() {
  leave?.(); leave = null;
  const [a, b, c] = location.hash.replace(/^#\/?/, '').split('/');
  try {
    S.boot = await api('/boot'); S.me = S.boot.me;
    document.title = '投稿前审核';
    if (a === 'invite' && b) return await invite(b);
    if (S.boot.setup) return setup();
    if (!S.me) return login();
    if (a === 'new') return await submit();
    if (a === 'settings') return await settings();
    if (a === 'papers' && b) return c === 'release' ? await release(b) : (leave = await review(b, c));
    if (a === 'login') { history.replaceState(null, '', '#/'); }
    leave = await papers();
  } catch (e) {
    render(h('div.page', h('div.card.empty', h('h2', '打不开这个页面'), h('p', e.message), h('p', { style: 'margin-top:1rem' }, h('a.btn', { href: '#/' }, '回到论文列表')))));
  }
}
addEventListener('hashchange', route); route();
