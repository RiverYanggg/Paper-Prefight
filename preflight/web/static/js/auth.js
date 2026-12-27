import { S, api, h, render } from './lib.js';

const frame = form => render(h('div.gate', h('section.gate-l',
  h('div.brand', h('img', { src: 'icon.svg', alt: '' }), (S.boot.lab ? S.boot.lab + ' ' : '') + '投稿前审核'),
  h('div', h('h1', '每篇论文投出去之前，', h('br'), '先过这一关'),
    h('ol', h('li', h('b', '自动审核'), '核对参考文献、表格、曲线、图片和前后数字，问题标在原文上'), h('li', h('b', '一作自查'), '逐项确认原始数据、代码、图片来源和 AI 使用'), h('li', h('b', '导师确认'), '看过说明再签名，签名只对这一份 PDF 有效'))),
  h('span')), h('section.gate-r', form)));

const F = (label, attrs, hint) => h('label.f', h('span', label), h('input', { type: 'text', required: true, ...attrs }), hint && h('small', hint));
function form(title, fields, btn, send, extra) {
  const err = h('div.err', { hidden: true, role: 'alert' }), b = h('button.btn.pri', { type: 'submit' }, btn);
  return h('form', { onsubmit: async e => {
    e.preventDefault(); b.disabled = true; err.hidden = true;
    try { await send(Object.fromEntries(new FormData(e.target))); history.replaceState(null, '', '#/'); dispatchEvent(new Event('hashchange')); } catch (x) { err.textContent = x.message; err.hidden = false; } finally { b.disabled = false; }
  } }, h('h1', title), extra, ...fields, err, b);
}
const who = [F('姓名', { name: 'name', autocomplete: 'name' }, '会出现在签名和放行单上，请填真实姓名'), F('用户名', { name: 'login', autocomplete: 'username', autocapitalize: 'off' }), F('密码', { name: 'password', type: 'password', minLength: 8, autocomplete: 'new-password' }, '至少 8 位')];

export const login = () => frame(form('登录', [F('用户名', { name: 'login', autocomplete: 'username', autocapitalize: 'off', autofocus: true }), F('密码', { name: 'password', type: 'password', autocomplete: 'current-password' })], '登录', b => api('/login', b),
  h('p.sub.small', '还没有账号，或忘了密码？请向组内管理员要一个链接。')));

export const setup = () => frame(form('创建管理员账号', [F('初始化口令', { name: 'code', autocomplete: 'off' }, '在启动服务的终端里'), ...who,
  h('label.f', h('span', '身份'), h('select', { name: 'role' }, h('option', { value: 'advisor' }, '导师 / 通讯作者'), h('option', { value: 'member' }, '学生 / 研究人员')))], '创建并进入', b => api('/setup', b)));

export async function invite(t) {
  const i = await api('/invite/' + t);
  frame(i.reset ? form('重设密码', [who[2]], '保存并登录', b => api('/invite/' + t, b), h('p.sub', '账号：' + i.login))
    : form('加入', who, '创建账号', b => api('/invite/' + t, b), h('p.sub', i.role === 'advisor' ? '你被邀请为导师，可以确认论文并签名放行。' : '你被邀请为组内成员，可以提交自己的论文。')));
}
