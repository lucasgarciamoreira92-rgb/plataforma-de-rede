'use strict';

const byId = id => document.getElementById(id);
const viewport = byId('viewport');
const canvas = byId('edges');
const world = byId('world');
const ctx = canvas.getContext('2d');
const mapSelector = byId('map-selector');
const refreshButton = byId('refresh');
const editButton = byId('edit-map');
const search = byId('search');
const sitePicker = byId('site-picker');
const filterButtons = [...document.querySelectorAll('[data-filter]')];
const mapName = byId('map-name');
const nodeDialog = byId('node-dialog');
const linkDialog = byId('link-dialog');
const diagnosticsDialog = byId('diagnostics-dialog');
const guidePlatform = byId('guide-platform');
const nodeWidth = 148;
const nodeHeight = 62;
const statusLabels = { ok: 'Operacional', warning: 'Em alerta', critical: 'Crítico', unknown: 'Sem dados' };
const verificationLabels = { ok: 'OK', warning: 'Atenção', error: 'Erro', pending: 'Pendente' };
const configurationGuides = {
  routeros: [
    'Na tabela VLAN da bridge, confira o ID da VLAN e as portas tagged e untagged.',
    'Confira se o PVID da porta de acesso corresponde à VLAN esperada para o tráfego sem tag.'
  ],
  vrp: [
    'Confira o estado do enlace da interface ou do uplink envolvido.',
    'Confira o modo da porta, a VLAN de acesso ou as VLANs permitidas no trunk, e o PVID aplicável.'
  ],
  'huawei-olt': [
    'Confirme a porta PON e a ONU previstas. Confira registro, alarmes e leituras de potência óptica disponíveis.',
    'Confira o mapeamento da VLAN de serviço da ONU até o uplink.'
  ],
  fiberhome: [
    'Localize a PON e a ONU previstas. Confira registro, alarmes e leituras de potência óptica disponíveis.',
    'Confira a VLAN de serviço associada à ONU e seu encaminhamento pelo uplink.'
  ],
  acos: [
    'Use os itens correspondentes ao módulo em operação.',
    'Em CGNAT, confira a utilização do pool e a quantidade de sessões ativas.',
    'Em SLB, compare o estado do VIP com a saúde dos membros do service group.'
  ]
};
const edgeColor = { ok: '#6aaea8', warning: '#daa24f', critical: '#e8797e', unknown: '#577698' };
let diagnosticsRun = 0;
const state = {
  maps: [], source: null, map: null, nodes: [], links: [], updatedAt: null,
  hosts: [], selected: null, selectedLink: null, previousNode: null, editLinkId: null,
  view: 'mapa', site: '', search: '', filter: 'all', editing: false, dirty: false,
  busy: false, saving: false, hostsLoading: false, hostRequest: 0,
  offsetX: 0, offsetY: 0, zoom: 1, fitZoom: 1, followingFit: true,
  nodeElements: new Map(), nodesById: new Map(), drag: null, ignoreClicksUntil: 0, frame: 0
};

function el(tag, className, content) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (content !== undefined) element.textContent = content;
  return element;
}

async function api(path, method = 'GET', body) {
  const options = { method, headers: { Accept: 'application/json' }, cache: 'no-store' };
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error('A resposta do servidor não pôde ser lida.');
  }
  if (!response.ok) throw new Error(data?.error || 'O servidor retornou HTTP ' + response.status + '.');
  return data;
}

function errorMessage(error) {
  return error instanceof TypeError ? 'Não foi possível conectar ao servidor local.' : error.message;
}

function showError(message = '', warning = false) {
  const banner = byId('error');
  banner.textContent = message;
  banner.classList.toggle('is-warning', warning);
  banner.hidden = !message;
}

function statusOf(value) {
  return Object.hasOwn(statusLabels, value) ? value : 'unknown';
}
function norm(value) {
  return String(value ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
}
function optionalText(value) {
  return typeof value === 'string' || typeof value === 'number' ? String(value) : '';
}
function positive(value, fallback) {
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
}
function clamp(value, min, max) {
  return Math.min(Math.max(value, min), Math.max(min, max));
}
function plurality(count, one, many) {
  return count + ' ' + (count === 1 ? one : many);
}

function normalizeVerification(checks) {
  if (!Array.isArray(checks)) return [];
  return checks.flatMap(check => {
    const title = optionalText(check?.title).trim();
    if (!title) return [];
    const state = Object.hasOwn(verificationLabels, check.state) ? check.state : 'pending';
    return [{ title, state, detail: optionalText(check.detail) }];
  });
}

function renderVerification(list, checks) {
  list.replaceChildren(...checks.map(check => {
    const item = el('li', 'verification-item');
    const heading = el('div', 'verification-heading');
    heading.append(el('strong', 'verification-title', check.title),
      el('span', 'verification-state verification-' + check.state, verificationLabels[check.state]));
    item.append(heading);
    if (check.detail) item.append(el('p', 'verification-detail', check.detail));
    return item;
  }));
}

async function runDiagnostics() {
  const run = ++diagnosticsRun;
  const refresh = byId('diagnostics-refresh');
  const status = byId('diagnostics-status');
  const error = byId('diagnostics-error');
  const list = byId('diagnostics-checks');
  refresh.disabled = true;
  status.textContent = 'Verificando acesso ao Zabbix…';
  error.textContent = '';
  error.hidden = true;
  list.setAttribute('aria-busy', 'true');
  list.replaceChildren();
  try {
    const data = await api('/api/diagnostics/zabbix');
    if (run !== diagnosticsRun) return;
    const checks = normalizeVerification(data?.checks);
    if (!checks.length) throw new Error('O servidor retornou uma verificação incompleta.');
    renderVerification(list, checks);
    status.textContent = 'Verificação concluída.';
  } catch (failure) {
    if (run !== diagnosticsRun) return;
    status.textContent = '';
    error.textContent = errorMessage(failure);
    error.hidden = false;
  } finally {
    if (run === diagnosticsRun) {
      refresh.disabled = false;
      list.setAttribute('aria-busy', 'false');
    }
  }
}

function renderConfigurationGuide() {
  const checks = Object.hasOwn(configurationGuides, guidePlatform.value) ? configurationGuides[guidePlatform.value] : [];
  byId('guide-checks').replaceChildren(...checks.map(check => el('li', '', check)));
}

function renderDeviceVerification(node, connections) {
  const checks = [...(node.verification ?? [])];
  if (!checks.length) {
    let detail = 'O servidor ainda não forneceu detalhes de verificação para este equipamento.';
    if (state.map?.editable && !node.host_id) {
      detail = 'Equipamento cadastrado manualmente. Os dados de monitoramento estão indisponíveis.';
    }
    checks.push({ title: 'Dados de monitoramento', state: 'pending', detail });
  }
  checks.push({
    title: 'Conexões no mapa',
    state: connections ? 'ok' : 'pending',
    detail: connections
      ? plurality(connections, 'conexão desenhada', 'conexões desenhadas') + ' na topologia.'
      : 'O mapa ainda não contém conexão para este equipamento.'
  });
  renderVerification(byId('device-verification'), checks);

  const guide = byId('configuration-guide');
  if (guide.dataset.deviceId !== node.id) {
    guide.dataset.deviceId = node.id;
    guide.open = false;
    guidePlatform.value = '';
    renderConfigurationGuide();
  }
}

function matchesSite(node) {
  return !state.site || node.site === state.site;
}

function matching(node) {
  return matchesSite(node) && (state.filter === 'all' || node.status === state.filter)
    && (!state.search || norm([node.name, node.type, node.vendor, node.model, node.site, node.detail].join(' ')).includes(state.search));
}

function visibleLinks() {
  if (!state.site) return state.links;
  return state.links.filter(link => matchesSite(state.nodesById.get(link.from)) && matchesSite(state.nodesById.get(link.to)));
}

function renderSites() {
  const sites = [...new Set(state.nodes.map(node => node.site).filter(Boolean))]
    .sort((a, b) => a.localeCompare(b, 'pt-BR'));
  if (!sites.includes(state.site)) state.site = '';
  sitePicker.replaceChildren(new Option('Todos os sites e POPs', ''), ...sites.map(site => new Option(site, site)));
  sitePicker.value = state.site;
  byId('site-filter').hidden = !sites.length;
}

function iconClass(type) {
  const kind = norm(type);
  if (/servidor|server|banco|storage/.test(kind)) return 'icon-server';
  if (/internet|nuvem|cloud|wan/.test(kind)) return 'icon-cloud';
  if (/router|roteador|gateway|firewall/.test(kind)) return 'icon-router';
  if (/mapa|network map/.test(kind)) return 'icon-map';
  return '';
}

function nodeDot(status) {
  const dot = el('span', 'dot dot-' + status);
  dot.setAttribute('aria-hidden', 'true');
  return dot;
}

function nodeButton(node) {
  const button = el('button', 'node node-' + node.status);
  button.type = 'button';
  button.dataset.nodeId = node.id;
  button.style.left = node.x + 'px';
  button.style.top = node.y + 'px';
  button.title = node.name + ' · ' + statusLabels[node.status];
  button.setAttribute('aria-label', node.name + ', ' + node.type + ', ' + statusLabels[node.status]);
  button.setAttribute('aria-pressed', String(state.selected === node.id));
  const icon = el('span', 'equipment-icon ' + iconClass(node.type));
  icon.setAttribute('aria-hidden', 'true');
  const copy = el('span', 'node-copy');
  copy.append(el('span', 'node-title', node.name), el('span', 'node-type', node.type));
  button.append(icon, copy);
  return button;
}

function syncNodeDisplay() {
  for (const node of state.nodes) {
    const button = state.nodeElements.get(node.id);
    if (!button) continue;
    button.hidden = !matchesSite(node);
    button.classList.toggle('is-muted', !matching(node) && state.selected !== node.id);
    button.setAttribute('aria-pressed', String(state.selected === node.id));
  }
  redraw();
}

function renderMapScope() {
  const hasNodes = state.nodes.some(matchesSite);
  byId('map-controls').hidden = !hasNodes;
  byId('link-count').textContent = state.map ? plurality(visibleLinks().length, 'conexão', 'conexões') : '';
  if (state.map) showMapMessage(hasNodes ? '' : 'O mapa está vazio.', !state.nodes.length && state.map.editable);
}

function showMapMessage(text = '', allowAdd = false) {
  byId('viewport-message').hidden = !text;
  byId('viewport-message-text').textContent = text;
  byId('empty-add').hidden = !allowAdd;
}

function renderWorld() {
  state.nodesById = new Map(state.nodes.map(node => [node.id, node]));
  state.nodeElements.clear();
  const fragment = document.createDocumentFragment();
  for (const node of state.nodes) {
    const button = nodeButton(node);
    fragment.append(button);
    state.nodeElements.set(node.id, button);
  }
  world.replaceChildren(fragment);
  renderMapScope();
  syncNodeDisplay();
}

function renderSummary() {
  if (!state.map) return;
  const nodes = state.nodes.filter(matchesSite);
  const counts = { all: nodes.length, ok: 0, warning: 0, critical: 0, unknown: 0 };
  for (const node of nodes) counts[node.status]++;
  for (const button of filterButtons) {
    const filter = button.dataset.filter;
    byId('count-' + filter).textContent = counts[filter];
    button.setAttribute('aria-pressed', String(state.filter === filter));
  }
}

function rowButton(node, label, className = 'device-row') {
  const button = el('button', className);
  button.type = 'button';
  button.dataset.selectNode = node.id;
  const copy = el('span');
  copy.append(el('span', 'row-name', node.name), el('span', 'row-meta', label));
  button.append(nodeDot(node.status), copy);
  return button;
}

function linkRow(link, neighbor = null) {
  const a = state.nodesById.get(link.from);
  const b = state.nodesById.get(link.to);
  const button = el('button', 'neighbor-row');
  button.type = 'button';
  button.dataset.selectLink = link.id;
  const copy = el('span');
  const title = link.label || (neighbor ? neighbor.name : a.name + ' ↔ ' + b.name);
  const label = neighbor && link.label ? neighbor.name : [link.from_port || 'Porta não informada', link.to_port || 'Porta não informada'].join(' ↔ ');
  copy.append(el('span', 'row-name', title), el('span', 'row-meta', label));
  button.append(nodeDot(link.status), copy);
  const row = el('li');
  row.append(button);
  return row;
}

function renderInventory(items, total) {
  if (state.view !== 'inventario') return;
  byId('inventory-count').textContent = state.nodes.length ? items.length + ' de ' + total : '';
  byId('inventory-table-wrap').hidden = !items.length;
  const message = byId('inventory-state');
  message.hidden = Boolean(items.length);
  message.textContent = state.map
    ? state.nodes.length ? 'Nenhum equipamento corresponde aos filtros.' : 'O inventário está vazio. Você pode cadastrar equipamentos em Mapa.'
    : state.busy ? 'Carregando equipamentos…' : 'Inventário indisponível.';
  byId('inventory-rows').replaceChildren(...items.map(node => {
    const row = el('tr', state.selected === node.id ? 'is-selected' : '');
    const equipment = el('td');
    const button = el('button', 'inventory-name', node.name);
    button.type = 'button';
    button.dataset.selectNode = node.id;
    equipment.append(button, el('span', 'row-meta', node.type));
    const status = el('td');
    const badge = el('span', 'inventory-status');
    badge.append(nodeDot(node.status), el('span', '', statusLabels[node.status]));
    status.append(badge);
    row.append(equipment, el('td', '', [node.vendor, node.model].filter(Boolean).join(' · ') || '—'),
      el('td', '', node.site || '—'), status);
    return row;
  }));
}

function renderLinkDetail(link) {
  const from = state.nodesById.get(link.from);
  const to = state.nodesById.get(link.to);
  byId('link-detail-title').textContent = link.label || 'Conexão';
  byId('link-detail-meta').replaceChildren(nodeDot(link.status), el('span', '', statusLabels[link.status]));
  const endpoints = [['Origem', from, link.from_port], ['Destino', to, link.to_port]];
  byId('link-endpoints').replaceChildren(...endpoints.map(([role, node, port]) => {
    const row = el('li');
    row.append(el('span', 'connection-role', role), rowButton(node, port || 'Porta não informada', 'neighbor-row'));
    return row;
  }));
  byId('link-detail-actions').hidden = !state.editing;
  byId('edit-link').disabled = state.saving;
  byId('remove-link').disabled = state.saving;
}

function renderInspector() {
  const node = state.nodesById.get(state.selected);
  const selectedLink = state.links.find(link => link.id === state.selectedLink);
  const items = state.nodes.filter(matching);
  const total = state.nodes.filter(matchesSite).length;
  const showList = !node && !selectedLink && state.view === 'mapa';
  const emptyInventory = state.view === 'inventario' && !state.nodes.length;
  byId('inspector').hidden = emptyInventory;
  byId('inventory-view').classList.toggle('is-empty', emptyInventory);
  byId('filter-bar').hidden = !state.nodes.length;
  byId('device-list-section').hidden = !showList;
  byId('inventory-hint').hidden = Boolean(node || selectedLink || state.view !== 'inventario');
  byId('detail-section').hidden = !node;
  byId('link-detail-section').hidden = !selectedLink;
  renderInventory(items, total);
  if (selectedLink) return renderLinkDetail(selectedLink);
  if (node) {
    byId('detail-title').textContent = node.name;
    byId('detail-meta').replaceChildren(nodeDot(node.status), el('span', '', node.type + ' · ' + statusLabels[node.status]));
    byId('detail-text').textContent = node.detail;
    byId('detail-text').hidden = !node.detail;
    const fields = [['Marca', node.vendor], ['Modelo', node.model], ['Site / POP', node.site]].filter(([, value]) => value);
    byId('detail-fields').replaceChildren(...fields.flatMap(([label, value]) => [el('dt', '', label), el('dd', '', value)]));
    byId('detail-fields').hidden = !fields.length;
    byId('open-device-config').hidden = !node.config_ready || !window.deviceConfig?.open;
    byId('detail-actions').hidden = !state.editing;
    byId('remove-node').disabled = state.saving;

    const neighbors = state.links.filter(link => link.from === node.id || link.to === node.id);
    renderDeviceVerification(node, neighbors.length);
    const rows = neighbors.map(link => linkRow(link, state.nodesById.get(link.from === node.id ? link.to : link.from)));
    byId('neighbor-list').replaceChildren(...rows);
    byId('neighbor-state').hidden = Boolean(rows.length);
    return;
  }

  if (!showList) return;
  byId('result-count').textContent = state.map ? (items.length + ' de ' + total) : '';
  byId('device-list').replaceChildren(...items.map(item => {
    const li = el('li');
    li.append(rowButton(item, item.type + ' · ' + statusLabels[item.status]));
    return li;
  }));
  const message = byId('list-state');
  message.hidden = Boolean(items.length);
  message.textContent = !state.map ? 'Nenhum mapa carregado.'
    : state.nodes.length ? 'Nenhum equipamento corresponde à busca.' : 'O mapa está vazio.';
  const links = visibleLinks();
  byId('map-connections').hidden = !links.length;
  byId('connections-count').textContent = links.length;
  byId('map-link-list').replaceChildren(...links.map(link => linkRow(link)));
}

function renderToolbar() {
  const disabled = state.busy || state.saving;
  byId('map-picker').hidden = state.maps.length < 2;
  byId('verify-zabbix').hidden = state.source !== 'zabbix';
  mapSelector.disabled = disabled || !state.maps.length;
  refreshButton.disabled = disabled;
  refreshButton.setAttribute('aria-busy', String(state.busy));
  editButton.hidden = !state.map?.editable;
  editButton.disabled = disabled;
  editButton.textContent = state.editing ? 'Concluir edição' : 'Editar mapa';
  editButton.setAttribute('aria-pressed', String(state.editing));
  byId('editor-toolbar').hidden = !state.editing;
  viewport.classList.toggle('is-editing', state.editing);
  mapName.disabled = disabled;
  byId('add-node').disabled = disabled;
  byId('add-link').disabled = disabled || state.nodes.length < 2;
  byId('save-layout').disabled = disabled || !state.dirty;
  byId('empty-add').disabled = disabled;
  byId('editor-state').textContent = state.saving ? 'Salvando…'
    : state.dirty ? 'Alterações pendentes' : '';
}

function renderAll() {
  renderToolbar();
  renderSummary();
  renderWorld();
  renderInspector();
}

function selectNode(id, center = false, focus = true) {
  const node = state.nodesById.get(id);
  if (!node) return;
  if (!matchesSite(node)) {
    state.site = '';
    sitePicker.value = '';
    renderSummary();
    renderMapScope();
    fit();
  }
  state.selectedLink = null;
  state.previousNode = null;
  state.selected = id;
  syncNodeDisplay();
  renderInspector();
  if (center && state.view === 'mapa') {
    state.offsetX = viewport.clientWidth / 2 - node.x * state.zoom;
    state.offsetY = viewport.clientHeight / 2 - node.y * state.zoom;
    state.followingFit = false;
    redraw();
  }
  if (focus) {
    byId('detail-title').focus({ preventScroll: true });
    if (matchMedia('(max-width: 820px)').matches) {
      byId('detail-section').scrollIntoView({ block: 'nearest' });
    }
  }
}

function clearSelection() {
  state.selected = null;
  state.selectedLink = null;
  state.previousNode = null;
  syncNodeDisplay();
  renderInspector();
  focusEquipmentList();
}

function focusEquipmentList() {
  const target = state.nodes.length ? search
    : state.view === 'mapa' && state.map?.editable ? byId('empty-add')
    : byId('nav-' + state.view);
  target.focus({ preventScroll: true });
}

function selectLink(id) {
  if (!state.links.some(link => link.id === id)) return;
  state.previousNode = state.selected || state.previousNode;
  state.selected = null;
  state.selectedLink = id;
  syncNodeDisplay();
  renderInspector();
  byId('link-detail-title').focus({ preventScroll: true });
  if (matchMedia('(max-width: 820px)').matches) byId('link-detail-section').scrollIntoView({ block: 'nearest' });
}

function setView(view) {
  state.view = view;
  for (const page of ['mapa', 'inventario']) {
    const item = byId('nav-' + page);
    if (page === view) item.setAttribute('aria-current', 'page');
    else item.removeAttribute('aria-current');
  }
  const mapVisible = view === 'mapa';
  byId('page-title').textContent = mapVisible ? 'Mapa de rede' : 'Inventário';
  byId('map-view').hidden = !mapVisible;
  byId('inventory-view').hidden = mapVisible;
  renderInspector();
  if (mapVisible) {
    if (state.followingFit) fit();
    else redraw();
  }
}

function fit() {
  if (!state.map || !viewport.clientWidth || !viewport.clientHeight) return;
  const nodes = state.nodes.filter(matchesSite);
  let left = nodes.length ? Infinity : 0;
  let top = nodes.length ? Infinity : 0;
  let right = nodes.length ? -Infinity : state.map.width;
  let bottom = nodes.length ? -Infinity : state.map.height;
  for (const node of nodes) {
    left = Math.min(left, node.x - nodeWidth / 2);
    top = Math.min(top, node.y - nodeHeight / 2);
    right = Math.max(right, node.x + nodeWidth / 2);
    bottom = Math.max(bottom, node.y + nodeHeight / 2);
  }
  const width = viewport.clientWidth;
  const height = viewport.clientHeight;
  const padding = width > 580 ? 48 : 32;
  const scale = Math.min((width - padding) / Math.max(1, right - left),
                         (height - padding) / Math.max(1, bottom - top), 1.15);
  state.fitZoom = clamp(scale, .02, 1.15);
  state.zoom = state.fitZoom;
  state.offsetX = (width - (right - left) * state.zoom) / 2 - left * state.zoom;
  state.offsetY = (height - (bottom - top) * state.zoom) / 2 - top * state.zoom;
  state.followingFit = true;
  redraw();
}

function zoomAt(multiplier, x = viewport.clientWidth / 2, y = viewport.clientHeight / 2) {
  if (!state.nodes.length) return;
  const newZoom = clamp(state.zoom * multiplier, Math.min(.24, state.fitZoom), 2.8);
  if (newZoom === state.zoom) return;
  const mapX = (x - state.offsetX) / state.zoom;
  const mapY = (y - state.offsetY) / state.zoom;
  state.zoom = newZoom;
  state.offsetX = x - mapX * newZoom;
  state.offsetY = y - mapY * newZoom;
  state.followingFit = false;
  redraw();
}

function redraw() {
  if (state.frame) return;
  state.frame = requestAnimationFrame(() => {
    state.frame = 0;
    world.style.transform = 'translate(' + state.offsetX + 'px,' + state.offsetY + 'px) scale(' + state.zoom + ')';
    const displayed = Math.round(state.zoom * 100) + '%';
    if (byId('zoom-value').textContent !== displayed) byId('zoom-value').textContent = displayed;
    drawEdges();
  });
}

function linkSegment(link) {
  const a = state.nodesById.get(link.from);
  const b = state.nodesById.get(link.to);
  return {
    a, b,
    ax: a.x * state.zoom + state.offsetX, ay: a.y * state.zoom + state.offsetY,
    bx: b.x * state.zoom + state.offsetX, by: b.y * state.zoom + state.offsetY
  };
}

function linkAt(event) {
  if (event.target.closest('.node, .map-controls, .viewport-message')) return null;
  const { left, top } = viewport.getBoundingClientRect();
  const x = event.clientX - left;
  const y = event.clientY - top;
  let nearest = null;
  let distance = event.pointerType === 'touch' ? 12 : 7;
  for (const link of visibleLinks()) {
    const { ax, ay, bx, by } = linkSegment(link);
    const dx = bx - ax;
    const dy = by - ay;
    const lengthSquared = dx * dx + dy * dy;
    if (!lengthSquared) continue;
    const proportion = clamp(((x - ax) * dx + (y - ay) * dy) / lengthSquared, 0, 1);
    const gap = Math.hypot(x - ax - proportion * dx, y - ay - proportion * dy);
    const labelGap = link.label && (state.zoom >= .46 || state.selected === link.from || state.selected === link.to || state.selectedLink === link.id)
      && Math.abs(x - (ax + bx) / 2) < Math.min(92, link.label.length * 3.8 + 6)
      ? Math.abs(y - (ay + by) / 2 + 8) : Infinity;
    if (Math.min(gap, labelGap) >= distance) continue;
    distance = Math.min(gap, labelGap);
    nearest = link;
  }
  return nearest;
}

function drawEdges() {
  if (!ctx) return;
  const width = viewport.clientWidth;
  const height = viewport.clientHeight;
  const dpr = Math.min(devicePixelRatio || 1, 2);
  const pxWidth = Math.round(width * dpr);
  const pxHeight = Math.round(height * dpr);
  if (canvas.width !== pxWidth || canvas.height !== pxHeight) {
    canvas.width = pxWidth;
    canvas.height = pxHeight;
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);
  const labels = [];
  for (const link of visibleLinks()) {
    const { a, b, ax, ay, bx, by } = linkSegment(link);
    if (Math.max(ax, bx) < -35 || Math.min(ax, bx) > width + 35 ||
        Math.max(ay, by) < -35 || Math.min(ay, by) > height + 35) continue;

    const selected = state.selectedLink === link.id;
    const focused = selected || state.selected === link.from || state.selected === link.to;
    const alpha = focused ? 1 : matching(a) && matching(b) ? .85 : .3;
    ctx.globalAlpha = alpha;
    ctx.strokeStyle = selected ? '#a6caff' : edgeColor[link.status] || edgeColor.unknown;
    ctx.lineWidth = selected ? 3.4 : focused ? 2.2 : 1.55;
    ctx.setLineDash(link.status === 'critical' ? [5, 4] : []);
    ctx.beginPath();
    ctx.moveTo(ax, ay);
    ctx.lineTo(bx, by);
    ctx.stroke();
    if (link.label && (state.zoom >= .46 || focused)) {
      labels.push({ text: link.label, x: (ax + bx) / 2, y: (ay + by) / 2 - 8, alpha, focused });
    }
  }
  ctx.setLineDash([]);
  ctx.textBaseline = 'middle';
  ctx.textAlign = 'center';
  ctx.font = '600 ' + (state.zoom >= .7 ? 12 : 11) + 'px "Segoe UI", sans-serif';
  for (const label of labels) {
    ctx.globalAlpha = label.alpha;
    const display = label.text.length > 54 ? label.text.slice(0, 51) + '…' : label.text;
    const w = Math.min(ctx.measureText(display).width, 180) + 12;
    ctx.fillStyle = '#14243a';
    ctx.fillRect(label.x - w / 2, label.y - 8, w, 16);
    ctx.fillStyle = label.focused ? '#e9f4ff' : '#b4c7e0';
    ctx.fillText(display, label.x, label.y, 180);
  }
  ctx.globalAlpha = 1;
}

function applyTopology(data, preserveView = false) {
  if (!data?.map || !Array.isArray(data.nodes) || !Array.isArray(data.links)) {
    throw new Error('O servidor retornou um mapa incompleto.');
  }
  const listed = state.maps.find(map => map.id === String(data.map.id));
  state.map = {
    id: String(data.map.id),
    name: optionalText(data.map.name) || 'Mapa de rede',
    width: positive(data.map.width, 1000),
    height: positive(data.map.height, 620),
    editable: Boolean(data.map.editable || listed?.editable)
  };
  const knownIds = new Set();
  state.nodes = data.nodes.flatMap(node => {
    const id = optionalText(node.id);
    const x = Number(node.x);
    const y = Number(node.y);
    if (!id || knownIds.has(id) || !Number.isFinite(x) || !Number.isFinite(y)) return [];
    knownIds.add(id);
    return [{
      id, x, y, name: optionalText(node.name) || 'Equipamento',
      type: optionalText(node.type) || 'Equipamento',
      host_id: optionalText(node.host_id),
      status: statusOf(node.status), detail: optionalText(node.detail),
      vendor: optionalText(node.vendor), model: optionalText(node.model), site: optionalText(node.site),
      config_ready: node.config_ready === true,
      verification: normalizeVerification(node.verification)
    }];
  });
  state.links = data.links.flatMap(link => {
    const from = optionalText(link.from);
    const to = optionalText(link.to);
    return knownIds.has(from) && knownIds.has(to) && from !== to
      ? [{ id: optionalText(link.id) || from + '-' + to, from, to,
        label: optionalText(link.label), status: statusOf(link.status),
        from_port: optionalText(link.from_port), to_port: optionalText(link.to_port) }] : [];
  });
  if (!knownIds.has(state.selected)) state.selected = null;
  if (!state.links.some(link => link.id === state.selectedLink)) state.selectedLink = null;
  if (!knownIds.has(state.previousNode)) state.previousNode = null;
  state.source = data.source || state.source;
  state.updatedAt = data.updated_at;
  if (listed) {
    listed.name = state.map.name;
    const label = [...mapSelector.options].find(option => option.value === listed.id);
    if (label) label.textContent = listed.name;
  }
  mapSelector.value = state.map.id;
  byId('map-title').textContent = state.map.name;
  mapName.value = state.map.name;
  const source = byId('source');
  source.hidden = !state.source;
  source.textContent = state.source === 'zabbix' ? 'Zabbix' : 'Rede local';
  const date = new Date(state.updatedAt ?? '');
  byId('updated').textContent = Number.isNaN(date.getTime())
    ? 'Topologia carregada'
    : 'Atualizado em ' + date.toLocaleString('pt-BR', { dateStyle: 'short', timeStyle: 'short' });
  renderSites();
  renderAll();
  if (!preserveView) fit();
}

async function load(mapId, listMaps = false, preserveView = false) {
  if (state.busy || state.saving) return;
  state.busy = true;
  renderToolbar();
  showError();
  if (!state.map) renderInspector();
  try {
    let warning = '';
    if (listMaps) {
      const payload = await api('/api/maps');
      state.source = payload.source;
      warning = optionalText(payload.warning);
      state.maps = (Array.isArray(payload.maps) ? payload.maps : []).map(map => ({
        id: String(map.id), name: optionalText(map.name), editable: Boolean(map.editable)
      }));
      mapSelector.replaceChildren(...state.maps.map(map => new Option(map.name, map.id)));
    }
    const query = mapId ? '?map_id=' + encodeURIComponent(mapId) : '';
    const topology = await api('/api/topology' + query);
    state.dirty = false;
    applyTopology(topology, preserveView);
    if (!state.map.editable) state.editing = false;
    const advisory = optionalText(topology.warning) || warning;
    if (advisory) showError(advisory, true);
  } catch (error) {
    showError(errorMessage(error));
    if (state.map) {
      mapSelector.value = state.map.id;
    } else {
      byId('updated').textContent = 'Mapa indisponível';
      showMapMessage('Não foi possível carregar o mapa.');
    }
  } finally {
    state.busy = false;
    renderToolbar();
    if (!state.map) renderInspector();
  }
}

function allowDiscard() {
  return !state.dirty || confirm('Descartar as alterações ainda não salvas?');
}

function beginEdit() {
  if (!state.map?.editable || state.saving) return;
  state.editing = true;
  mapName.value = state.map.name;
  renderToolbar();
  renderInspector();
}

function markDirty() {
  state.dirty = true;
  renderToolbar();
}

async function save() {
  if (!state.editing || !state.dirty || state.saving || !state.map) return;
  const name = mapName.value.trim();
  if (!name) {
    showError('Informe um nome para o mapa.');
    mapName.focus();
    return;
  }
  state.saving = true;
  renderToolbar();
  renderInspector();
  showError();
  try {
    const data = await api('/api/layout', 'PUT', {
      map: { name, width: state.map.width, height: state.map.height },
      nodes: state.nodes.map(node => ({
        id: node.id, name: node.name, type: node.type,
        x: Math.round(node.x), y: Math.round(node.y),
        ...(node.host_id ? { host_id: node.host_id } : {}),
        ...(!node.host_id && node.detail ? { detail: node.detail } : {}),
        ...(node.vendor ? { vendor: node.vendor } : {}),
        ...(node.model ? { model: node.model } : {}),
        ...(node.site ? { site: node.site } : {})
      })),
      links: state.links.map(link => ({
        id: link.id, from: link.from, to: link.to, label: link.label,
        from_port: link.from_port, to_port: link.to_port
      }))
    });
    state.dirty = false;
    applyTopology(data, true);
    byId('updated').textContent = 'Mapa salvo agora';
    if (data.warning) showError(optionalText(data.warning), true);
  } catch (error) {
    showError(errorMessage(error));
  } finally {
    state.saving = false;
    renderToolbar();
    renderInspector();
  }
}

function uniqueId(prefix) {
  return prefix + '-' + (globalThis.crypto?.randomUUID?.() || Date.now() + '-' + Math.random().toString(36).slice(2, 10));
}

function nextPosition() {
  const width = state.map.width;
  const height = state.map.height;
  const cols = Math.max(1, Math.floor((width - 170) / 180) + 1);
  const rows = Math.max(1, Math.floor((height - 145) / 100) + 1);
  for (let i = 0; i < cols * rows; i++) {
    const x = clamp(105 + (i % cols) * 180, 45, width - 45);
    const y = clamp(76 + Math.floor(i / cols) * 100, 35, height - 35);
    if (!state.nodes.some(node => Math.abs(node.x - x) < 159 && Math.abs(node.y - y) < 74)) return { x, y };
  }
  return { x: width / 2, y: height / 2 };
}

function formError(id, value = '') {
  const message = byId(id);
  message.textContent = value;
  message.hidden = !value;
}

function updateNodeDialog() {
  const manual = byId('node-form').elements.origin.value === 'manual';
  byId('manual-fields').hidden = !manual;
  byId('host-fields').hidden = manual;
  byId('manual-name').required = manual;
  byId('confirm-node').disabled = !manual && (state.hostsLoading || !state.hosts.length);
}

async function openNodeDialog() {
  if (!state.map?.editable || state.saving) return;
  if (!state.editing) beginEdit();
  const form = byId('node-form');
  form.reset();
  formError('node-form-error');
  state.hosts = [];
  const zabbix = state.source === 'zabbix';
  byId('origin-fields').hidden = !zabbix;
  form.elements.origin.value = zabbix ? 'zabbix' : 'manual';
  state.hostsLoading = zabbix;
  const request = ++state.hostRequest;
  const picker = byId('host-select');
  picker.disabled = true;
  picker.replaceChildren(new Option('Carregando equipamentos…', ''));
  byId('host-status').textContent = '';
  updateNodeDialog();
  nodeDialog.showModal();
  if (!zabbix) return;
  try {
    const payload = await api('/api/hosts');
    if (request !== state.hostRequest) return;
    const inMap = new Set(state.nodes.map(node => node.host_id).filter(Boolean));
    state.hosts = (payload.hosts || []).filter(host => !inMap.has(String(host.id)));
    picker.replaceChildren(...state.hosts.map(host => new Option(host.name, String(host.id))));
    if (!state.hosts.length) {
      picker.replaceChildren(new Option('Nenhum equipamento disponível', ''));
      byId('host-status').textContent = 'Você pode cadastrar um elemento manual.';
    }
  } catch (error) {
    if (request !== state.hostRequest) return;
    picker.replaceChildren(new Option('Zabbix indisponível', ''));
    byId('host-status').textContent = errorMessage(error);
  } finally {
    if (request === state.hostRequest) {
      state.hostsLoading = false;
      picker.disabled = !state.hosts.length;
      updateNodeDialog();
    }
  }
}

function addNode(event) {
  event.preventDefault();
  const manual = byId('node-form').elements.origin.value === 'manual';
  const host = state.hosts.find(item => String(item.id) === byId('host-select').value);
  const name = manual ? byId('manual-name').value.trim() : optionalText(host?.name);
  if (!name) {
    formError('node-form-error', manual ? 'Informe o nome do equipamento.' : 'Selecione um equipamento.');
    return;
  }
  const node = {
    id: uniqueId('node'), name,
    type: manual ? byId('manual-type').value.trim() || 'Equipamento' : optionalText(host.type) || 'Equipamento',
    detail: manual ? byId('manual-detail').value.trim() : optionalText(host.detail),
    status: manual ? 'unknown' : statusOf(host.status),
    host_id: manual ? '' : String(host.id),
    ...nextPosition()
  };
  state.nodes.push(node);
  nodeDialog.close();
  markDirty();
  renderAll();
  if (state.nodes.length === 1) fit();
  else {
    const displayedX = node.x * state.zoom + state.offsetX;
    const displayedY = node.y * state.zoom + state.offsetY;
    if (displayedX < 0 || displayedY < 0 || displayedX > viewport.clientWidth || displayedY > viewport.clientHeight) fit();
  }
  selectNode(node.id, false, false);
}

function fillDestination() {
  const from = byId('link-from').value;
  const to = byId('link-to');
  const old = to.value;
  to.replaceChildren(...state.nodes.filter(node => node.id !== from).map(node => new Option(node.name, node.id)));
  if (Array.from(to.options).some(option => option.value === old)) to.value = old;
}

function openLinkDialog(link = null) {
  if (!state.editing || state.nodes.length < 2 || state.saving) return;
  const form = byId('link-form');
  form.reset();
  state.editLinkId = link?.id ?? null;
  byId('link-dialog-title').textContent = link ? 'Editar conexão' : 'Criar conexão';
  byId('confirm-link').textContent = link ? 'Aplicar alterações' : 'Criar conexão';
  formError('link-form-error');
  const from = byId('link-from');
  from.replaceChildren(...state.nodes.map(node => new Option(node.name, node.id)));
  if (link || state.selected) from.value = link?.from || state.selected;
  fillDestination();
  if (link) {
    byId('link-to').value = link.to;
    byId('link-label').value = link.label;
    byId('link-from-port').value = link.from_port;
    byId('link-to-port').value = link.to_port;
  }
  linkDialog.showModal();
}

function applyLink(event) {
  event.preventDefault();
  if (!state.editing || state.saving) return;
  const from = byId('link-from').value;
  const to = byId('link-to').value;
  if (!from || !to || from === to) {
    formError('link-form-error', 'Selecione dois equipamentos diferentes.');
    return;
  }
  const label = byId('link-label').value.trim();
  const fromPort = byId('link-from-port').value.trim();
  const toPort = byId('link-to-port').value.trim();
  const duplicate = state.links.some(link => link.id !== state.editLinkId && link.label === label && (
    (link.from === from && link.to === to && link.from_port === fromPort && link.to_port === toPort) ||
    (link.from === to && link.to === from && link.from_port === toPort && link.to_port === fromPort)
  ));
  if (duplicate) {
    formError('link-form-error', 'Essa conexão já está no mapa.');
    return;
  }
  const current = state.links.find(link => link.id === state.editLinkId);
  const fields = { from, to, label, from_port: fromPort, to_port: toPort };
  const link = current ? Object.assign(current, fields) : { id: uniqueId('link'), status: 'unknown', ...fields };
  if (!current) state.links.push(link);
  linkDialog.close();
  markDirty();
  renderAll();
  selectLink(link.id);
}

function removeLink() {
  if (!state.editing || state.saving || !state.selectedLink) return;
  state.links = state.links.filter(link => link.id !== state.selectedLink);
  const previous = state.previousNode;
  state.selectedLink = null;
  markDirty();
  renderAll();
  if (previous) selectNode(previous);
  else search.focus();
}

function removeNode() {
  const node = state.nodesById.get(state.selected);
  if (!state.editing || !node || state.saving) return;
  const count = state.links.filter(link => link.from === node.id || link.to === node.id).length;
  const suffix = count ? ' As conexões desse equipamento também serão removidas do mapa.' : '';
  if (!confirm('Remover ' + node.name + '?' + suffix)) return;
  state.nodes = state.nodes.filter(item => item.id !== node.id);
  state.links = state.links.filter(link => link.from !== node.id && link.to !== node.id);
  state.selected = null;
  markDirty();
  renderAll();
  focusEquipmentList();
}

function onPointerDown(event) {
  if (event.button !== 0 || state.drag || !state.nodes.length) return;
  if (event.target.closest('.map-controls, .viewport-message')) return;
  const nodeButton = event.target.closest('.node');
  if (nodeButton && (!state.editing || state.saving)) return;
  const node = nodeButton ? state.nodesById.get(nodeButton.dataset.nodeId) : null;
  state.drag = {
    pointer: event.pointerId, clientX: event.clientX, clientY: event.clientY,
    baseX: node ? node.x : state.offsetX, baseY: node ? node.y : state.offsetY, node, moved: false
  };
}

function onPointerMove(event) {
  const drag = state.drag;
  if (!drag || drag.pointer !== event.pointerId) return;
  const dx = event.clientX - drag.clientX;
  const dy = event.clientY - drag.clientY;
  if (!drag.moved && Math.hypot(dx, dy) < 4) return;
  if (!drag.moved) viewport.setPointerCapture(event.pointerId);
  drag.moved = true;
  viewport.classList.add('is-grabbing');
  if (drag.node) {
    drag.node.x = clamp(drag.baseX + dx / state.zoom, 0, state.map.width);
    drag.node.y = clamp(drag.baseY + dy / state.zoom, 0, state.map.height);
    const button = state.nodeElements.get(drag.node.id);
    button.style.left = drag.node.x + 'px';
    button.style.top = drag.node.y + 'px';
  } else {
    state.offsetX = drag.baseX + dx;
    state.offsetY = drag.baseY + dy;
    state.followingFit = false;
  }
  redraw();
}

function onPointerEnd(event) {
  const drag = state.drag;
  if (!drag || event.pointerId !== drag.pointer) return;
  state.drag = null;
  viewport.classList.remove('is-grabbing');
  if (drag.moved) state.ignoreClicksUntil = performance.now() + 100;
  if (drag.node && drag.moved) {
    markDirty();
    selectNode(drag.node.id, false, false);
  }
}

mapSelector.addEventListener('change', () => {
  if (!allowDiscard()) {
    mapSelector.value = state.map?.id ?? '';
    return;
  }
  state.editing = false;
  state.selected = null;
  state.selectedLink = null;
  state.previousNode = null;
  state.site = '';
  state.filter = 'all';
  state.search = '';
  search.value = '';
  load(mapSelector.value);
});

refreshButton.addEventListener('click', () => {
  if (allowDiscard()) load(state.map?.id, !state.maps.length, true);
});

editButton.addEventListener('click', () => {
  if (!state.editing) return beginEdit();
  if (!allowDiscard()) return;
  state.editing = false;
  if (state.dirty) load(state.map.id, false, true);
  else renderAll();
});

mapName.addEventListener('input', markDirty);
byId('add-node').addEventListener('click', openNodeDialog);
byId('empty-add').addEventListener('click', openNodeDialog);
byId('add-link').addEventListener('click', () => openLinkDialog());
byId('save-layout').addEventListener('click', save);
byId('remove-node').addEventListener('click', removeNode);
byId('close-detail').addEventListener('click', clearSelection);
byId('close-link-detail').addEventListener('click', () => {
  if (state.previousNode) selectNode(state.previousNode);
  else clearSelection();
});
byId('edit-link').addEventListener('click', () => {
  const link = state.links.find(item => item.id === state.selectedLink);
  if (link) openLinkDialog(link);
});
byId('remove-link').addEventListener('click', removeLink);
byId('open-device-config').addEventListener('click', () => {
  const node = state.nodesById.get(state.selected);
  if (node?.config_ready) window.deviceConfig?.open(node.id, node.name);
});

sitePicker.addEventListener('change', () => {
  state.site = sitePicker.value;
  const selected = state.nodesById.get(state.selected);
  if (selected && !matchesSite(selected)) state.selected = null;
  state.selectedLink = null;
  state.previousNode = null;
  renderSummary();
  renderMapScope();
  renderInspector();
  syncNodeDisplay();
  state.followingFit = true;
  fit();
});

search.addEventListener('input', () => {
  state.search = norm(search.value.trim());
  renderInspector();
  syncNodeDisplay();
});

for (const button of filterButtons) {
  button.addEventListener('click', () => {
    state.filter = state.filter === button.dataset.filter ? 'all' : button.dataset.filter;
    state.selected = null;
    state.selectedLink = null;
    state.previousNode = null;
    renderSummary();
    renderInspector();
    syncNodeDisplay();
  });
}

world.addEventListener('click', event => {
  const node = event.target.closest('[data-node-id]');
  if (node && performance.now() >= state.ignoreClicksUntil) selectNode(node.dataset.nodeId);
});
for (const key of ['device-list', 'neighbor-list', 'map-link-list', 'inventory-rows', 'link-endpoints']) {
  byId(key).addEventListener('click', event => {
    const row = event.target.closest('[data-select-node]');
    if (row) selectNode(row.dataset.selectNode, true);
    const link = event.target.closest('[data-select-link]');
    if (link) selectLink(link.dataset.selectLink);
  });
}

viewport.addEventListener('pointerdown', onPointerDown);
viewport.addEventListener('pointermove', event => {
  onPointerMove(event);
  viewport.classList.toggle('is-over-link', !state.drag && Boolean(linkAt(event)));
});
viewport.addEventListener('pointerup', onPointerEnd);
viewport.addEventListener('pointercancel', onPointerEnd);
viewport.addEventListener('lostpointercapture', onPointerEnd);
viewport.addEventListener('pointerleave', event => {
  if (state.drag && !state.drag.moved) onPointerEnd(event);
  viewport.classList.remove('is-over-link');
});
viewport.addEventListener('click', event => {
  if (performance.now() < state.ignoreClicksUntil) return;
  const link = linkAt(event);
  if (link) selectLink(link.id);
});
viewport.addEventListener('wheel', event => {
  if (!state.nodes.length || event.target.closest('.map-controls')) return;
  event.preventDefault();
  const { left, top } = viewport.getBoundingClientRect();
  zoomAt(event.deltaY > 0 ? .92 : 1.087, event.clientX - left, event.clientY - top);
}, { passive: false });

viewport.addEventListener('keydown', event => {
  if (event.target !== viewport || !state.nodes.length) return;
  const shifts = { ArrowLeft: [35, 0], ArrowRight: [-35, 0], ArrowUp: [0, 35], ArrowDown: [0, -35] };
  const shift = shifts[event.key];
  if (shift) {
    state.offsetX += shift[0];
    state.offsetY += shift[1];
    state.followingFit = false;
    redraw();
  } else if (event.key === '+' || event.key === '=') zoomAt(1.22);
  else if (event.key === '-') zoomAt(1 / 1.22);
  else if (event.key === '0') fit();
  else return;
  event.preventDefault();
});

byId('zoom-in').addEventListener('click', () => zoomAt(1.22));
byId('zoom-out').addEventListener('click', () => zoomAt(1 / 1.22));
byId('fit').addEventListener('click', fit);
new ResizeObserver(() => state.followingFit ? fit() : redraw()).observe(viewport);

byId('node-form').addEventListener('change', updateNodeDialog);
byId('node-form').addEventListener('submit', addNode);
byId('link-from').addEventListener('change', fillDestination);
byId('link-form').addEventListener('submit', applyLink);

byId('verify-zabbix').addEventListener('click', () => {
  diagnosticsDialog.showModal();
  runDiagnostics();
});
byId('diagnostics-refresh').addEventListener('click', runDiagnostics);
diagnosticsDialog.addEventListener('close', () => {
  if (!diagnosticsDialog.open) diagnosticsRun += 1;
});
guidePlatform.addEventListener('change', renderConfigurationGuide);

for (const close of document.querySelectorAll('[data-close]')) {
  close.addEventListener('click', () => byId(close.dataset.close).close());
}

window.addEventListener('beforeunload', event => {
  if (state.dirty) {
    event.preventDefault();
    event.returnValue = '';
  }
});

window.addEventListener('hashchange', () => {
  const view = location.hash.slice(1);
  if (view === 'mapa' || view === 'inventario') setView(view);
  else if (!view) setView('mapa');
});

load(null, true);
setView(location.hash === '#inventario' ? 'inventario' : 'mapa');
