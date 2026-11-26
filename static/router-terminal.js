(() => {
  'use strict';

  const endpoint = '/api/device/terminal';
  const inputLimit = 32 * 1024;
  const inputQueueLimit = 2 * 1024 * 1024;
  const platformNames = {
    routeros: 'MikroTik RouterOS', vrp: 'Huawei VRP', 'huawei-olt': 'Huawei OLT', generic: 'SSH nativo'
  };
  const encoder = new TextEncoder();
  const dialog = document.createElement('dialog');
  dialog.className = 'router-terminal-dialog';
  dialog.setAttribute('aria-labelledby', 'router-terminal-title');
  dialog.setAttribute('aria-describedby', 'router-terminal-device');
  dialog.innerHTML = `
    <header class="dialog-header router-terminal-header">
      <div>
        <h2 id="router-terminal-title" tabindex="-1">Terminal SSH</h2>
        <p id="router-terminal-device" class="subtle"></p>
      </div>
      <button type="button" class="dialog-close" aria-label="Fechar terminal SSH">×</button>
    </header>
    <div class="router-terminal-body">
      <div class="router-terminal-toolbar">
        <form class="router-terminal-login form-fields" autocomplete="off" hidden>
          <div class="router-terminal-password-field" hidden>
            <label for="router-terminal-password">Senha SSH</label>
            <input id="router-terminal-password" name="password" type="password" maxlength="1024"
              autocomplete="new-password" aria-describedby="router-terminal-password-hint">
            <span class="subtle" id="router-terminal-password-hint" hidden></span>
          </div>
          <label class="router-terminal-remember" hidden>
            <input type="checkbox" name="remember_password">
            <span>Lembrar senha neste Mac</span>
          </label>
          <button type="submit" class="primary">Conectar</button>
        </form>
        <button type="button" class="secondary" id="router-terminal-disconnect" hidden>Desconectar</button>
        <button type="button" class="secondary" id="router-terminal-focus" hidden>Focar terminal</button>
        <button type="button" class="secondary" id="router-terminal-configuration" hidden>Configuração coletada</button>
        <button type="button" class="secondary" id="router-terminal-retry" hidden>Tentar novamente</button>
      </div>
      <p id="router-terminal-status" class="subtle" role="status" tabindex="-1"></p>
      <p id="router-terminal-error" class="diagnostics-error" role="alert" tabindex="-1" hidden></p>
      <div class="router-terminal-panel">
        <div class="router-terminal-mount" role="region" aria-label="Console SSH"></div>
      </div>
    </div>`;
  document.body.append(dialog);

  const find = selector => dialog.querySelector(selector);
  const close = find('.dialog-close');
  const login = find('.router-terminal-login');
  const password = login.elements.password;
  const remember = login.elements.remember_password;
  const passwordHint = find('#router-terminal-password-hint');
  const connect = login.querySelector('button');
  const disconnect = find('#router-terminal-disconnect');
  const focus = find('#router-terminal-focus');
  const configuration = find('#router-terminal-configuration');
  const retry = find('#router-terminal-retry');
  const device = find('#router-terminal-device');
  const status = find('#router-terminal-status');
  const errorBox = find('#router-terminal-error');
  const mount = find('.router-terminal-mount');
  let view;

  async function request(path, { query, body, signal, keepalive } = {}) {
    const url = endpoint + path + (query ? '?' + new URLSearchParams(query) : '');
    const options = { cache: 'no-store', signal, keepalive };
    if (body) {
      options.method = 'POST';
      options.headers = { 'Content-Type': 'application/json' };
      options.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(url, options);
    } catch {
      throw new Error('Não foi possível conectar ao servidor local.');
    }
    const result = await response.json().catch(() => null);
    if (!response.ok) {
      const error = new Error(typeof result?.error === 'string' ?
        result.error : 'O servidor não conseguiu concluir a operação SSH.');
      error.code = result?.code;
      error.hostKey = result?.host_key;
      throw error;
    }
    return result;
  }

  function updateRememberControl(current) {
    const canRemember = current.details?.auth === 'password' && current.details.can_remember_password === true;
    remember.closest('label').hidden = !canRemember;
    remember.disabled = !canRemember || current.connecting || !password.value;
    if (remember.disabled) remember.checked = false;
  }

  function render(current) {
    const active = Boolean(current.session);
    const passwordAuth = current.details?.auth === 'password';
    const saved = passwordAuth && current.details.password_saved === true;
    login.hidden = !current.details?.configured || active || !current.terminal;
    password.closest('.router-terminal-password-field').hidden = !passwordAuth;
    password.required = passwordAuth && !saved;
    password.disabled = !passwordAuth || current.connecting;
    passwordHint.hidden = !saved;
    passwordHint.textContent = saved ? 'Deixe em branco para usar a senha salva neste Mac.' : '';
    updateRememberControl(current);
    connect.disabled = current.connecting;
    disconnect.hidden = !active;
    focus.hidden = !active;
    const platform = current.details?.platform;
    const platformName = Object.hasOwn(platformNames, platform) ? platformNames[platform] : '';
    device.textContent = [current.name, platformName].filter(Boolean).join(' · ');
    configuration.hidden = !current.details || active || current.connecting || platform === 'generic';
    configuration.textContent = current.details?.configured ? 'Configuração coletada' : 'Configurar SSH';
    retry.hidden = !current.loadFailed;
    status.textContent = current.message;
    errorBox.hidden = !current.error;
    errorBox.textContent = current.error;
  }

  function attached(current) {
    return view === current && dialog.open;
  }

  function active(current, session) {
    return attached(current) && current.session === session;
  }

  function closeSession(sessionId, keepalive = false) {
    return request('/close', { body: { session_id: sessionId }, keepalive }).then(() => true, () => false);
  }

  function release(current, { notifyServer = true, keepalive = false } = {}) {
    const session = current.session;
    if (!session) return;
    current.session = null;
    current.terminal.options.disableStdin = true;
    session.controller.abort();
    if (notifyServer) return closeSession(session.id, keepalive);
  }

  function dispose(keepalive = false) {
    const previous = view;
    if (!previous) return;
    view = null;
    password.value = '';
    remember.checked = false;
    previous.initialConnect = null;
    previous.pendingPassword = undefined;
    previous.pendingRemember = false;
    release(previous, { keepalive });
    previous.metadata?.abort();
    previous.observer?.disconnect();
    clearTimeout(previous.resizeTimer);
    previous.terminal?.dispose();
    mount.replaceChildren();
  }

  function failSession(current, session, error) {
    if (!active(current, session)) return;
    release(current);
    current.message = 'Sessão SSH encerrada.';
    current.error = error.message;
    render(current);
    errorBox.focus();
  }

  async function pollOutput(current, session) {
    let offset = 0;
    try {
      while (active(current, session)) {
        const next = await request('/output', {
          query: { session_id: session.id, offset }, signal: session.controller.signal
        });
        if (!active(current, session)) return;
        if (!next || !Number.isSafeInteger(next.offset) || next.offset < offset) {
          throw new Error('O servidor retornou uma saída SSH inválida.');
        }
        if (next.output) {
          const bytes = Uint8Array.from(atob(next.output), character => character.charCodeAt(0));
          await new Promise(resolve => current.terminal.write(bytes, resolve));
        }
        if (!active(current, session)) return;
        if (next.lost) {
          current.error = 'Parte da saída ultrapassou o buffer da sessão SSH.';
          render(current);
        }
        if (next.closed) {
          release(current, { notifyServer: false });
          current.message = next.message || 'O equipamento encerrou a sessão SSH.';
          render(current);
          status.focus();
          return;
        }
        if (next.offset === offset) await new Promise(resolve => setTimeout(resolve, 80));
        offset = next.offset;
      }
    } catch (error) {
      failSession(current, session, error);
    }
  }

  function base64(bytes) {
    let binary = '';
    for (let offset = 0; offset < bytes.length; offset += 8192) {
      binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192));
    }
    return btoa(binary);
  }

  function sendInput(current, bytes) {
    const session = current.session;
    if (!session || !bytes.length) return;
    if (bytes.length + session.pending > inputQueueLimit) {
      current.error = 'Há dados aguardando envio. Aguarde e cole trechos menores.';
      render(current);
      return;
    }
    session.pending += bytes.length;
    session.input = session.input.then(async () => {
      try {
        for (let offset = 0; offset < bytes.length && active(current, session); offset += inputLimit) {
          const data = base64(bytes.subarray(offset, offset + inputLimit));
          await request('/input', { body: { session_id: session.id, data }, signal: session.controller.signal });
        }
      } catch (error) {
        failSession(current, session, error);
      } finally {
        session.pending -= bytes.length;
      }
    });
  }

  async function resizeRemote(current, session) {
    if (session.resizing) return;
    session.resizing = true;
    try {
      const terminal = current.terminal;
      while (active(current, session)) {
        const { cols, rows } = terminal;
        const size = cols + 'x' + rows;
        if (session.size === size) return;
        await request('/resize', { body: { session_id: session.id, cols, rows }, signal: session.controller.signal });
        session.size = size;
      }
    } catch {
      if (active(current, session)) {
        current.error = 'O equipamento não confirmou o novo tamanho do terminal.';
        render(current);
      }
    } finally {
      session.resizing = false;
    }
  }

  function fit(current) {
    const terminal = current.terminal;
    const bounds = terminal.element.querySelector('.xterm-screen')?.getBoundingClientRect();
    if (!bounds?.width || !bounds.height) return;
    const cols = Math.max(20, Math.min(320, Math.floor((mount.clientWidth - 15) * terminal.cols / bounds.width)));
    const rows = Math.max(5, Math.min(160, Math.floor(mount.clientHeight * terminal.rows / bounds.height)));
    if (cols !== terminal.cols || rows !== terminal.rows) terminal.resize(cols, rows);
    if (current.session) resizeRemote(current, current.session);
  }

  function mountTerminal(current) {
    if (typeof window.Terminal !== 'function') throw new Error('O emulador de terminal local não foi carregado.');
    const terminal = new window.Terminal({
      cols: 80, rows: 24, fontSize: 14, fontFamily: '"Cascadia Mono", Consolas, monospace',
      scrollback: 3000, cursorBlink: true, disableStdin: true, screenReaderMode: true,
      theme: { background: '#101e34', foreground: '#e6eefb', cursor: '#b6d8ff', selectionBackground: '#416694' }
    });
    try {
      terminal.open(mount);
    } catch (error) {
      terminal.dispose();
      throw error;
    }
    current.terminal = terminal;
    terminal.onData(data => sendInput(current, encoder.encode(data)));
    terminal.onBinary(data => sendInput(current, Uint8Array.from(data, character => character.charCodeAt(0))));
    terminal.attachCustomKeyEventHandler(event => {
      if (event.type === 'keydown' && event.ctrlKey && event.shiftKey && event.key === 'F6') {
        event.preventDefault();
        if (current.session) disconnect.focus();
        else close.focus();
        return false;
      }
      return true;
    });
    current.observer = new ResizeObserver(() => {
      clearTimeout(current.resizeTimer);
      current.resizeTimer = setTimeout(() => {
        if (attached(current)) fit(current);
      }, 120);
    });
    current.observer.observe(mount);
    fit(current);
  }

  async function load(current) {
    current.loadFailed = false;
    current.message = 'Consultando a conexão cadastrada…';
    current.error = '';
    current.metadata = new AbortController();
    render(current);
    try {
      const details = await request('', {
        query: { node_id: current.nodeId }, signal: current.metadata.signal
      });
      if (!attached(current)) return;
      if (!details || typeof details.configured !== 'boolean') {
        throw new Error('O servidor não retornou os dados da conexão SSH.');
      }
      if (details.configured && !current.terminal) mountTerminal(current);
      current.details = details;
      current.message = details.configured ? '' : 'Cadastre a conexão SSH para abrir o terminal.';
      render(current);
      const start = current.initialConnect &&
        (details.auth !== 'password' || current.initialConnect.password || details.password_saved === true);
      if (details.configured && start) {
        current.pendingPassword = details.auth === 'password' ? current.initialConnect.password : undefined;
        current.pendingRemember = Boolean(current.pendingPassword && current.initialConnect.rememberPassword === true &&
          details.can_remember_password === true);
        current.initialConnect = null;
        startConnection(current);
        return;
      }
      current.initialConnect = null;
      if (details.configured) (details.auth === 'password' ? password : connect).focus();
      else configuration.focus();
    } catch (error) {
      if (!attached(current)) return;
      current.initialConnect = null;
      current.message = '';
      current.error = error.message;
      current.loadFailed = true;
      render(current);
      errorBox.focus();
    }
  }

  async function startConnection(current) {
    const { cols, rows } = current.terminal;
    const body = { node_id: current.nodeId, cols, rows };
    const open = () => request('/open', { body: {
      ...body, password: current.pendingPassword || undefined,
      remember_password: current.pendingRemember ? true : undefined
    } });
    let retryWithPassword = false;
    current.connecting = true;
    current.message = 'Abrindo a sessão SSH…';
    current.error = '';
    render(current);
    try {
      let result;
      try {
        result = await open();
      } catch (error) {
        if (!attached(current)) return;
        if (error.code !== 'host_key_untrusted' || typeof window.confirmRouterHostKey !== 'function') throw error;
        current.message = 'Aguardando confirmação da chave do equipamento…';
        render(current);
        const trusted = await window.confirmRouterHostKey(error, current.nodeId);
        if (!attached(current)) return;
        if (!trusted) {
          current.message = 'Conexão SSH cancelada.';
          return;
        }
        current.message = 'Abrindo a sessão SSH…';
        render(current);
        result = await open();
      }
      const sessionId = result?.session_id;
      if (typeof sessionId !== 'string' || !sessionId) {
        throw new Error('O servidor não retornou uma sessão SSH válida.');
      }
      if (!attached(current)) {
        await closeSession(sessionId, true);
        return;
      }
      const session = {
        id: sessionId, controller: new AbortController(), input: Promise.resolve(),
        pending: 0, size: cols + 'x' + rows, resizing: false
      };
      current.session = session;
      current.terminal.reset();
      current.terminal.options.disableStdin = false;
      const warning = typeof result.warning === 'string' ? result.warning : '';
      if (typeof result.password_saved === 'boolean') current.details.password_saved = result.password_saved;
      else if (current.pendingRemember && !warning) current.details.password_saved = true;
      current.message = ['Sessão SSH ativa. Ctrl+Shift+F6 volta aos controles.', warning].filter(Boolean).join(' ');
      render(current);
      fit(current);
      current.terminal.focus();
      pollOutput(current, session);
    } catch (error) {
      if (!attached(current)) return;
      release(current);
      current.message = '';
      current.error = error.message;
      retryWithPassword = current.details.auth === 'password' &&
        ['password_required', 'authentication_failed'].includes(error.code);
      if (error.code === 'password_required') current.details.password_saved = false;
      if (retryWithPassword && current.details.password_saved && !current.pendingPassword) {
        current.error += ' Digite a senha SSH para tentar novamente.';
      }
    } finally {
      current.pendingPassword = undefined;
      current.pendingRemember = false;
      current.connecting = false;
      if (attached(current)) {
        render(current);
        if (current.error && !retryWithPassword) errorBox.focus();
        else if (!current.session) (current.details.auth === 'password' ? password : connect).focus();
      }
    }
  }

  login.addEventListener('submit', event => {
    event.preventDefault();
    const current = view;
    if (!current || current.connecting || current.session || !current.terminal) return;
    current.pendingPassword = current.details.auth === 'password' ? password.value : undefined;
    current.pendingRemember = Boolean(current.pendingPassword && !remember.disabled && remember.checked);
    password.value = '';
    remember.checked = false;
    startConnection(current);
  });
  password.addEventListener('input', () => {
    if (view) updateRememberControl(view);
  });

  disconnect.addEventListener('click', async () => {
    const current = view;
    if (!current?.session) return;
    const closing = release(current, { keepalive: true });
    current.connecting = true;
    current.message = 'Encerrando a sessão SSH…';
    current.error = '';
    render(current);
    status.focus();
    const confirmed = await closing;
    if (!attached(current)) return;
    current.connecting = false;
    current.message = confirmed ? 'Sessão SSH desconectada.' : 'Sessão SSH fechada neste navegador.';
    render(current);
  });
  focus.addEventListener('click', () => view?.terminal.focus());
  configuration.addEventListener('click', () => {
    const nodeId = view.nodeId;
    dialog.close();
    dispose();
    document.dispatchEvent(new CustomEvent('router-configuration-view', { detail: { nodeId } }));
  });
  retry.addEventListener('click', () => load(view));
  close.addEventListener('click', () => {
    dialog.close();
    dispose(true);
  });
  dialog.addEventListener('cancel', event => {
    if (view?.session && mount.contains(document.activeElement)) event.preventDefault();
  });
  dialog.addEventListener('close', () => {
    if (!dialog.open) dispose(true);
  });
  window.addEventListener('pagehide', () => {
    if (dialog.open) dialog.close();
    dispose(true);
  });

  window.routerTerminal = {
    open(nodeId, name, { password: initialPassword, connect: connectOnOpen, rememberPassword } = {}) {
      if (dialog.open) return;
      dispose(true);
      view = { nodeId, name, details: null, session: null, terminal: null, connecting: false,
        initialConnect: connectOnOpen === true ? { password: initialPassword, rememberPassword } : null,
        pendingPassword: undefined, pendingRemember: false, loadFailed: false, message: '', error: '' };
      render(view);
      dialog.showModal();
      find('#router-terminal-title').focus();
      load(view);
    }
  };
})();
