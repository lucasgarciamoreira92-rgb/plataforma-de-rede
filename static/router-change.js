(() => {
  'use strict';

  const endpoint = '/api/device/changes';
  const platformNames = {
    routeros: 'MikroTik RouterOS', vrp: 'Huawei VRP', 'huawei-olt': 'Huawei OLT'
  };
  const operationNames = {
    set_interface_description: 'Alterar descrição da interface', add_ip_address: 'Adicionar endereço IP'
  };
  const dialog = document.createElement('dialog');
  dialog.className = 'router-change-dialog';
  dialog.setAttribute('aria-labelledby', 'router-change-title');
  dialog.setAttribute('aria-describedby', 'router-change-device');
  dialog.innerHTML = `
    <header class="dialog-header">
      <div>
        <h2 id="router-change-title" tabindex="-1">Interfaces e IPs</h2>
        <p id="router-change-device" class="subtle"></p>
      </div>
      <button type="button" class="dialog-close" aria-label="Fechar configuração de interfaces e IPs">×</button>
    </header>
    <div class="router-change-body">
      <p id="router-change-context" class="subtle" hidden></p>
      <p id="router-change-status" class="subtle" role="status" tabindex="-1"></p>
      <p id="router-change-error" class="diagnostics-error" role="alert" tabindex="-1" hidden></p>
      <form id="router-change-editor" class="form-fields" autocomplete="off" hidden>
        <div class="router-change-field">
          <label for="router-change-operation">Operação</label>
          <select id="router-change-operation" name="operation" required></select>
        </div>
        <div class="router-change-field">
          <label for="router-change-target">Interface</label>
          <select id="router-change-target" name="target" required></select>
        </div>
        <div class="router-change-field" data-field="address" hidden>
          <label for="router-change-address">Endereço IP com prefixo</label>
          <input id="router-change-address" name="address" maxlength="80" spellcheck="false"
            aria-describedby="router-change-address-hint" disabled required>
          <span id="router-change-address-hint" class="subtle"></span>
        </div>
        <div class="router-change-field" data-field="description">
          <label for="router-change-description">Descrição</label>
          <input id="router-change-description" name="description" maxlength="80">
        </div>
        <div class="router-change-actions">
          <button class="primary" type="submit">Revisar alteração</button>
        </div>
      </form>
      <details id="router-change-inventory" hidden>
        <summary>Interfaces e IPs coletados</summary>
        <div class="router-change-table-wrap" tabindex="0" role="region" aria-label="Interfaces e endereços IP coletados">
          <table class="router-change-table">
            <thead><tr><th scope="col">Interface</th><th scope="col">Descrição</th><th scope="col">Endereços IP</th></tr></thead>
            <tbody></tbody>
          </table>
        </div>
      </details>
      <form id="router-change-review" class="form-fields" autocomplete="off" hidden>
        <h3 id="router-change-review-title" tabindex="-1">Revisão da alteração</h3>
        <p id="router-change-review-message" class="subtle" hidden></p>
        <div class="router-change-comparison"></div>
        <div class="router-change-field" id="router-change-password-field" hidden>
          <label for="router-change-password">Senha SSH</label>
          <input id="router-change-password" name="password" type="password" maxlength="1024" autocomplete="new-password"
            aria-describedby="router-change-password-hint">
          <span id="router-change-password-hint" class="subtle" hidden></span>
        </div>
        <div class="router-change-actions">
          <button type="button" class="secondary" id="router-change-back">Voltar à edição</button>
          <button type="submit" class="primary">Aplicar no equipamento</button>
        </div>
      </form>
      <div class="router-change-actions">
        <button type="button" class="secondary" id="router-change-collect" hidden>Ler configuração atual</button>
        <button type="button" class="secondary" id="router-change-reload" hidden>Atualizar dados</button>
      </div>
    </div>`;
  document.body.append(dialog);

  const find = selector => dialog.querySelector(selector);
  const close = find('.dialog-close');
  const context = find('#router-change-context');
  const status = find('#router-change-status');
  const errorBox = find('#router-change-error');
  const editor = find('#router-change-editor');
  const review = find('#router-change-review');
  const collect = find('#router-change-collect');
  const reload = find('#router-change-reload');
  const inventory = find('#router-change-inventory');
  const editorFields = editor.elements;
  const password = review.elements.password;
  const passwordHint = find('#router-change-password-hint');
  let view;

  function setField(name, visible) {
    find('[data-field="' + name + '"]').hidden = !visible;
    editorFields[name].disabled = !visible;
  }

  function selectedInterface() {
    const selection = editorFields.target.value;
    return selection === '' ? undefined : view.options.interfaces[Number(selection)];
  }

  function updateEditor() {
    const editDescription = editorFields.operation.value === 'set_interface_description';
    const target = selectedInterface();
    setField('description', editDescription);
    setField('address', !editDescription);
    editorFields.description.value = editDescription ? target?.description ?? '' : '';
    editorFields.address.value = '';
  }

  function renderInventory(interfaces, addresses, expanded) {
    const items = new Map(interfaces.map(item => [item.name, { description: item.description, addresses: [] }]));
    for (const { interface: name, address } of addresses) {
      if (!items.has(name)) items.set(name, { addresses: [] });
      items.get(name).addresses.push(address);
    }
    const rows = [...items].map(([name, item]) => {
      const row = el('tr');
      const title = el('th', '', name || '—');
      title.scope = 'row';
      row.append(title, el('td', '', item.description || '—'),
        el('td', '', item.addresses.join('\n') || '—'));
      return row;
    });
    find('.router-change-table tbody').replaceChildren(...rows);
    inventory.hidden = rows.length === 0;
    inventory.open = expanded;
  }

  function configureEditor(current, options) {
    current.preview = null;
    editor.reset();
    const interfaces = Array.isArray(options.interfaces) ? options.interfaces : [];
    const addresses = Array.isArray(options.addresses) ? options.addresses : [];
    current.options = { ...options, interfaces };
    const operations = interfaces.length > 0 ?
      (options.operations ?? []).filter(operation => Object.hasOwn(operationNames, operation)) : [];
    editorFields.operation.replaceChildren(...operations.map(operation => new Option(operationNames[operation], operation)));
    editorFields.target.replaceChildren(new Option('Selecione', ''),
      ...interfaces.map((item, index) => new Option(item.name, String(index))));
    find('#router-change-address-hint').textContent = options.platform === 'vrp' ?
      'Adicione um IPv4 secundário em outra rede. A interface precisa ter um IPv4 principal. Exemplo de formato: 192.0.2.10/24.' :
      'Use o formato CIDR, como 192.0.2.10/24 ou 2001:db8::10/64.';
    current.editable = operations.length > 0;
    updateEditor();
    renderInventory(interfaces, addresses, !current.editable);

    const date = new Date(options.collected_at ?? '');
    const platform = platformNames[options.platform];
    const collection = Number.isNaN(date.valueOf()) ? '' :
      'Coleta de ' + date.toLocaleString('pt-BR', { dateStyle: 'short', timeStyle: 'short' });
    context.textContent = [platform, collection].filter(Boolean).join(' · ');
    context.hidden = !context.textContent;
    current.notice = options.message || '';
    if (!current.editable && !current.notice) {
      current.notice = interfaces.length ?
        'Este perfil permite consultar os dados coletados.' :
        'A coleta não encontrou interfaces disponíveis para edição.';
    }
  }

  function render(current) {
    const ready = !current.busy;
    editor.setAttribute('aria-busy', String(!ready));
    review.setAttribute('aria-busy', String(!ready));
    close.disabled = current.applying;
    editor.hidden = !current.editable || Boolean(current.preview);
    review.hidden = !current.preview;
    const passwordAuth = current.options?.auth === 'password';
    const saved = passwordAuth && current.options.password_saved === true;
    find('#router-change-password-field').hidden = !passwordAuth;
    password.required = passwordAuth && !saved;
    password.disabled = !passwordAuth || !ready;
    passwordHint.hidden = !saved;
    passwordHint.textContent = saved ? 'Deixe em branco para usar a senha salva neste Mac.' : '';
    for (const element of dialog.querySelectorAll('form button')) element.disabled = !ready;
    if (current.editable) {
      for (const element of editor.querySelectorAll('input, select')) {
        element.disabled = !ready || Boolean(element.closest('[data-field]')?.hidden);
      }
    }
    const needsAction = ready && !current.editable && !current.preview;
    collect.hidden = !needsAction || !current.options;
    collect.textContent = current.options?.platform ? 'Ler configuração atual' : 'Configurar SSH';
    reload.hidden = !needsAction || Boolean(current.options);
    status.textContent = current.busy || current.notice;
    errorBox.hidden = !current.error;
    errorBox.textContent = current.error;
  }

  async function perform(current, working, execute, succeeded) {
    if (current.busy) return;
    current.busy = working;
    current.error = '';
    current.notice = '';
    render(current);
    let focus;
    try {
      const response = await execute();
      if (view === current && dialog.open) focus = succeeded(response);
    } catch (error) {
      if (view !== current || !dialog.open) return;
      current.error = errorMessage(error);
      if (current.applying) {
        current.preview = null;
        const retryWithPassword = current.options.auth === 'password' &&
          ['password_required', 'authentication_failed'].includes(error.code);
        if (error.code === 'password_required') current.options.password_saved = false;
        current.editable = retryWithPassword;
        current.notice = retryWithPassword ?
          'Revise a alteração novamente e informe a senha SSH.' :
          'Confira a configuração do equipamento antes de revisar outra alteração.';
      }
      focus = errorBox;
    } finally {
      if (view === current && dialog.open) {
        current.busy = '';
        current.applying = false;
        render(current);
        focus?.focus();
      }
    }
  }

  function load(current) {
    return perform(current, 'Carregando interfaces e endereços IP…',
      () => api(endpoint + '?' + new URLSearchParams({ node_id: current.id })),
      options => {
        configureEditor(current, options);
        return current.editable ? editorFields.operation : status;
      });
  }

  function comparisonCard(title, item, operation) {
    const card = el('section', 'router-change-card');
    card.append(el('h4', '', title));
    const fields = el('dl');
    fields.append(el('dt', '', 'Interface'), el('dd', '', item.interface));
    if (operation === 'add_ip_address') {
      fields.append(el('dt', '', 'Endereço IP'), el('dd', '', item.address || 'Endereço ainda ausente'));
    } else {
      fields.append(el('dt', '', 'Descrição'), el('dd', '', item.description || 'Sem descrição'));
    }
    card.append(fields);
    return card;
  }

  editorFields.operation.addEventListener('change', updateEditor);
  editorFields.target.addEventListener('change', updateEditor);
  editor.addEventListener('submit', event => {
    event.preventDefault();
    const current = view;
    if (!current || current.busy) return;
    const operation = editorFields.operation.value;
    const target = selectedInterface();
    if (!target) return;
    const body = { node_id: current.id, operation, interface: target.name };
    if (operation === 'add_ip_address') body.address = editorFields.address.value.trim();
    else body.description = editorFields.description.value.trim();
    perform(current, 'Preparando a revisão…', () => api(endpoint + '/preview', 'POST', body), preview => {
      if (!preview.token) throw new Error('O servidor não retornou uma revisão válida.');
      current.preview = preview;
      const message = find('#router-change-review-message');
      message.textContent = preview.message || '';
      message.hidden = !message.textContent;
      find('.router-change-comparison').replaceChildren(
        comparisonCard('Antes', preview.before ?? { interface: target.name }, operation),
        comparisonCard('Depois', preview.after ?? { interface: target.name }, operation));
      return find('#router-change-review-title');
    });
  });

  review.addEventListener('submit', event => {
    event.preventDefault();
    const current = view;
    if (!current?.preview || current.busy) return;
    const body = { node_id: current.id, token: current.preview.token };
    if (current.options.auth === 'password' && password.value) body.password = password.value;
    password.value = '';
    current.editable = false;
    current.applying = true;
    perform(current, 'Aplicando a alteração e consultando o equipamento…',
      () => api(endpoint + '/apply', 'POST', body), result => {
        current.preview = null;
        if (result.options) configureEditor(current, result.options);
        current.notice = result.message || 'O equipamento confirmou a alteração.';
        document.dispatchEvent(new CustomEvent('router-configuration-applied', {
          detail: { nodeId: current.id, collectedAt: result.options?.collected_at }
        }));
        return status;
      });
  });

  find('#router-change-back').addEventListener('click', () => {
    view.preview = null;
    password.value = '';
    render(view);
    editorFields.operation.focus();
  });
  collect.addEventListener('click', () => {
    const nodeId = view.id;
    dialog.close();
    document.dispatchEvent(new CustomEvent('router-configuration-collect', { detail: { nodeId } }));
  });
  reload.addEventListener('click', () => load(view));
  close.addEventListener('click', () => dialog.close());
  dialog.addEventListener('cancel', event => {
    if (view?.applying) event.preventDefault();
  });
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    view = null;
    password.value = '';
  });

  window.routerChange = {
    open(id, name) {
      if (dialog.open) return;
      view = { id, options: null, editable: false, preview: null, applying: false,
        busy: '', notice: '', error: '' };
      find('#router-change-device').textContent = name;
      context.hidden = true;
      inventory.hidden = true;
      password.value = '';
      render(view);
      dialog.showModal();
      find('#router-change-title').focus();
      load(view);
    }
  };
})();
