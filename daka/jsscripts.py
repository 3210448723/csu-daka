# -*- coding: utf-8 -*-
"""注入到页面里执行的 JS 片段。"""


UA_OVERRIDE_JS = """
(() => {
  const ua = %s;
  try {
    Object.defineProperty(navigator, 'userAgent', { get: () => ua, configurable: true });
    Object.defineProperty(navigator, 'appVersion', { get: () => ua.replace('Mozilla/', ''), configurable: true });
    Object.defineProperty(navigator, 'platform', { get: () => 'Linux armv8l', configurable: true });
  } catch (e) {}
})();
"""


JS_FETCH = """
async (args) => {
  const { url, body, origin } = args;
  if (window.origin !== origin) throw new Error('工作页面已离开 H5 站点');
  const ls = window.localStorage, ss = window.sessionStorage;
  const token = ls.getItem('token') || '';
  const headers = {
    'Content-Type': 'application/json; charset=utf-8',
    'deviceType': '4',
    'Authorization': token,
    'token': token,
    'AppCode': ls.getItem('appId') || 'znzhxgpt'
  };
  const menuId = ss.getItem('currentMenuId');
  if (menuId) headers['MenuId'] = menuId;
  try {
    const raw = ls.getItem('agent');
    if (raw) {
      const a = JSON.parse(raw);
      if (a && a.id) headers['agentId'] = String(a.id);
    }
  } catch (e) {}
  const resp = await fetch(url, { method: 'POST', headers, body, credentials: 'include' });
  const text = await resp.text();
  return { status: resp.status, text: text };
}
"""


# 在 CAS 登录页填写账号密码。
# 关键点：页面的 #password 带 readonly（正常用户也打不了字，由页面脚本代管），
# 必须先 removeAttribute('readonly') 才能写入；而 #saltPassword 是页面自己的
# encrypt.js 在提交时算出来的，我们不复制那套 AES 逻辑，只负责把明文填进去。
CAS_FILL_JS = """
(args) => {
  const { username, password } = args;
  const form = document.getElementById('pwdFromId');
  if (!form) return { ok: false, reason: 'no_form' };
  const u = document.getElementById('username');
  const p = document.getElementById('password');
  if (!u || !p) return { ok: false, reason: 'no_field' };

  const fire = (el, type) => {
    try { el.dispatchEvent(new Event(type, { bubbles: true })); } catch (e) {}
  };

  u.value = username;
  fire(u, 'input'); fire(u, 'change');

  p.removeAttribute('readonly');
  p.value = password;
  fire(p, 'input'); fire(p, 'change');

  // #username 上挂着 onfocusout="checkUserCaptcha()"，主动触发一次让页面判断是否要验证码
  try { u.dispatchEvent(new Event('blur', { bubbles: true })); } catch (e) {}
  try { if (typeof checkUserCaptcha === 'function') checkUserCaptcha(); } catch (e) {}

  const cap = document.getElementById('captcha');
  const capVisible = !!(cap && cap.offsetParent !== null);
  return {
    ok: true,
    needCaptcha: capVisible,
    hasSalt: !!document.getElementById('saltPassword'),
    username: u.value,
    pwdLen: p.value.length
  };
}
"""


# 读取验证码输入框状态（用于判断人工是否已填）
CAS_CAPTCHA_STATE_JS = """
() => {
  const c = document.getElementById('captcha');
  if (!c) return { exists: false, visible: false, value: '' };
  return { exists: true, visible: c.offsetParent !== null, value: c.value || '' };
}
"""


# 点提交按钮。页面在 submit 事件里会做加密与跳转，所以直接触发 click 并吞掉导航异常
CAS_SUBMIT_JS = """
() => {
  const btn = document.getElementById('login_submit');
  if (!btn) return { ok: false, reason: 'no_submit' };
  btn.click();
  return { ok: true };
}
"""


# 读取 CAS 页面的错误提示（账号密码错误 / 验证码错误）
CAS_ERROR_JS = """
() => {
  const sel = '#msg, .auth_error, .alert-danger, .error, #showErrorTip';
  const nodes = document.querySelectorAll(sel);
  const out = [];
  nodes.forEach(n => {
    const t = (n.innerText || n.textContent || '').trim();
    if (t) out.push(t);
  });
  return out.join(' | ');
}
"""
