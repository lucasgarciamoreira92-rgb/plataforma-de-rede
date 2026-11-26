(() => {
  'use strict';

  const endpoint = '/api/device/config';
  const sections = [
    ['vlans', 'VLANs'], ['interfaces', 'Interfaces'], ['addresses', 'IPs'], ['routes', 'Rotas']
  ];
  const operationNames = { create: 'criação', update: 'edição', delete: 'remoção' };
  const dialog = document.createElement('dialog');
  dialog.className = 'device-config-dialog';
  dialog.setAttribute('aria-labelledby', 'device-config-title');
  dialog.setAttribute('aria-describedby', 'device-config-context');
  dialog.innerHTML = `
    <header class="device-config-header">
      <div>
        <h2 id="device-config-title">Configuração do equipamento</h2>
        <p class="device-config-device" id="device-config-device"></p>
        <p class="subtle" id="device-config-context">Revise as alterações antes de aplicar.</p>
      </div>
      <button type="button" class="dialog-close" aria-label="Fechar configuração">×</button>
    </header>
    <div class="device-config-main">
      <div class="device-config-tabs" role="tablist" aria-label="Seções da configuração"></div>
      <div class="device-config-scroll">
        <p class="device-config-error" role="alert" tabindex="-1" hidden></p>
        <div id="device-config-panel" role="tabpanel" tabindex="0"></div>
      </div>
    </div>
    <footer class="device-config-footer">
      <p class="device-config-status subtle" role="status"></p>
      <div class="device-config-actions"></div>
    </footer>`;
  document.body.append(dialog);

  const tabs = dialog.querySelector('.device-config-tabs');
  const panel = dialog.querySelector('#device-config-panel');
  const device = dialog.querySelector('#device-config-device');
  const errorBox = dialog.querySelector('.device-config-error');
  const status = dialog.querySelector('.device-config-status');
  const actions = dialog.querySelector('.device-config-actions');
  const closeButton = dialog.querySelector('.dialog-close');
  let view;

  function el(tag, className, content) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (content !== undefined) element.textContent = content;
    return element;
  }

  function button(text, className, handler) {
    const control = el('button', className, text);
    control.type = 'button';
    if (handler) control.addEventListener('click', handler);
    return control;
  }

  const tabButtons = sections.map(([name, title]) => {
    const control = button(title, 'device-config-tab', () => selectTab(name));
    control.id = `device-config-tab-${name}`;
    control.dataset.section = name;
    control.setAttribute('role', 'tab');
    control.setAttribute('aria-controls', panel.id);
    tabs.append(control);
    return control;
  });

  tabs.addEventListener('keydown', event => {
    const index = tabButtons.indexOf(event.target);
    if (index < 0 || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const last = tabButtons.length - 1;
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? last :
      (index + (event.key === 'ArrowRight' ? 1 : last)) % tabButtons.length;
    tabButtons[next].click();
  });

  closeButton.addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => {
    if (!dialog.open) view = null;
  });

  async function request(url, method = 'GET', body) {
    let response;
    try {
      response = await fetch(url, {
        method,
        cache: 'no-store',
        ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {})
      });
    } catch {
      throw new Error('Não foi possível conectar ao mapa local.');
    }
    const result = await response.json().catch(() => null);
    if (!response.ok || !result || typeof result !== 'object') {
      const error = new Error(typeof result?.error === 'string' ? result.error :
        'O mapa local não conseguiu concluir a operação.');
      error.status = response.status;
      throw error;
    }
    return result;
  }

  function updateFeedback(current) {
    errorBox.hidden = !current.error;
    errorBox.textContent = current.error;
    status.textContent = current.busy || current.notice;
    panel.setAttribute('aria-busy', String(Boolean(current.busy)));
    for (const control of dialog.querySelectorAll('.device-config-main button, .device-config-footer button, input, select')) {
      control.disabled = Boolean(current.busy) ||
        (current.conflict && control.hasAttribute('data-config-write'));
    }
  }

  async function run(current, statusText, perform, onSuccess) {
    if (current.busy) return;
    current.busy = statusText;
    current.error = '';
    current.notice = '';
    updateFeedback(current);
    try {
      const result = await perform();
      if (view !== current || !dialog.open) return;
      onSuccess(result);
    } catch (error) {
      if (view !== current || !dialog.open) return;
      current.conflict = current.conflict || error.status === 409;
      current.error = current.conflict ? 'A configuração mudou. Atualize os dados e revise a alteração novamente.' : error.message;
      current.focus = '.device-config-error';
    } finally {
      if (view === current && dialog.open) {
        current.busy = '';
        render(current, true);
      }
    }
  }

  function load(current) {
    if (!current.data) panel.replaceChildren(el('p', 'subtle', 'Carregando configuração…'));
    return run(current, 'Carregando configuração…',
      () => request(`${endpoint}?${new URLSearchParams({ node_id: current.id })}`),
      result => {
        current.data = result;
        current.conflict = false;
        current.step = 'browse';
        current.focus = '#device-config-tab-' + current.tab;
      });
  }

  function selectTab(name) {
    if (view.busy || view.tab === name) return;
    view.tab = name;
    view.step = 'browse';
    view.error = view.conflict ? view.error : '';
    view.focus = '#device-config-tab-' + name;
    render(view, true);
  }

  function heading(text, focusable = false) {
    const title = el('h3', 'device-config-section-title', text);
    if (focusable) title.tabIndex = -1;
    return title;
  }

  function writable(control) {
    control.setAttribute('data-config-write', '');
    return control;
  }

  function vlanFields(vlan, includeName = false) {
    const fields = el('dl', 'device-config-fields');
    if (includeName) fields.append(el('dt', '', 'ID'), el('dd', '', vlan.id),
      el('dt', '', 'Nome'), el('dd', '', vlan.name));
    fields.append(el('dt', '', 'Com tag'), el('dd', '', vlan.tagged.join(', ') || 'Nenhuma'),
      el('dt', '', 'Sem tag'), el('dd', '', vlan.untagged.join(', ') || 'Nenhuma'));
    return fields;
  }

  function beginVlan(current, original) {
    current.step = 'edit';
    current.original = original;
    current.draft = original || { id: '', name: '', tagged: [], untagged: [] };
    current.error = '';
    current.focus = original ? '#device-config-vlan-name' : '#device-config-vlan-id';
    render(current, true);
  }

  function renderVlans(current) {
    const toolbar = el('div', 'device-config-toolbar');
    toolbar.append(heading('VLANs configuradas'),
      writable(button('Nova VLAN', 'primary', () => beginVlan(current, null))));
    panel.append(toolbar);
    if (!current.data.vlans.length) {
      panel.append(el('p', 'device-config-empty', 'Nenhuma VLAN cadastrada.'));
      return;
    }
    const list = el('ul', 'device-config-vlans');
    for (const vlan of current.data.vlans) {
      const item = el('li', 'device-config-vlan');
      const title = el('div', 'device-config-vlan-name');
      title.append(el('span', 'device-config-vlan-number', `VLAN ${vlan.id}`), el('strong', '', vlan.name));
      const details = el('div', 'device-config-vlan-details');
      details.append(title, vlanFields(vlan));
      const controls = el('div', 'device-config-vlan-controls');
      const edit = writable(button('Editar', 'secondary', () => beginVlan(current, vlan)));
      edit.setAttribute('aria-label', `Editar VLAN ${vlan.id}`);
      const remove = writable(button('Remover', 'danger', () => preview(current, 'delete', vlan.id)));
      remove.setAttribute('aria-label', `Remover VLAN ${vlan.id}`);
      controls.append(edit, remove);
      item.append(details, controls);
      list.append(item);
    }
    panel.append(list);
  }

  const dataViews = {
    interfaces: { title: 'Interfaces do equipamento', columns: ['Interface', 'Descrição'],
      values: item => [item.name, item.description || '—'], empty: 'Nenhuma interface cadastrada.' },
    addresses: { title: 'Endereços IP', columns: ['Endereço', 'Interface'],
      values: item => [item.address, item.interface], empty: 'Nenhum endereço IP cadastrado.' },
    routes: { title: 'Rotas configuradas', columns: ['Destino', 'Gateway'],
      values: item => [item.destination, item.gateway], empty: 'Nenhuma rota cadastrada.' }
  };

  function renderTable(current) {
    const config = dataViews[current.tab];
    const rows = current.data[current.tab];
    panel.append(heading(config.title));
    if (!rows.length) {
      panel.append(el('p', 'device-config-empty', config.empty));
      return;
    }
    const table = el('table', 'device-config-table');
    table.append(el('caption', 'sr-only', config.title));
    const header = table.createTHead().insertRow();
    for (const name of config.columns) {
      const column = el('th', '', name);
      column.scope = 'col';
      header.append(column);
    }
    const content = table.createTBody();
    for (const row of rows) {
      const line = content.insertRow();
      for (const value of config.values(row)) line.append(el('td', '', value));
    }
    panel.append(table);
  }

  function field(labelText, input) {
    const label = el('label', 'device-config-field');
    label.append(el('span', '', labelText), input);
    return label;
  }

  function renderEditor(current) {
    panel.append(heading(current.original ? `Editar VLAN ${current.original.id}` : 'Nova VLAN'));
    const form = el('form', 'device-config-form');
    form.id = 'device-config-vlan-form';
    const id = el('input');
    Object.assign(id, { id: 'device-config-vlan-id', type: 'number', min: 1, max: 4094, step: 1,
      value: current.draft.id, required: !current.original, readOnly: Boolean(current.original) });
    const name = el('input');
    Object.assign(name, { id: 'device-config-vlan-name', type: 'text', maxLength: 64, value: current.draft.name, required: true,
      autocomplete: 'off' });
    const inputs = el('div', 'device-config-form-fields');
    inputs.append(field('ID da VLAN', id), field('Nome da VLAN', name));
    form.append(inputs);
    const ports = el('fieldset', 'device-config-ports');
    ports.append(el('legend', '', 'Portas da VLAN'));
    const selectors = current.data.interfaces.map(interfaceInfo => {
      const select = el('select');
      select.setAttribute('aria-label', `Modo da porta ${interfaceInfo.name}`);
      for (const [value, label] of [['', 'Sem vínculo'], ['tagged', 'Com tag'], ['untagged', 'Sem tag']]) {
        const option = el('option', '', label);
        option.value = value;
        select.append(option);
      }
      select.value = current.draft.tagged.includes(interfaceInfo.name) ? 'tagged' :
        current.draft.untagged.includes(interfaceInfo.name) ? 'untagged' : '';
      const port = el('label', 'device-config-port');
      const description = el('span', 'device-config-port-name');
      description.append(el('strong', '', interfaceInfo.name));
      if (interfaceInfo.description) description.append(el('span', 'subtle', interfaceInfo.description));
      port.append(description, select);
      ports.append(port);
      return [interfaceInfo.name, select];
    });
    if (!selectors.length) ports.append(el('p', 'subtle', 'Nenhuma interface disponível.'));
    form.append(ports);
    panel.append(form);
    form.addEventListener('submit', event => {
      event.preventDefault();
      name.value = name.value.trim();
      if (current.conflict || !form.reportValidity()) return;
      const draft = { id: id.valueAsNumber, name: name.value, tagged: [], untagged: [] };
      for (const [port, select] of selectors) if (select.value) draft[select.value].push(port);
      current.draft = draft;
      preview(current, current.original ? 'update' : 'create', current.original?.id, draft);
    });
  }

  function preview(current, operation, previousId, vlan) {
    const payload = { node_id: current.id, revision: current.data.revision, operation };
    if (previousId !== undefined) payload.vlan_id = previousId;
    if (vlan) payload.vlan = vlan;
    return run(current, 'Preparando revisão…', () => request(`${endpoint}/preview`, 'POST', payload), result => {
      current.review = result;
      current.payload = { ...payload, revision: result.revision, ...(result.after ? { vlan: result.after } : {}) };
      current.step = 'review';
      current.focus = '.device-config-section-title';
    });
  }

  function renderReview(current) {
    const { operation, before, after } = current.review;
    panel.append(heading(`Revisar ${operationNames[operation]} de VLAN`, true));
    const comparison = el('div', 'device-config-comparison');
    for (const [label, value, empty] of [['Antes', before, 'A VLAN ainda não existe.'],
      ['Depois', after, 'A VLAN será removida.']]) {
      const card = el('section', 'device-config-comparison-card');
      card.append(el('h4', '', label), value ? vlanFields(value, true) : el('p', 'subtle', empty));
      comparison.append(card);
    }
    panel.append(comparison);
  }

  function apply(current) {
    if (current.conflict) return;
    return run(current, 'Aplicando alteração…', () => request(endpoint, 'PUT', current.payload), result => {
      const { operation, vlan, vlan_id: previousId } = current.payload;
      const verb = { create: 'criada', update: 'atualizada', delete: 'removida' }[operation];
      current.data = result;
      current.step = 'browse';
      current.notice = `VLAN ${vlan?.id ?? previousId} ${verb}.`;
      current.focus = '#device-config-tab-vlans';
    });
  }

  function goBack(current) {
    current.step = current.step === 'review' && current.review.operation !== 'delete' ? 'edit' : 'browse';
    current.error = current.conflict ? current.error : '';
    current.focus = current.step !== 'edit' ? '#device-config-tab-vlans' :
      current.original ? '#device-config-vlan-name' : '#device-config-vlan-id';
    render(current, true);
  }

  function renderActions(current) {
    if (!current.data || current.conflict) {
      actions.append(button('Fechar', 'secondary', () => dialog.close()),
        button(current.data ? 'Atualizar configuração' : 'Tentar novamente', 'primary', () => load(current)));
    } else if (current.step === 'browse') {
      actions.append(button('Fechar', 'secondary', () => dialog.close()));
    } else {
      actions.append(button('Voltar', 'secondary', () => goBack(current)));
      if (current.step === 'edit') {
        const review = writable(button('Revisar', 'primary'));
        review.type = 'submit';
        review.setAttribute('form', 'device-config-vlan-form');
        actions.append(review);
      } else {
        actions.append(writable(button('Aplicar', 'primary', () => apply(current))));
      }
    }
  }

  function render(current, focus) {
    const model = [current.data?.vendor, current.data?.model].filter(Boolean).join(' ');
    device.textContent = model ? `${current.name} · ${model}` : current.name;
    for (const tab of tabButtons) {
      const selected = tab.dataset.section === current.tab;
      tab.setAttribute('aria-selected', String(selected));
      tab.tabIndex = selected ? 0 : -1;
      if (selected) panel.setAttribute('aria-labelledby', tab.id);
    }
    tabs.hidden = !current.data;
    panel.replaceChildren();
    actions.replaceChildren();
    if (!current.data) {
      panel.append(el('p', 'subtle', current.error ? 'Configuração indisponível.' : 'Carregando configuração…'));
    } else if (current.step === 'edit') {
      renderEditor(current);
    } else if (current.step === 'review') {
      renderReview(current);
    } else if (current.tab === 'vlans') {
      renderVlans(current);
    } else {
      renderTable(current);
    }
    renderActions(current);
    updateFeedback(current);
    if (focus && current.focus) dialog.querySelector(current.focus)?.focus();
  }

  window.deviceConfig = {
    open(nodeId, nodeName) {
      view = { id: String(nodeId), name: nodeName || 'Equipamento', tab: 'vlans', step: 'browse',
        data: null, busy: '', error: '', notice: '', conflict: false };
      render(view, false);
      if (!dialog.open) dialog.showModal();
      return load(view);
    }
  };
})();
