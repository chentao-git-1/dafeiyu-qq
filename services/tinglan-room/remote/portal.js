'use strict';

(() => {
  const setup = document.documentElement.dataset.mode === 'setup';
  let entry = setup ? new URLSearchParams(location.hash.slice(1)).get('entry') : null;
  if (location.hash) history.replaceState(null, '', location.pathname + location.search);

  const query = new URLSearchParams(location.search);
  const pages = ['home', 'wishes', 'growth', 'timeline', 'life', 'memory', 'album', 'health', 'friends', 'bonds', 'kitchen'];
  const page = pages.includes(query.get('page')) ? query.get('page') : 'home';
  const reopen = '请重新打开本机专属设置入口。';
  const failure = '暂时无法连接服务，请稍后再试。';

  document.addEventListener('DOMContentLoaded', () => {
    const byId = id => document.getElementById(id);
    const form = byId('portal-form');
    const fields = byId('fields');
    const username = byId('username');
    const password = byId('password');
    const submit = byId('submit');
    const status = byId('status');
    const label = byId('button-label');
    const action = setup ? '设置账号' : '登录';
    let controller = null;

    function message(text, error = false) {
      status.textContent = text;
      status.classList.toggle('error', error);
    }

    function busy(pending) {
      form.setAttribute('aria-busy', String(pending));
      fields.disabled = submit.disabled = pending || (setup && !entry);
      label.textContent = pending ? (setup ? '正在设置' : '正在登录') : action;
    }

    function reveal(button, visible) {
      const input = byId(button.getAttribute('aria-controls'));
      input.type = visible ? 'text' : 'password';
      button.setAttribute('aria-pressed', String(visible));
      button.setAttribute('aria-label', (visible ? '隐藏' : '显示') +
        (input === password ? '密码' : '确认密码'));
    }

    if (setup) {
      document.title = '设置账号 · 听澜手记';
      form.action = './setup';
      byId('title').textContent = '设置登录账号';
      byId('subtitle').textContent = '请在本机设置手记的账号和密码。';
      username.placeholder = '请设置账号';
      password.placeholder = '请设置密码';
      password.autocomplete = 'new-password';
      fields.append(byId('confirmation').content.cloneNode(true));
      for (const input of [username, password]) {
        const hint = byId(input.id + '-hint');
        hint.hidden = false;
        input.setAttribute('aria-describedby', hint.id);
      }
      if (!entry) message(reopen, true);
    } else if (query.get('expired') === '1') {
      message('登录已过期，请重新登录。');
    } else if (query.get('ended') === '1') {
      message('已退出登录。');
    }

    const confirm = byId('confirm-password');
    const toggles = form.querySelectorAll('.toggle');
    for (const button of toggles) {
      button.addEventListener('click', () => reveal(button, button.getAttribute('aria-pressed') !== 'true'));
    }

    function clear() {
      entry = null;
      form.reset();
      for (const input of fields.querySelectorAll('input')) input.value = '';
      for (const button of toggles) reveal(button, false);
    }

    function invalid(input, text) {
      input.setAttribute('aria-invalid', 'true');
      message(text, true);
      input.focus();
    }

    function validate(name, secret) {
      if (!/^[\p{Script=Han}a-zA-Z0-9_.-]{2,32}$/u.test(name)) {
        return invalid(username, '账号需为 2–32 个字符，可用汉字、英文字母、数字、下划线、短横线和英文句点。');
      }
      if (!/^[^\p{Cc}\p{Cs}]{15,128}$/u.test(secret)) {
        return invalid(password, '密码需为 15–128 个字符，不能包含控制字符。');
      }
      if (setup && secret !== confirm.value) return invalid(confirm, '两次输入的密码不一致。');
      return true;
    }

    function problem(code) {
      if (code === 429) return '尝试次数过多，请稍后再试。';
      if (setup) {
        if (code === 403) {
          clear();
          return reopen;
        }
        if (code === 409) {
          clear();
          return '账号已设置，请从正式入口登录。';
        }
      } else {
        if (code === 401) return '账号或密码不正确。';
        if (code === 409 || code === 503) return '登录账号尚未设置，请稍后再试。';
      }
      return failure;
    }

    form.addEventListener('input', () => {
      for (const input of fields.querySelectorAll('[aria-invalid]')) input.removeAttribute('aria-invalid');
      if (status.classList.contains('error')) message('');
    });

    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (controller || form.hidden || (setup && !entry)) return;
      const name = username.value.trim();
      const secret = password.value;
      if (!validate(name, secret)) return;

      const payload = {username: name, password: secret};
      if (setup) payload.entry = entry;
      for (const button of toggles) reveal(button, false);
      controller = new AbortController();
      const request = controller;
      const timer = setTimeout(() => request.abort(), setup ? 125000 : 18000);
      busy(true);
      message(setup ? '设置可能需要一两分钟，请保持页面打开。' : '');
      try {
        const response = await fetch(setup ? './setup' : './auth', {
          method: 'POST',
          mode: 'same-origin',
          credentials: 'same-origin',
          cache: 'no-store',
          redirect: 'error',
          referrerPolicy: 'no-referrer',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(payload),
          signal: request.signal
        });
        if (!response.ok) {
          message(problem(response.status), true);
          return;
        }
        const result = await response.json();
        if (result?.ok !== true) {
          message(failure, true);
          return;
        }
        clear();
        if (setup) {
          form.hidden = true;
          const link = byId('open-room');
          link.hidden = typeof result.domain !== 'string' || !/^[a-z0-9-]+(?:\.[a-z0-9-]+)+$/i.test(result.domain);
          if (!link.hidden) link.href = 'https://' + result.domain + '/room/';
          byId('success').hidden = false;
          byId('success-title').focus();
        } else {
          location.replace('./?page=' + page);
          controller = null;
        }
      } catch {
        if (controller === request) message(failure, true);
      } finally {
        clearTimeout(timer);
        if (controller === request) {
          controller = null;
          busy(false);
        }
      }
    });

    window.addEventListener('pagehide', () => {
      controller?.abort();
      controller = null;
      clear();
    });
    window.addEventListener('pageshow', event => {
      if (event.persisted && !form.hidden) {
        busy(false);
        if (setup && !entry) message(reopen, true);
      }
    });
    busy(false);
  }, {once: true});
})();
