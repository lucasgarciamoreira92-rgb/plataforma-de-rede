(() => {
  'use strict';

  const dialog = document.createElement('dialog');
  dialog.className = 'diagnostics-dialog';
  dialog.setAttribute('aria-labelledby', 'ssh-trust-title');
  dialog.innerHTML = `
    <header class="dialog-header">
      <h2 id="ssh-trust-title">Confiar neste equipamento?</h2>
    </header>
    <div class="diagnostics-body">
      <p id="ssh-trust-address"></p>
      <p>Confirme a chave recebida para continuar. A plataforma vai conferi-la nos próximos acessos.</p>
      <dl class="detail-fields">
        <dt>Tipo de chave</dt><dd id="ssh-trust-algorithm"></dd>
        <dt>Impressão digital</dt><dd id="ssh-trust-fingerprint"></dd>
      </dl>
      <p id="ssh-trust-error" class="diagnostics-error" role="alert" hidden></p>
    </div>
    <footer class="dialog-footer">
      <button type="button" class="secondary" id="ssh-trust-cancel">Cancelar</button>
      <button type="button" class="primary" id="ssh-trust-confirm">Confiar e continuar</button>
    </footer>
  `;
  document.body.append(dialog);

  const find = selector => dialog.querySelector(selector);
  const cancel = find('#ssh-trust-cancel');
  const confirm = find('#ssh-trust-confirm');
  const errorText = find('#ssh-trust-error');
  let current = null;

  function finish(accepted) {
    const request = current;
    current = null;
    if (dialog.open) dialog.close();
    request?.resolve(accepted);
  }

  cancel.addEventListener('click', () => finish(false));
  dialog.addEventListener('cancel', event => {
    event.preventDefault();
    if (!confirm.disabled) finish(false);
  });
  dialog.addEventListener('close', () => {
    if (!dialog.open) finish(false);
  });
  window.addEventListener('pagehide', () => finish(false));

  confirm.addEventListener('click', async () => {
    const request = current;
    if (!request || confirm.disabled) return;
    cancel.disabled = confirm.disabled = true;
    errorText.hidden = true;
    try {
      await api('/api/device/ssh/trust', 'POST', { node_id: request.nodeId, token: request.key.token });
      if (request === current) finish(true);
    } catch (error) {
      if (request === current) {
        errorText.textContent = error.message;
        errorText.hidden = false;
      }
    } finally {
      cancel.disabled = confirm.disabled = false;
    }
  });

  window.confirmRouterHostKey = (error, nodeId) => {
    const key = error.hostKey;
    if (!key || typeof key.token !== 'string' || typeof key.fingerprint !== 'string') throw error;
    if (current) return Promise.resolve(false);
    find('#ssh-trust-address').textContent = key.host ?
      `Primeira conexão com ${key.host} na porta ${key.port}.` : 'Primeira conexão com o equipamento.';
    find('#ssh-trust-algorithm').textContent = key.algorithm;
    find('#ssh-trust-fingerprint').textContent = key.fingerprint;
    errorText.hidden = true;
    return new Promise(resolve => {
      current = { nodeId, key, resolve };
      dialog.showModal();
      cancel.focus();
    });
  };
})();
