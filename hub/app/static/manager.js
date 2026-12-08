/* CANE-IT · Administrador de servicios (app de escritorio) */
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const toast = (m, err=false) => { const el = $('toast'); el.textContent = m; el.className = 'toast show' + (err ? ' error' : ''); setTimeout(() => el.className = 'toast', 4500); };
  const badge = (s) => ({running:'green', stopped:'red', missing:'gray', unavailable:'gray', starting:'amber', stopping:'amber'}[s] || 'gray');
  let busy = false;

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (options.body) headers.set('Content-Type', 'application/json');
    const r = await fetch(path, {...options, headers, credentials: 'same-origin'});
    const body = (r.headers.get('content-type') || '').includes('json') ? await r.json() : await r.text();
    if (!r.ok) throw new Error((body && body.detail) || `Error HTTP ${r.status}`);
    return body;
  }

  const CONFIRM = {
    stop: (s) => s.key === 'api' ? 'Se detendrá CANE-IT: el portal y la app móvil dejarán de funcionar hasta que lo inicies de nuevo. ¿Continuar?' : `¿Detener «${s.title}»?`,
    restart: (s) => `¿Reiniciar «${s.title}»? Habrá unos segundos sin servicio.`,
    uninstall: (s) => s.key === 'api' ? 'Se quitará el servicio de Windows de CANE-IT. Los datos y el programa se conservan y puedes volver a instalarlo con «Instalar». ¿Continuar?' : `¿Desinstalar «${s.title}»?`,
  };

  function ownCard(s) {
    const missing = s.state === 'missing', running = s.state === 'running', unavailable = s.state === 'unavailable';
    const btn = (action, label, cls = 'btn-secondary') => `<button class="btn ${cls}" data-key="${esc(s.key)}" data-action="${action}">${label}</button>`;
    let actions = '';
    if (!unavailable) {
      if (missing) actions = btn('install', 'Instalar servicio', 'btn-primary');
      else {
        actions = (running ? btn('stop', 'Detener') + btn('restart', 'Reiniciar') : btn('start', 'Iniciar', 'btn-primary'))
          + `<select data-key="${esc(s.key)}" data-action="start-type" title="Tipo de inicio">${['auto','manual','disabled'].map(m => `<option value="${m}" ${s.start_type === m ? 'selected' : ''}>${{auto:'Inicio automático',manual:'Inicio manual',disabled:'Deshabilitado'}[m]}</option>`).join('')}</select>`
          + '<span class="sep"></span>' + btn('uninstall', 'Desinstalar', 'btn-danger');
      }
    }
    return `<div class="service-card"><div class="service-head"><div><h4>${esc(s.title)}</h4><p class="hint">${esc(s.description)}</p></div><span class="badge ${badge(s.state)}">${esc(s.label)}</span></div>
      <dl class="kv"><dt>Servicio de Windows</dt><dd><code>${esc(s.name)}</code></dd>${s.pid ? `<dt>Proceso</dt><dd>${s.pid}</dd>` : ''}${s.start_label ? `<dt>Inicio</dt><dd>${esc(s.start_label)}</dd>` : ''}${s.key==='api'&&s.ready_seconds!=null?`<dt>Último arranque</dt><dd>${Number(s.ready_seconds).toLocaleString('es-MX')} s</dd>`:''}${s.key === 'tunnel' ? `<dt>Token</dt><dd>${s.token_configured ? 'Guardado' : 'Sin configurar'}</dd>` : ''}</dl>
      <div class="svc-actions">${actions || '<span class="hint">Solo disponible en Windows.</span>'}</div></div>`;
  }

  function relatedRow(s) {
    const running = s.state === 'running';
    const b = (a, l) => `<button class="btn btn-secondary btn-small" data-key="${esc(s.key)}" data-action="${a}">${l}</button>`;
    return `<tr><td><b>${esc(s.title)}</b></td><td><code>${esc(s.name)}</code></td><td><span class="badge ${badge(s.state)}">${esc(s.label)}</span></td><td>${esc(s.start_label || '')}</td><td class="employee-actions">${running ? b('restart', 'Reiniciar') + b('stop', 'Detener') : b('start', 'Iniciar')}</td></tr>`;
  }

  let services = [];
  async function load() {
    if (busy || (document.activeElement && document.activeElement.tagName === 'SELECT')) return;
    try {
      const o = await api('/api/overview');
      services = o.services;
      $('mgr-meta').innerHTML = `Equipo <b>${esc(o.computer)}</b> · versión <b>${esc(o.version)}</b>${o.disk ? ` · ${o.disk.free_gb} GB libres` : ''}<br>Datos: ${esc(o.data_dir)}`;
      $('mgr-notice').innerHTML = o.windows ? '' : '<div class="notice amber">Este equipo no es Windows: solo se muestran los datos.</div>';
      $('own').innerHTML = services.filter(s => !s.related).map(ownCard).join('');
      const rel = services.filter(s => s.related);
      $('related-wrap').classList.toggle('hidden', !rel.length);
      $('related').innerHTML = rel.map(relatedRow).join('');
    } catch (err) { toast(err.message, true); }
  }

  async function run(key, action, extra = {}) {
    const s = services.find(x => x.key === key) || {key, title: key};
    if (CONFIRM[action] && !confirm(CONFIRM[action](s))) { load(); return; }
    if (action === 'install' && key === 'tunnel' && !s.token_configured && !extra.token) { askToken(); return; }
    busy = true;
    document.querySelectorAll('[data-action]').forEach(b => b.disabled = true);
    toast(`${{start:'Iniciando',stop:'Deteniendo',restart:'Reiniciando',install:'Instalando',uninstall:'Desinstalando','start-type':'Guardando'}[action] || 'Procesando'} «${s.title}»…`);
    try { const r = await api(`/api/services/${encodeURIComponent(key)}/${action}`, {method: 'POST', body: JSON.stringify(extra)}); toast(`«${s.title}»: ${r.label || 'listo'}.`); }
    catch (err) { toast(err.message, true); }
    finally { busy = false; await load(); }
  }

  function askToken() {
    $('token-modal').classList.remove('hidden'); $('token-input').value = ''; $('token-input').focus();
  }
  $('token-cancel').addEventListener('click', () => $('token-modal').classList.add('hidden'));

  let resetTarget = null;
  async function loadAccounts() {
    const body = $('accounts');
    try {
      const rows = await api('/api/accounts');
      body.innerHTML = rows.length ? rows.map(a => `<tr><td><strong>${esc(a.full_name)}</strong><br><span class="hint">${esc(a.username)}</span></td>
        <td>${a.is_admin ? 'Administrador' : 'Usuario del panel'}</td><td><span class="badge ${a.totp_enabled ? 'green' : 'gray'}">${a.totp_enabled ? 'Activa' : 'Sin configurar'}</span></td>
        <td><span class="badge ${a.active ? 'green' : 'red'}">${a.active ? 'Activa' : 'Inactiva'}</span></td>
        <td class="actions"><button class="btn btn-secondary" data-reset="${a.id}" data-name="${esc(a.username)}">Restablecer…</button></td></tr>`).join('')
        : '<tr><td colspan="5" class="empty">Aún no hay cuentas del panel. Termina el asistente de instalación.</td></tr>';
      body.querySelectorAll('[data-reset]').forEach(b => b.addEventListener('click', () => {
        resetTarget = Number(b.dataset.reset); $('reset-title').textContent = `Restablecer «${b.dataset.name}»`;
        $('reset-result').innerHTML = ''; $('reset-pass').checked = true; $('reset-2fa').checked = false; $('reset-ok').disabled = false;
        $('reset-modal').classList.remove('hidden');
      }));
    } catch (err) { body.innerHTML = `<tr><td colspan="5" class="empty">${esc(err.message)}</td></tr>`; }
  }
  $('reset-cancel').addEventListener('click', () => { $('reset-modal').classList.add('hidden'); $('reset-result').innerHTML = ''; });
  $('reset-ok').addEventListener('click', async () => {
    try {
      const r = await api(`/api/accounts/${resetTarget}/reset`, {method: 'POST', body: JSON.stringify({password: $('reset-pass').checked, two_factor: $('reset-2fa').checked})});
      $('reset-ok').disabled = true;
      $('reset-result').innerHTML = r.temporary_password
        ? `<div class="notice green"><p>Contraseña temporal de <strong>${esc(r.username)}</strong>:</p><p class="temp-pass"><code>${esc(r.temporary_password)}</code></p><p class="hint">Entrégala en persona. Al iniciar sesión se pedirá cambiarla.</p></div>`
        : `<div class="notice green"><p>Listo. «${esc(r.username)}» configurará de nuevo la verificación en dos pasos al iniciar sesión.</p></div>`;
      loadAccounts();
    } catch (err) { toast(err.message, true); }
  });
  loadAccounts();
  $('restore-open').addEventListener('click', () => { $('restore-result').innerHTML = ''; $('restore-pass').value = ''; $('restore-file').value = ''; $('restore-ok').disabled = false; $('restore-modal').classList.remove('hidden'); });
  $('restore-cancel').addEventListener('click', () => $('restore-modal').classList.add('hidden'));
  $('restore-ok').addEventListener('click', async () => {
    const file = $('restore-file').files[0], pass = $('restore-pass').value;
    if (!file || !pass) { toast('Elige el archivo y escribe su contraseña.', true); return; }
    const btn = $('restore-ok'); btn.disabled = true; btn.textContent = 'Verificando y restaurando…';
    try {
      const form = new FormData(); form.append('file', file); form.append('password', pass);
      const r = await fetch('/api/restore-full', {method: 'POST', body: form, credentials: 'same-origin'});
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(body.detail || `Error HTTP ${r.status}`);
      $('restore-result').innerHTML = `<div class="notice green"><p>Respaldo del ${esc(new Date(body.restored_from).toLocaleString('es-MX'))} (versión ${esc(body.app_version)}, ${esc(body.files)} archivos) restaurado. CANE-IT se inició de nuevo.</p><p class="hint">Lo que había antes quedó en <code>${esc(body.previous)}</code>.</p></div>`;
      load();
    } catch (err) { toast(err.message, true); btn.disabled = false; }
    finally { btn.textContent = 'Verificar y restaurar'; }
  });
  $('token-ok').addEventListener('click', () => { const t = $('token-input').value.trim(); if (!t) return; $('token-modal').classList.add('hidden'); run('tunnel', 'install', {token: t}); });

  document.addEventListener('click', e => {
    const b = e.target.closest('button[data-action]'); if (b) run(b.dataset.key, b.dataset.action);
    const o = e.target.closest('[data-open]'); if (o) api(`/api/open/${o.dataset.open}`, {method: 'POST'}).catch(err => toast(err.message, true));
  });
  document.addEventListener('change', e => { const s = e.target.closest('select[data-action="start-type"]'); if (s) run(s.dataset.key, 'start-type', {mode: s.value}); });
  $('refresh').addEventListener('click', load);

  async function loadLog() {
    try {
      const r = await api(`/api/logs/${$('log-source').value}?lines=300`);
      const el = $('log'); const bottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 30;
      el.textContent = r.lines.join('\n') || 'Sin registros todavía.';
      if (bottom) el.scrollTop = el.scrollHeight;
    } catch (err) { $('log').textContent = err.message; }
  }
  $('log-source').addEventListener('change', () => { loadLog().then(() => { $('log').scrollTop = $('log').scrollHeight; }); });

  setInterval(() => api('/api/ping', {method: 'POST'}).catch(() => {}), 5000);
  setInterval(() => { load(); if ($('log-live').checked) loadLog(); }, 4000);
  api('/api/ping', {method: 'POST'}).catch(() => {});
  load(); loadLog().then(() => { $('log').scrollTop = $('log').scrollHeight; });
})();
