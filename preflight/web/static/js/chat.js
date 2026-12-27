// 问 AI：和审过这篇论文的 Agent 对话。DOM 独立于审阅页的重绘，打字和滚动不会被打断
import { S, api, busy, h, set, toast } from './lib.js';

// 只支持回答里常见的几种格式；文字一律走 textContent
export function md(src, page) {
  const inline = t => t.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`|\bp\.\s?\d+(?:[–-]\d+)?|第\s?\d+\s?页)/).map((s, i) => {
    if (!(i % 2)) return s;
    if (s[0] === '*') return h('b', inline(s.slice(2, -2)));
    if (s[0] === '`') return h('code', s.slice(1, -1));
    return h('button.plink', { type: 'button', onclick: () => page(+s.match(/\d+/)[0]) }, s);
  });
  const out = [], L = src.split('\n'); let i = 0;
  while (i < L.length) {
    const l = L[i];
    if (/^\s*```/.test(l)) { const b = []; while (++i < L.length && !/^\s*```/.test(L[i])) b.push(L[i]); i++; out.push(h('pre', b.join('\n'))); continue; }
    if (/^\s*\|.*\|\s*$/.test(l)) { const R = []; while (i < L.length && /^\s*\|.*\|\s*$/.test(L[i])) R.push(L[i++].trim().slice(1, -1).split('|').map(c => c.trim())); const B = R.filter(r => !r.every(c => /^:?-+:?$/.test(c))); out.push(h('div.tw', h('table', B.map((r, k) => h('tr', r.map(c => h(k || B.length === R.length ? 'td' : 'th', inline(c)))))))); continue; }
    const li = /^(\s*)([-*•]|\d+[.)、])\s+/;
    if (li.test(l)) { const ol = /^\s*\d/.test(l), K = []; while (i < L.length && (li.test(L[i]) || (/^\s{2,}\S/.test(L[i]) && K.length))) { const m = L[i].match(li); m ? K.push([m[1].length > 1, L[i].slice(m[0].length)]) : K[K.length - 1][1] += ' ' + L[i].trim(); i++; } out.push(h(ol ? 'ol' : 'ul', K.map(([d, t]) => h('li' + (d ? '.d' : ''), inline(t))))); continue; }
    if (/^>\s?/.test(l)) { const b = []; while (i < L.length && /^>\s?/.test(L[i])) b.push(L[i++].replace(/^>\s?/, '')); out.push(h('blockquote', inline(b.join('\n')))); continue; }
    if (/^#{1,5}\s/.test(l)) { out.push(h('h4', inline(l.replace(/^#+\s/, '')))); i++; continue; }
    if (!l.trim() || /^\s*(---+|\*\*\*+)\s*$/.test(l)) { i++; continue; }
    const b = [l]; while (++i < L.length && L[i].trim() && !/^\s*(```|\||#{1,5}\s|>|[-*•]\s|\d+[.)、]\s)/.test(L[i])) b.push(L[i]); out.push(h('p', inline(b.join('\n'))));
  }
  return out;
}

export function makeChat(pid, { data, page, goPage, goIssue }) {
  let M = [], about = null, timer, dead = false, loaded = false;
  const log = h('div.chat-l', { tabIndex: 0, 'aria-live': 'polite' }), chip = h('div.chat-a'), ta = h('textarea', { rows: 1, placeholder: '问这篇论文的任何问题', 'aria-label': '提问', maxLength: 4000 });
  const btn = h('button.send', { type: 'button', 'aria-label': '发送' }, '↑'), el = h('div.chat', log, h('div.chat-c', chip, h('div.chat-i', ta, btn), h('p.faint', '对话只有你自己能看到。AI 会出错，改论文前请自己核对。')));
  const running = () => M.length && M[M.length - 1].state === 'running';
  const grow = () => { ta.style.height = 'auto'; ta.style.height = Math.min(ta.scrollHeight, 180) + 'px'; btn.disabled = !running() && !ta.value.trim(); };
  const tips = () => about ? ['这条是不是误报？请重新查证', '该怎么改？给出可以直接替换的句子', '我该去核对哪些原始数据？'] : data().role === 'advisor' ? ['这篇论文最需要我把关的是什么？', '主要结论都有数据支持吗？', '实验设置前后写得一致吗？'] : ['哪几个问题最该先处理？', '摘要里的数字在正文里都能对上吗？', '主表里有没有容易被审稿人质疑的地方？'];

  function draw(stick) {
    const down = stick ?? log.scrollHeight - log.scrollTop - log.clientHeight < 60; let v = null;
    set(log, !M.length && h('div.chat-0', h('h2', about ? '想聊这个问题的什么？' : '想了解什么？'), h('p.sub', '它读完了整篇论文，也记得自己查过哪些地方。需要时会重新翻原文、看原图、重算数字。')),
      M.map(m => {
        const sep = m.n !== v && v !== null ? h('div.chat-v', `以下是 v${m.n}`) : null; v = m.n;
        if (m.role === 'user') return [sep, h('div.me', m.fp_title && h('button.chat-q', { type: 'button', onclick: () => goIssue(m.fp) }, m.fp_title), h('div', m.text))];
        return [sep, h('div.ai' + (m.state === 'failed' ? '.bad' : ''), m.state === 'done' ? md(m.text, goPage) : m.state === 'running' ? [m.text ? md(m.text, goPage) : null, (m.act || !m.text) && h('div.act', m.act || '正在想')] : [h('p', m.text), h('button.linkbtn', { type: 'button', onclick: () => { const q = M[M.indexOf(m) - 1]; about = data().findings?.find(f => f.fingerprint === q.fp) || null; ta.value = q.text; draw(); grow(); ta.focus(); } }, '重新提问')])];
      }));
    set(chip, about && h('div.chat-about', h('span.sv.' + about.severity, about.severity_zh), h('span.t', about.title), h('button', { type: 'button', 'aria-label': '不再针对这个问题', onclick: () => { about = null; draw(); } }, '×')), !running() && (!M.length || about) && !ta.value && h('div.tips', tips().map(t => h('button.chip', { type: 'button', onclick: () => send(t) }, t))));
    btn.textContent = running() ? '■' : '↑'; btn.setAttribute('aria-label', running() ? '停止' : '发送'); btn.classList.toggle('stop', !!running()); grow();
    if (down) log.scrollTop = log.scrollHeight;
  }
  const take = r => { M = r.messages; loaded = true; };
  function poll() { clearTimeout(timer); if (!dead && running()) timer = setTimeout(async () => { try { take(await api(`/papers/${pid}/chat`)); if (!dead) draw(); } catch { /* 网络抖动，下次再取 */ } poll(); }, 700); }
  async function send(t) {
    t = (t ?? ta.value).trim(); if (!t || running()) return;
    const keep = ta.value; ta.value = '';
    try { take(await api(`/papers/${pid}/chat`, { text: t, fingerprint: about?.fingerprint, page: page() })); about = null; draw(true); poll(); } catch (e) { ta.value = keep || t; draw(); toast(e.message, true); }
  }
  btn.onclick = () => running() ? busy(btn, async () => { take(await api(`/papers/${pid}/chat/stop`, {})); draw(); }) : send();
  ta.oninput = () => { grow(); chip.querySelector('.tips')?.toggleAttribute('hidden', !!ta.value); };
  ta.onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); send(); } };
  return {
    el, busy: () => running(),
    async open(f) { if (f !== undefined) about = f; if (!loaded) try { take(await api(`/papers/${pid}/chat`)); } catch (e) { toast(e.message, true); } draw(true); poll(); if (matchMedia('(min-width:901px)').matches) ta.focus({ preventScroll: true }); },
    close() { dead = true; clearTimeout(timer); },
  };
}
