/* CANE-IT · Servicios y configuración (0.6.0). Uses window.CaneIT from app.js. */
(() => {
  const $ = (id) => document.getElementById(id);
  const C = () => window.CaneIT;
  const esc = (v) => C().esc(v);
  let tab = 'services';
  let logTimer = null;

  const TIMEZONES = ['America/Mexico_City','America/Chihuahua','America/Ciudad_Juarez','America/Monterrey','America/Tijuana','America/Hermosillo','America/Mazatlan','America/Cancun','America/Bogota','America/Lima','America/Guatemala','America/Santiago','America/Argentina/Buenos_Aires','America/New_York','America/Chicago','America/Denver','America/Los_Angeles','Europe/Madrid','UTC'];
  const FIELDS = {
    general: [
      {name:'app_timezone', label:'Zona horaria de los reportes', type:'select', options:TIMEZONES},
    ],
    rules: [
      {name:'max_gps_accuracy_m', label:'Precisión GPS máxima (m)', type:'number', help:'Se rechaza la checada si el teléfono reporta una precisión peor.'},
      {name:'duplicate_window_seconds', label:'Ventana anti-duplicado (s)', type:'number'},
      {name:'punch_sequence_enforced', label:'Exigir el orden entrada → comida → salida', type:'bool'},
      {name:'shift_max_hours', label:'Duración máxima de turno (h)', type:'number', help:'Si alguien olvida checar la salida, después de estas horas puede volver a checar la entrada.'},
      {name:'overtime_double_hours_week', label:'Horas extra dobles por semana', type:'number', help:'Las horas extra autorizadas de cada semana se pagan dobles hasta este número; las que pasen, triples. La Ley Federal del Trabajo marca 9.'},
      {name:'anomaly_max_speed_kmh', label:'Velocidad para marcar desplazamiento imposible (km/h)', type:'number'},
      {name:'anomaly_min_distance_m', label:'Distancia mínima para evaluar desplazamiento (m)', type:'number'},
      {name:'mobile_single_device', label:'Un solo teléfono por empleado', type:'bool'},
      {name:'mobile_refresh_token_days', label:'Días que la app permanece con sesión', type:'number'},
      {name:'photo_evidence_mode', label:'Foto de evidencia (selfie) al checar', type:'select', options:[['off','Desactivada'],['optional','Opcional: se acepta la checada aunque no haya foto'],['required','Obligatoria: sin foto no se acepta la checada']], help:'La app usa solo la cámara frontal (requiere la app 1.2.0). La foto va dentro de la firma del teléfono y se guarda cifrada en este servidor; BioStar X recibe la checada como siempre. Al activarla, los empleados vuelven a aceptar el aviso de privacidad.'},
      {name:'photo_evidence_retention_days', label:'Días que se guardan las fotos de evidencia', type:'number', help:'Después se borran solas (0 = no se borran). Cada foto pesa de 40 a 80 KB: 500 empleados con 4 checadas al día ocupan unos 9 GB cada 90 días.'},
    ],
    mobile: [
      {name:'mobile_connection_mode', label:'¿Cómo llegan los celulares al servidor?', type:'select', full:true, options:[['tunnel','Cloudflare Tunnel con dominio propio (recomendado: sin abrir puertos)'],['direct','IP pública o DNS dinámico con un puerto abierto en el router (no recomendado: expone el servidor a internet)'],['lan','Solo dentro de la red de la empresa (Wi-Fi)']]},
      {name:'mobile_public_url', label:'Dirección para la app', type:'text', placeholder:'https://asistencia.empresa.com', full:true, help:'Va dentro del código QR. Con Cloudflare es el «Public Hostname» del túnel; con IP pública, https://IP-o-dominio:puerto; en red local, https://IP-del-servidor:puerto.'},
      {name:'mobile_tunnel_app_only', label:'Por internet, responder solo a la app (el panel queda solo en la red local)', type:'bool', full:true},
      {name:'panel_allow_internet', label:'Permitir el panel de administración desde internet (no recomendado)', type:'bool', full:true, help:'Apagado, el panel y el inicio de sesión solo responden en la red de la empresa. La app siempre funciona.'},
      {name:'mobile_password_login', label:'Permitir que la app entre con usuario y contraseña (además del código QR)', type:'bool', full:true, help:'Apagado (recomendado), los teléfonos solo se activan con el código QR de un solo uso.'},
      {name:'mobile_require_device_auth', label:'Pedir huella, rostro o PIN del teléfono al checar', type:'bool', full:true, help:'Cada checada va firmada por una llave guardada en el chip del teléfono, que solo se usa después de la huella, el rostro o el PIN. Con esto activo, el servidor rechaza checadas sin esa firma: requiere la app 1.1.0 o posterior.'},
      {name:'mobile_invite_hours', label:'Vigencia del código de activación (horas)', type:'number', help:'De 1 a 168. Se recomienda 24.'},
      {name:'mobile_android_url', label:'Enlace de Google Play (opcional)', type:'text', placeholder:'https://play.google.com/store/apps/details?id=mx.caneit.asistencia', help:'Vacío: el correo ofrece la app para Android que incluye este servidor.'},
      {name:'mobile_ios_url', label:'Enlace de App Store (opcional)', type:'text', placeholder:'https://apps.apple.com/…'},
    ],
    privacy: [
      {name:'privacy_acceptance_required', label:'Exigir aceptación del aviso de privacidad', type:'bool'},
      {name:'location_retention_days', label:'Días que se guarda la ubicación exacta', type:'number'},
      {name:'rejected_attempt_retention_days', label:'Días que se guardan los intentos rechazados', type:'number'},
      {name:'gis_online_maps', label:'Mapas en línea (imágenes de OpenStreetMap)', type:'bool', help:'Desactivado, los mapas del panel se ven sin fondo y no se descarga nada de internet.'},
      {name:'gis_geocoding_enabled', label:'Búsqueda de direcciones (OpenStreetMap)', type:'bool', help:'Desactivada, las geocercas se ubican con «Usar mi ubicación», clic en el mapa o coordenadas.'},
      {name:'company_legal_name', label:'Razón social (responsable de los datos)', type:'text', full:true, help:'Aparece en el aviso de privacidad de tus empleados. Sin estos tres datos nadie puede aceptarlo ni checar.'},
      {name:'company_address', label:'Domicilio', type:'text', full:true},
      {name:'company_privacy_contact', label:'Correo o área para derechos ARCO', type:'text', full:true, placeholder:'privacidad@tuempresa.com'},
    ],
    legal: [
      {name:'platform_legal_name', label:'Razón social del proveedor', type:'text', full:true},
      {name:'platform_address', label:'Domicilio', type:'text', full:true},
      {name:'platform_contact_email', label:'Correo de contacto y privacidad', type:'text'},
      {name:'platform_hosting', label:'Proveedor de hospedaje', type:'text', placeholder:'Amazon Web Services, Inc.'},
      {name:'legal_acceptance_required', label:'Pedir a los usuarios del panel de cada empresa que acepten términos y aviso', type:'bool', full:true},
    ],
    backups: [
      {name:'backup_enabled', label:'Respaldo automático diario', type:'bool'},
      {name:'backup_hour', label:'Hora del respaldo (0 a 23)', type:'number'},
      {name:'backup_retention_days', label:'Días que se conservan', type:'number', help:'Siempre se conservan al menos los 3 más recientes.'},
      {name:'pg_dump_path', label:'Ruta de pg_dump.exe (solo PostgreSQL)', type:'text', placeholder:'C:\\Program Files\\PostgreSQL\\16\\bin\\pg_dump.exe'},
      {name:'backup_password', label:'Contraseña de respaldos completos', type:'password', help:'Con ella, el respaldo diario incluye base, llaves, certificado y configuración, cifrados. Guárdala fuera del servidor: sin ella no se puede restaurar.'},
      {name:'backup_copy_dir', label:'Carpeta de copia fuera del servidor (opcional)', type:'text', placeholder:'\\\\NAS\\Respaldos\\CANE-IT  o  E:\\Respaldos', help:'Unidad USB, NAS o carpeta compartida. El servicio de CANE-IT debe poder escribir ahí.'},
    ],
    alerts: [
      {name:'alert_webhook_url', label:'Webhook HTTPS (Teams, Slack o Google Chat)', type:'text', placeholder:'https://…', full:true},
      {name:'smtp_host', label:'Servidor SMTP', type:'text', placeholder:'smtp.office365.com'},
      {name:'smtp_port', label:'Puerto SMTP', type:'number', help:'587 con STARTTLS, o 465 con SSL.'},
      {name:'smtp_username', label:'Usuario SMTP', type:'text'},
      {name:'smtp_password', label:'Contraseña SMTP', type:'password'},
      {name:'smtp_starttls', label:'Usar STARTTLS', type:'bool'},
      {name:'smtp_from', label:'Remitente', type:'text', placeholder:'alertas@empresa.com'},
      {name:'alert_email_to', label:'Destinatarios (separados por coma)', type:'text', full:true},
      {name:'alert_outbox_backlog', label:'Alertar si la cola hacia BioStar X supera', type:'number'},
      {name:'alert_backup_max_age_hours', label:'Alertar si el último respaldo tiene más de (h)', type:'number'},
    ],
  };

  const badgeFor = (state) => ({running:'green', stopped:'red', missing:'gray', unavailable:'gray', starting:'amber', stopping:'amber'}[state] || 'gray');

  function fieldHtml(f, value){
    const id = `cfg-${f.name}`;
    const help = f.help ? `<small class="hint">${esc(f.help)}</small>` : '';
    if (f.type === 'bool') return `<label class="check-line ${f.full?'full':''}"><input type="checkbox" id="${id}" name="${f.name}" ${value?'checked':''}> ${esc(f.label)}</label>`;
    if (f.type === 'select' && Array.isArray(f.options[0])) return `<div class="field ${f.full?'full':''}"><label for="${id}">${esc(f.label)}</label><select id="${id}" name="${f.name}">${f.options.map(([v,l])=>`<option value="${esc(v)}" ${v===value?'selected':''}>${esc(l)}</option>`).join('')}</select>${help}</div>`;
    if (f.type === 'select') return `<div class="field ${f.full?'full':''}"><label for="${id}">${esc(f.label)}</label><select id="${id}" name="${f.name}">${[...new Set([value, ...f.options])].filter(Boolean).map(o=>`<option ${o===value?'selected':''}>${esc(o)}</option>`).join('')}</select>${help}</div>`;
    if (f.type === 'password') return `<div class="field ${f.full?'full':''}"><label for="${id}">${esc(f.label)}</label><input id="${id}" name="${f.name}" type="password" autocomplete="new-password" placeholder="${value && value.configured ? '•••••• (guardada; escribe para cambiarla)' : 'Sin configurar'}">${help}</div>`;
    return `<div class="field ${f.full?'full':''}"><label for="${id}">${esc(f.label)}</label><input id="${id}" name="${f.name}" type="${f.type==='number'?'number':'text'}" step="any" value="${esc(value ?? '')}" placeholder="${esc(f.placeholder||'')}">${help}</div>`;
  }

  function formHtml(group, title, desc, values, extra=''){
    return `<form class="form-card cfg-form" data-group="${group}"><h4>${esc(title)}</h4>${desc?`<p class="helper">${desc}</p>`:''}<div class="form-grid">${FIELDS[group].filter(f=>f.name in values).map(f=>fieldHtml(f, values[f.name])).join('')}</div><div class="form-actions">${extra}<button class="btn btn-primary" type="submit">Guardar</button></div></form>`;
  }

  function readForm(form){
    const group = form.dataset.group; const out = {};
    for (const f of FIELDS[group]){
      const el = form.elements[f.name]; if (!el) continue;
      if (f.type === 'bool') out[f.name] = el.checked;
      else if (f.type === 'number') out[f.name] = el.value === '' ? null : Number(el.value);
      else if (f.type === 'password') { if (el.value) out[f.name] = el.value; }
      else out[f.name] = el.value.trim();
    }
    return out;
  }

  function bindForms(root){
    root.querySelectorAll('.cfg-form').forEach(form => form.addEventListener('submit', async e => {
      e.preventDefault();
      const btn = form.querySelector('button[type=submit]'); btn.disabled = true;
      try {
        const r = await C().api(`/api/admin/system/settings/${form.dataset.group}`, {method:'PUT', body: JSON.stringify(readForm(form))});
        C().toast(r.changed.length ? (r.restart_required ? 'Guardado. Reinicia el servicio para aplicarlo.' : 'Guardado y aplicado.') : 'Sin cambios.');
        if (r.restart_required) offerRestart();
      } catch (err) { C().toast(err.message, true); } finally { btn.disabled = false; }
    }));
  }

  async function offerRestart(){
    if (!confirm('Este cambio requiere reiniciar el servicio CANE-IT (unos segundos sin servicio). ¿Reiniciar ahora?')) return;
    await restartApi();
  }

  async function restartApi(){
    try { const r = await C().api('/api/admin/system/services/api/restart', {method:'POST'}); C().toast(r.message); } catch (err) { C().toast(err.message, true); return; }
    const view = $('view-control');
    view.insertAdjacentHTML('afterbegin', '<div class="notice amber" id="restart-notice">Reiniciando CANE-IT… esta página se reconectará sola.</div>');
    const started = Date.now();
    await new Promise(r => setTimeout(r, 4000));
    while (Date.now() - started < 120000) {
      try { const r = await fetch('/api/health', {cache:'no-store'}); if (r.ok) { C().toast('CANE-IT está de nuevo en línea.'); render(view); return; } } catch {}
      await new Promise(r => setTimeout(r, 2500));
    }
    C().toast('El servicio tarda en volver. Revisa la bitácora del servicio.', true);
  }

  const tabs = [
    ['services','Servicios'], ['logs','Bitácoras'], ['general','Empresa y reglas'], ['network','HTTPS y acceso remoto'], ['backups','Respaldos y alertas'], ['update','Actualizaciones'],
  ];

  async function render(view){
    clearInterval(logTimer); logTimer = null;
    // a client company only sets its own rules; the server, network, backups and updates belong to the platform
    const platform = C().can('license.view');
    const shown = platform ? tabs : tabs.filter(([k]) => k === 'general');
    if (!shown.some(([k]) => k === tab)) tab = shown[0][0];
    view.innerHTML = `<div class="page-heading"><div><h3>${platform ? 'Servicios y configuración' : 'Configuración'}</h3><p>${platform ? 'Todo lo del servidor se administra desde aquí: no hace falta abrir archivos ni consolas.' : 'Zona horaria y reglas de checada de tu empresa.'}</p></div></div>
      <div class="tabs" role="tablist">${shown.map(([k,l])=>`<button class="tab ${k===tab?'active':''}" data-tab="${k}" role="tab">${l}</button>`).join('')}</div><div id="control-body"><div class="empty">Cargando…</div></div>`;
    view.querySelector('.tabs').addEventListener('click', e => { const b = e.target.closest('[data-tab]'); if (b) { tab = b.dataset.tab; render(view); } });
    const body = $('control-body');
    try {
      if (tab === 'services') await renderServices(body);
      if (tab === 'logs') await renderLogs(body);
      if (tab === 'general') await renderGeneral(body);
      if (tab === 'network') await renderNetwork(body);
      if (tab === 'backups') await renderBackups(body);
      if (tab === 'update') await renderUpdate(body);
    } catch (err) { body.innerHTML = `<div class="empty">${esc(err.message)}</div>`; }
  }

  async function renderServices(body){
    const o = await C().api('/api/admin/system/overview');
    const cert = o.certificate || {};
    const own = o.services.filter(s=>!s.related), rel = o.services.filter(s=>s.related);
    const btn = (s, act, label, cls='btn-secondary') => `<button class="btn ${cls}" data-svc="${esc(s.key)}" data-act="${act}">${label}</button>`;
    const startSel = (s, allowDisable=true) => `<select class="start-sel" data-svc="${esc(s.key)}" title="Tipo de inicio">${['auto','manual'].concat(allowDisable?['disabled']:[]).map(m=>`<option value="${m}" ${s.start_type===m?'selected':''}>${{auto:'Inicio automático',manual:'Inicio manual',disabled:'Deshabilitado'}[m]}</option>`).join('')}</select>`;
    const actionsFor = (s) => {
      if (s.state==='unavailable') return '<span class="hint">Se administra en el servidor Windows.</span>';
      if (s.key==='api') return btn(s,'restart','Reiniciar') + (s.start_type?startSel(s,false):'') + '<span class="hint full-line">Para detener o desinstalar este servicio usa el «Administrador de servicios CANE-IT» en el servidor (el panel corre dentro de él).</span>';
      if (s.state==='missing') return s.token_configured ? btn(s,'install','Instalar servicio','btn-primary') : `<button class="btn btn-primary" data-goto="network">Configurar token</button>`;
      return (s.state==='running' ? btn(s,'stop','Detener')+btn(s,'restart','Reiniciar') : btn(s,'start','Iniciar','btn-primary')) + startSel(s) + '<span class="sep"></span>' + btn(s,'uninstall','Desinstalar','btn-danger');
    };
    body.innerHTML = `<div class="service-grid">${own.map(s=>`
      <div class="service-card"><div class="service-head"><div><h4>${esc(s.title)}</h4><p class="hint">${esc(s.description)}</p></div><span class="badge ${badgeFor(s.state)}">${esc(s.label)}</span></div>
      <dl class="kv"><dt>Servicio de Windows</dt><dd><code>${esc(s.name)}</code></dd>${s.pid?`<dt>Proceso</dt><dd>${s.pid}</dd>`:''}${s.start_label?`<dt>Inicio</dt><dd>${esc(s.start_label)}</dd>`:''}${s.key==='api'&&o.started_at?`<dt>En línea desde</dt><dd>${C().dateFmt(o.started_at)}</dd>`:''}${s.key==='api'&&s.ready_seconds!=null?`<dt>Último arranque</dt><dd>${Number(s.ready_seconds).toLocaleString('es-MX')} s</dd>`:''}${s.key==='tunnel'?`<dt>Token</dt><dd>${s.token_configured?'Configurado':'Sin configurar'}</dd>`:''}</dl>
      <div class="svc-actions">${actionsFor(s)}</div></div>`).join('')}</div>
      ${rel.length?`<div class="table-card" style="margin-top:16px"><div class="table-toolbar"><h4>Servicios relacionados en este servidor</h4></div><div class="table-scroll"><table><thead><tr><th>Servicio</th><th>Nombre en Windows</th><th>Estado</th><th>Inicio</th><th></th></tr></thead><tbody>${rel.map(s=>`<tr><td><b>${esc(s.title)}</b></td><td><code>${esc(s.name)}</code></td><td><span class="badge ${badgeFor(s.state)}">${esc(s.label)}</span></td><td>${esc(s.start_label||'')}</td><td class="employee-actions">${s.state==='running'?btn(s,'restart','Reiniciar','btn-secondary btn-small')+btn(s,'stop','Detener','btn-secondary btn-small'):btn(s,'start','Iniciar','btn-secondary btn-small')}</td></tr>`).join('')}</tbody></table></div></div>`:''}
      <div class="grid-two" style="margin-top:16px">
        <div class="form-card"><h4>Este servidor</h4><dl class="kv"><dt>Versión</dt><dd>${esc(o.version)}</dd><dt>Direcciones del panel</dt><dd>${o.addresses.map(a=>`<a href="${esc(a)}" target="_blank" rel="noopener">${esc(a)}</a>`).join('<br>')}</dd><dt>Datos</dt><dd><code>${esc(o.data_dir)}</code></dd><dt>Programa</dt><dd><code>${esc(o.install_dir)}</code></dd><dt>Disco libre</dt><dd>${o.disk.free_gb} GB de ${o.disk.total_gb} GB</dd></dl></div>
        <div class="form-card"><h4>Certificado HTTPS</h4><dl class="kv"><dt>Tipo</dt><dd>${cert.local_ca?'Emitido por la autoridad local de este servidor':cert.self_signed?'Autofirmado por CANE-IT':'Certificado propio'}</dd><dt>Válido hasta</dt><dd>${cert.not_after?C().dateFmt(cert.not_after):'-'}</dd><dt>Nombres</dt><dd>${esc((cert.names||[]).join(', '))}</dd><dt>Huella SHA-256</dt><dd><code class="wrap">${esc(cert.fingerprint_sha256||'')}</code></dd></dl>
        <p class="helper">${cert.local_ca?'Para que los navegadores de la oficina confíen en el panel sin advertencias, descarga el <b>certificado raíz</b> e instálalo en cada equipo del personal en «Entidades de certificación raíz de confianza». Solo sirve para este servidor y direcciones de la red interna: no puede usarse para suplantar sitios de internet. También se descarga en la red de la empresa desde <code>/caneit-ca.crt</code>. Nunca aceptes una advertencia de certificado al entrar al panel.':cert.self_signed?'Sube un certificado propio en «HTTPS y acceso remoto» o reinicia CANE-IT para emitir uno con la autoridad local.':''}</p><div class="form-actions">${cert.local_ca?'<button class="btn btn-primary" id="ca-download">Descargar certificado raíz</button>':''}<button class="btn btn-secondary" id="cert-download">Descargar certificado del servidor</button></div></div>
      </div>`;
    const confirmText = {stop:'¿Detener «%s»?', restart:'¿Reiniciar «%s»? Habrá unos segundos sin servicio.', uninstall:'¿Desinstalar el servicio «%s»?', install:'¿Instalar el servicio «%s»?'};
    body.querySelectorAll('button[data-svc]').forEach(b => b.addEventListener('click', async () => {
      const s = o.services.find(x => x.key === b.dataset.svc) || {title: b.dataset.svc};
      if (b.dataset.svc === 'api') { if (confirm('¿Reiniciar CANE-IT? Habrá unos segundos sin servicio.')) await restartApi(); return; }
      if (confirmText[b.dataset.act] && !confirm(confirmText[b.dataset.act].replace('%s', s.title))) return;
      body.querySelectorAll('button[data-svc]').forEach(x => x.disabled = true); b.textContent = 'Procesando…';
      try { const r = await C().api(`/api/admin/system/services/${encodeURIComponent(b.dataset.svc)}/${b.dataset.act}`, {method:'POST'}); C().toast(`«${s.title}»: ${r.label || 'listo'}.`); } catch (err) { C().toast(err.message, true); }
      renderServices(body);
    }));
    body.querySelectorAll('select.start-sel').forEach(sel => sel.addEventListener('change', async () => {
      try { const r = await C().api(`/api/admin/system/services/${encodeURIComponent(sel.dataset.svc)}/start-type`, {method:'PUT', body: JSON.stringify({mode: sel.value})}); C().toast('Tipo de inicio guardado.'); } catch (err) { C().toast(err.message, true); }
      renderServices(body);
    }));
    body.querySelectorAll('[data-goto]').forEach(b => b.addEventListener('click', () => { tab = b.dataset.goto; render($('view-control')); }));
    $('cert-download').addEventListener('click', () => download('/api/admin/system/tls/certificate.crt', 'caneit-attendance-hub.crt'));
    if ($('ca-download')) $('ca-download').addEventListener('click', () => download('/api/admin/system/tls/ca.crt', 'CANE-IT-certificado-raiz.crt'));
  }

  async function download(path, filename){
    try {
      const r = await fetch(path, {headers:{Authorization:`Bearer ${C().state.token}`}});
      if (!r.ok) throw new Error((await r.json().catch(()=>({}))).detail || `HTTP ${r.status}`);
      const blob = await r.blob(); const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = filename; a.click(); setTimeout(()=>URL.revokeObjectURL(a.href), 2000);
    } catch (err) { C().toast(err.message, true); }
  }

  async function renderLogs(body){
    body.innerHTML = `<div class="table-card"><div class="table-toolbar log-toolbar">
      <select id="log-source"><option value="app">Aplicación</option><option value="service">Servicio de Windows</option><option value="update">Actualizaciones</option></select>
      <select id="log-level"><option value="">Todos los niveles</option><option value="ERROR">Errores</option><option value="WARNING">Advertencias</option><option value="INFO">Información</option></select>
      <input id="log-q" class="search-input" placeholder="Buscar (texto o request_id)">
      <label class="check-line"><input type="checkbox" id="log-live" checked> En vivo</label>
      <button class="btn btn-secondary" id="log-download">Descargar</button></div>
      <div class="log-view" id="log-view"><div class="empty">Cargando…</div></div></div>`;
    const load = async () => {
      const src = $('log-source').value, level = $('log-level').value, q = $('log-q').value.trim();
      const params = new URLSearchParams({source:src, lines:'400'}); if (level) params.set('level', level); if (q) params.set('q', q);
      const r = await C().api(`/api/admin/system/logs?${params}`);
      const view = $('log-view'); if (!view) return;
      const atBottom = view.scrollTop + view.clientHeight >= view.scrollHeight - 30;
      view.innerHTML = r.entries.length ? r.entries.map(e => e.ts ? `<div class="log-line lvl-${esc((e.level||'').toLowerCase())}"><span class="log-ts">${esc(C().dateFmt(e.ts))}</span><span class="log-level">${esc(e.level)}</span><span class="log-id">${esc(e.request_id)}</span><span class="log-msg">${esc(e.message)}${e.exception?`<pre>${esc(e.exception)}</pre>`:''}</span></div>` : `<div class="log-line"><span class="log-msg">${esc(e.message)}</span></div>`).join('') : '<div class="empty">Sin registros para este filtro.</div>';
      if (atBottom) view.scrollTop = view.scrollHeight;
    };
    ['log-source','log-level'].forEach(id => $(id).addEventListener('change', load));
    let t; $('log-q').addEventListener('input', () => { clearTimeout(t); t = setTimeout(load, 350); });
    $('log-download').addEventListener('click', () => download(`/api/admin/system/logs/${$('log-source').value}/download`, `caneit-${$('log-source').value}.log`));
    await load(); const v = $('log-view'); v.scrollTop = v.scrollHeight;
    logTimer = setInterval(() => { if ($('log-live')?.checked && C().state.view === 'control' && tab === 'logs') load().catch(()=>{}); else if (!$('log-view')) clearInterval(logTimer); }, 5000);
  }

  // 1.0.0: the platform edits the legal texts its clients see. Each save is a new version everyone accepts again.
  async function legalEditor(body){
    let docs = await C().api('/api/admin/platform/legal');
    const card = document.createElement('form'); card.className = 'form-card'; body.appendChild(card);
    const draw = (key) => {
      const d = docs.find(x => x.doc === key) || docs[0];
      card.innerHTML = `<h4>Textos legales que ven los clientes</h4><p class="helper">Al guardar se publica una versión nueva: quien aceptó la anterior la acepta otra vez y todas las versiones quedan guardadas. Puedes usar <code>{platform_legal_name}</code>, <code>{platform_address}</code>, <code>{platform_contact_email}</code> y <code>{platform_hosting}</code>; se llenan con los datos legales de arriba.</p>
        <div class="form-grid"><div class="field"><label for="legal-doc">Documento</label><select id="legal-doc">${docs.map(x => `<option value="${x.doc}"${x.doc === d.doc ? ' selected' : ''}>${esc(x.title)}</option>`).join('')}</select></div>
        <div class="field"><label>Versión publicada</label><p class="helper">${esc(d.version)} · ${d.edited ? 'editado por la plataforma' : 'borrador original'} · ${d.versions.length} versión(es) guardada(s) · <a href="/legal/${d.doc}" target="_blank" rel="noopener">Ver como cliente</a></p></div>
        <div class="field full"><label for="legal-text">Texto</label><textarea id="legal-text" rows="16" maxlength="60000">${esc(d.template)}</textarea></div></div>
        <div class="form-actions">${d.edited ? '<button type="button" class="btn btn-secondary" id="legal-restore">Restaurar el borrador original</button>' : ''}<button class="btn btn-primary" type="submit">Publicar nueva versión</button></div>`;
      card.querySelector('#legal-doc').addEventListener('change', e => draw(e.target.value));
      const save = async (text) => {
        if (!confirm('Se publicará una versión nueva y los clientes deberán aceptarla de nuevo. ¿Continuar?')) return;
        try { const r = await C().api(`/api/admin/platform/legal/${d.doc}`, {method:'PUT', body: JSON.stringify({text})}); docs = docs.map(x => x.doc === d.doc ? r : x); C().toast(`Publicada la versión ${r.version}.`); draw(d.doc); }
        catch (err) { C().toast(err.message, true); }
      };
      card.querySelector('#legal-restore')?.addEventListener('click', () => save(''));
      card.onsubmit = e => { e.preventDefault(); save(card.querySelector('#legal-text').value); };
    };
    draw(docs[0].doc);
  }

  async function renderGeneral(body){
    const [s, b] = await Promise.all([C().api('/api/admin/system/settings'), C().api('/api/branding')]);
    body.innerHTML = `<form class="form-card${C().state.user.role === 'admin' ? '' : ' hidden'}" id="brand-form"><h4>Identidad de la empresa</h4><p class="helper">${C().can('license.view') ? 'Aparece en el inicio de sesión, el menú y los reportes.' : 'Aparece en el menú de tu panel y en los correos que reciben tus empleados.'}</p>
      <div class="brand-editor"><div class="logo-box" id="logo-box">${b.has_logo?`<img src="${b.logo_url}${b.logo_url.includes('?') ? '&' : '?'}v=${Date.now()}" alt="Logotipo">`:'<span>Sin logotipo</span>'}</div>
      <div class="form-grid"><div class="field"><label>Nombre de la empresa</label><input name="company_name" maxlength="120" value="${esc(b.company_name)}"></div>
      <div class="field"><label>Leyenda</label><input name="tagline" maxlength="120" value="${esc(b.tagline)}"></div>
      <div class="field"><label>Color principal</label><input name="primary_color" type="color" value="${esc(b.primary_color)}"></div>
      <div class="field"><label>Logotipo (PNG o JPG, máx. 1 MB)</label><input type="file" id="logo-file" accept="image/png,image/jpeg"></div></div></div>
      <div class="form-actions">${b.has_logo?'<button type="button" class="btn btn-secondary" id="logo-remove">Quitar logotipo</button>':''}<button class="btn btn-primary" type="submit">Guardar</button></div></form>
      ${formHtml('general','Región','', s.general)}
      ${formHtml('rules','Reglas de checada','Se aplican de inmediato a la app y al portal.', s.rules)}
      ${C().can('license.view') ? '' : formHtml('mobile','App de los empleados','Cómo activan y usan la app tus empleados.', s.mobile)}
      ${formHtml('privacy','Privacidad y retención', C().can('license.view') ? 'El texto del aviso se edita en «Salud y respaldos».' : 'El aviso que ven tus empleados se arma con tu razón social, domicilio y contacto ARCO.', s.privacy)}
      ${Object.keys(s.legal||{}).length ? formHtml('legal','Datos legales del proveedor','Llenan los <a href="/legal/terminos" target="_blank" rel="noopener">términos</a>, el <a href="/legal/privacidad" target="_blank" rel="noopener">aviso de privacidad</a>, la <a href="/legal/cookies" target="_blank" rel="noopener">política de cookies</a> y la <a href="/legal/reembolso" target="_blank" rel="noopener">de reembolso</a>. Los textos son borradores: revísalos con un abogado.', s.legal) : ''}`;
    bindForms(body);
    if (!C().can('license.view') && C().state.user.role === 'admin') {  // a client company's own billing data
      body.insertBefore(await window.CaneITCompanies.profileForm('/api/admin/company/profile', 'Responsable y facturación',
        'Tal como aparecen en tu Constancia de Situación Fiscal. Con estos datos se emiten tus facturas.'), body.querySelector('.cfg-form[data-group="general"]'));
    }
    if (!C().can('license.view') && C().can('privacy.view')) body.append(await C().privacyCard());  // a client company's own notice
    if (Object.keys(s.legal||{}).length) legalEditor(body).catch(err => C().toast(err.message, true));
    showEvidenceSummary(body).catch(()=>{});
    $('brand-form').addEventListener('submit', async e => {
      e.preventDefault(); const f = e.target;
      try {
        const file = $('logo-file').files[0];
        if (file) { const fd = new FormData(); fd.append('file', file); await C().api('/api/admin/branding/logo', {method:'POST', body: fd}); }
        await C().api('/api/admin/branding', {method:'PUT', body: JSON.stringify({company_name:f.company_name.value.trim(), tagline:f.tagline.value.trim(), primary_color:f.primary_color.value})});
        C().toast('Identidad guardada.'); await applyBranding(); renderGeneral(body);
      } catch (err) { C().toast(err.message, true); }
    });
    $('logo-remove')?.addEventListener('click', async () => { await C().api('/api/admin/branding/logo', {method:'DELETE'}); await applyBranding(); renderGeneral(body); });
  }

  // 0.9.3: how many evidence photos are stored and where.
  async function showEvidenceSummary(body){
    const form = body.querySelector('.cfg-form[data-group="rules"]'); if (!form) return;
    const r = await C().api('/api/admin/evidence/summary');
    if (r.mode === 'off' && !r.stored) return;
    const mb = r.stored_bytes >= 1048576 ? `${(r.stored_bytes / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(r.stored_bytes / 1024))} KB`;
    const p = document.createElement('p'); p.className = 'evidence-summary';
    p.textContent = `Fotos de evidencia guardadas: ${r.stored.toLocaleString('es-MX')} (${mb}), cifradas.` + (r.folder ? ` Están en ${r.folder} y no viajan en el respaldo diario: copia esa carpeta con el respaldo de archivos del servidor.` : '');
    form.querySelector('.form-grid').after(p);
  }

  async function renderNetwork(body){
    const [s, t, c, m] = await Promise.all([C().api('/api/admin/system/settings'), C().api('/api/admin/system/tunnel'), C().api('/api/admin/system/tls'), C().api('/api/admin/system/mobile-address')]);
    const svc = t.service || {};
    const pinNote = m.pin ? `<p class="helper">Los celulares confiarán solo en el certificado de este servidor (huella <code>${esc(m.pin.slice(0,16))}…</code>), que viaja dentro del código QR. Si cambias el certificado, envía códigos nuevos.</p>` : '';
    body.innerHTML = `${formHtml('mobile', 'App móvil: dirección y activación', 'Los empleados no configuran nada: el código QR del correo de invitación lleva esta dirección. <b>Prueba la dirección antes de invitar a la gente.</b>', s.mobile, '<button type="button" class="btn btn-secondary" id="mobile-test">Probar dirección</button>')}
      <div id="mobile-test-result" class="mobile-test-result"></div>${pinNote}
      <div class="grid-two" style="margin-top:16px">
      <form class="form-card" id="port-form"><h4>Puerto HTTPS del panel</h4><p class="helper">Los equipos y teléfonos de la red local entran por <code>https://servidor:${esc(s.network.https_port)}</code>. Si BioStar X está en este mismo servidor, no uses el 443.</p>
        <div class="form-grid"><div class="field"><label>Puerto</label><input name="https_port" type="number" min="1" max="65535" value="${esc(s.network.https_port)}"></div></div>
        <div class="form-actions"><button class="btn btn-primary" type="submit">Guardar</button></div></form>
      <form class="form-card" id="tls-form"><h4>Certificado</h4><p class="helper">Actual: <b>${c.custom?'certificado propio':'autofirmado'}</b> · vence ${C().dateFmt(c.not_after)} · ${esc((c.names||[]).slice(0,4).join(', '))}</p>
        <div class="form-grid"><div class="field"><label>Certificado PEM (con cadena)</label><input type="file" name="certificate" accept=".pem,.crt,.cer"></div><div class="field"><label>Llave privada PEM</label><input type="file" name="private_key" accept=".pem,.key"></div></div>
        <div class="form-actions">${c.custom?'<button type="button" class="btn btn-secondary" id="tls-reset">Volver al autofirmado</button>':''}<button class="btn btn-primary" type="submit">Subir certificado</button></div></form></div>
      <div class="form-card" style="margin-top:16px"><h4>Acceso remoto con Cloudflare Tunnel <span class="badge ${badgeFor(svc.state)}">${esc(svc.label||'')}</span></h4>
        <p class="helper">Permite que los celulares con datos móviles lleguen al servidor sin abrir puertos. Pasos:</p>
        <ol class="steps"><li>En Cloudflare entra a <b>Zero Trust → Networks → Tunnels → Create a tunnel</b> (tipo Cloudflared) y copia el token que aparece en «Install and run a connector».</li>
        <li>Pégalo aquí y presiona <b>Conectar</b>. CANE-IT descarga cloudflared firmado por Cloudflare, lo verifica e instala el servicio.</li>
        <li>En la pestaña <b>Public Hostname</b> del túnel agrega tu dominio (por ejemplo <code>asistencia.empresa.com</code>) con servicio <code>${esc(t.origin_url)}</code>.</li>
        <li>Escribe ese dominio arriba, en <b>Dirección para la app</b>, y presiona <b>Probar dirección</b>.</li>
        <li>Recomendado: activa «Por internet, responder solo a la app». El panel queda disponible solo en la red local.</li></ol>
        <form id="tunnel-form" class="form-grid"><div class="field full"><label>Token del túnel ${t.token_configured?`<span class="badge green">Configurado · ${esc(t.tunnel_id||'')}</span>`:''}</label><input name="token" type="password" autocomplete="off" placeholder="${t.token_configured?'Pega un token nuevo para reemplazarlo':'eyJhIjoi…'}"></div>
        <div class="form-actions full">${t.token_configured?'<button type="button" class="btn btn-danger" id="tunnel-remove">Desconectar</button>':''}<button class="btn btn-primary" type="submit">Conectar</button></div></form>
        <details class="hint-block"><summary>¿El servidor no puede descargar de GitHub?</summary><p>Descarga <code>cloudflared-windows-amd64.exe</code> desde otro equipo y súbelo aquí. Se verifica la firma digital de Cloudflare antes de usarlo.</p><input type="file" id="cf-binary" accept=".exe"> <button type="button" class="btn btn-secondary" id="cf-binary-upload">Subir cloudflared</button>${t.binary?`<p>En uso: <code>${esc(t.binary)}</code></p>`:''}</details></div>`;
    bindForms(body);
    $('mobile-test').addEventListener('click', async e => { const b = e.target; const url = body.querySelector('[name=mobile_public_url]').value.trim(); b.disabled = true; b.textContent = 'Probando…'; const box = $('mobile-test-result'); try { const r = await C().api('/api/admin/system/mobile-address/test', {method:'POST', body: JSON.stringify({url})}); box.innerHTML = `<div class="notice ${r.ok?'green':'red'}">${r.ok?'✓':'✕'} ${esc(r.detail)} <small>(${esc(r.url)})</small>${!r.ok && m.mode==='direct' ? '<br><small>Algunos routers no permiten probar la IP pública desde dentro de la red. Confírmalo también desde un celular con datos móviles.</small>' : ''}</div>`; } catch (err) { box.innerHTML = `<div class="notice red">✕ ${esc(err.message)}</div>`; } b.disabled = false; b.textContent = 'Probar dirección'; });
    $('port-form').addEventListener('submit', async e => { e.preventDefault(); try { const r = await C().api('/api/admin/system/settings/network', {method:'PUT', body: JSON.stringify({https_port: Number(e.target.https_port.value)})}); C().toast(r.changed.length?'Puerto guardado.':'Sin cambios.'); if (r.restart_required) { alert(`Tras reiniciar, el panel estará en el puerto ${e.target.https_port.value}. El firewall de Windows se actualizó.`); await C().api('/api/admin/system/services/api/restart', {method:'POST'}).catch(()=>{}); } } catch (err) { C().toast(err.message, true); } });
    $('tls-form').addEventListener('submit', async e => { e.preventDefault(); const fd = new FormData(e.target); if (!fd.get('certificate')?.size || !fd.get('private_key')?.size) { C().toast('Selecciona el certificado y la llave.', true); return; } try { await C().api('/api/admin/system/tls', {method:'POST', body: fd}); C().toast('Certificado validado.'); offerRestart(); } catch (err) { C().toast(err.message, true); } });
    $('tls-reset')?.addEventListener('click', async () => { try { await C().api('/api/admin/system/tls', {method:'DELETE'}); offerRestart(); } catch (err) { C().toast(err.message, true); } });
    $('tunnel-form').addEventListener('submit', async e => { e.preventDefault(); const token = e.target.token.value.trim(); if (!token) { C().toast('Pega el token del túnel.', true); return; } const b = e.target.querySelector('button[type=submit]'); b.disabled = true; b.textContent = 'Conectando… (puede tardar un minuto)'; try { const r = await C().api('/api/admin/system/tunnel', {method:'PUT', body: JSON.stringify({token})}); C().toast(r.installed ? 'Túnel instalado y en ejecución.' : r.message); } catch (err) { C().toast(err.message, true); } renderNetwork(body); });
    $('tunnel-remove')?.addEventListener('click', async () => { if (!confirm('¿Desconectar el túnel? Los celulares fuera de la red dejarán de llegar al servidor.')) return; try { await C().api('/api/admin/system/tunnel', {method:'DELETE'}); C().toast('Túnel desconectado.'); } catch (err) { C().toast(err.message, true); } renderNetwork(body); });
    $('cf-binary-upload').addEventListener('click', async () => { const f = $('cf-binary').files[0]; if (!f) return; const fd = new FormData(); fd.append('file', f); try { await C().api('/api/admin/system/tunnel/binary', {method:'POST', body: fd}); C().toast('cloudflared verificado.'); renderNetwork(body); } catch (err) { C().toast(err.message, true); } });
  }

  async function renderBackups(body){
    const [s, bk] = await Promise.all([C().api('/api/admin/system/settings'), C().api('/api/admin/system/backups')]);
    const size = b => b > 1e6 ? (b/1e6).toFixed(1)+' MB' : (b/1e3).toFixed(0)+' KB';
    body.innerHTML = `${formHtml('backups','Respaldos', `Carpeta: <code>${esc(bk.directory)}</code>`, s.backups)}
      <div class="table-card" style="margin-bottom:16px"><div class="table-toolbar"><h4>Respaldos disponibles</h4><button class="btn btn-secondary" id="bk-now">Respaldar ahora</button></div><div class="table-scroll"><table><thead><tr><th>Archivo</th><th>Fecha</th><th>Tamaño</th><th></th></tr></thead><tbody>${bk.backups.slice(0,20).map(b=>`<tr><td>${esc(b.file)}</td><td>${C().dateFmt(b.created_at)}</td><td>${size(b.size_bytes)}</td><td>${b.file.endsWith('.db')?`<button class="btn btn-secondary btn-small" data-restore="${esc(b.file)}">Restaurar</button>`:''}</td></tr>`).join('')||'<tr><td colspan="4" class="empty">Sin respaldos todavía.</td></tr>'}</tbody></table></div></div>
      ${formHtml('alerts','Alertas', 'Se avisa cuando una capa del sistema empieza a fallar o se recupera.', s.alerts, '<button type="button" class="btn btn-secondary" id="alert-test">Enviar prueba</button>')}`;
    bindForms(body);
    $('bk-now').addEventListener('click', async e => { e.target.disabled = true; try { const r = await C().api('/api/admin/system/backups', {method:'POST'}); C().toast('Respaldo creado: ' + r.file); renderBackups(body); } catch (err) { C().toast(err.message, true); e.target.disabled = false; } });
    $('alert-test').addEventListener('click', async () => { try { const r = await C().api('/api/admin/system/alerts/test', {method:'POST'}); C().toast(Object.entries(r).map(([k,v])=>`${k==='email'?'Correo':'Webhook'}: ${v}`).join(' · ')); } catch (err) { C().toast(err.message, true); } });
    body.querySelectorAll('[data-restore]').forEach(b => b.addEventListener('click', async () => {
      if (!confirm(`Se detendrá CANE-IT, se guardará una copia de la base actual y se restaurará «${b.dataset.restore}». Las checadas posteriores a ese respaldo se perderán. ¿Continuar?`)) return;
      try { const r = await C().api(`/api/admin/system/backups/${encodeURIComponent(b.dataset.restore)}/restore`, {method:'POST'}); C().toast(r.message); await waitBack(); } catch (err) { C().toast(err.message, true); }
    }));
  }

  async function waitBack(){
    await new Promise(r => setTimeout(r, 6000));
    for (let i = 0; i < 60; i++) { try { const r = await fetch('/api/health', {cache:'no-store'}); if (r.ok) { C().toast('CANE-IT está de nuevo en línea.'); return; } } catch {} await new Promise(r => setTimeout(r, 3000)); }
  }

  async function renderUpdate(body){
    const u = await C().api('/api/admin/system/update');
    const last = u.last || {};
    const label = {running:['En curso','amber'], success:['Correcta','green'], rolled_back:['Revertida','red'], failed:['Falló','red']}[last.status] || null;
    body.innerHTML = `<div class="form-card"><h4>Versión instalada: ${esc(u.version)}</h4>
      ${label?`<p>Última actualización: <span class="badge ${label[1]}">${label[0]}</span> ${last.from_version?`desde ${esc(last.from_version)}`:''} ${last.finished_at?`· ${C().dateFmt(last.finished_at)}`:''}</p>${last.message?`<p class="helper">${esc(last.message)}</p>`:''}`:''}
      <p class="helper">Sube el instalador nuevo (<code>CANE-IT-AttendanceHub-Setup-x.y.z.exe</code>). CANE-IT crea un respaldo, instala en segundo plano y comprueba que la versión nueva responda. Si no responde en 2 minutos, regresa sola a la versión anterior con su base de datos.</p>
      <p class="helper"><b>Por seguridad, solo funciona desde el propio servidor</b> (https://localhost) y pide tu contraseña y el código de tu app.</p>
      <div class="form-grid"><div class="field full"><input type="file" id="upd-file" accept=".exe"></div></div>
      <div class="form-actions"><button class="btn btn-primary" id="upd-go">Actualizar</button></div></div>`;
    $('upd-go').addEventListener('click', async e => {
      const f = $('upd-file').files[0]; if (!f) { C().toast('Selecciona el instalador.', true); return; }
      if (!confirm('El servicio estará detenido entre 1 y 3 minutos. ¿Actualizar ahora?')) return;
      e.target.disabled = true; e.target.textContent = 'Subiendo…';
      const fd = new FormData(); fd.append('file', f);
      try { const r = await C().api('/api/admin/system/update', {method:'POST', body: fd}); C().toast(r.message); e.target.textContent = 'Actualizando…'; await waitBack(); location.reload(); }
      catch (err) { C().toast(err.message, true); e.target.disabled = false; e.target.textContent = 'Actualizar'; }
    });
  }

  async function applyBranding(){
    try {
      const t = window.CaneIT?.state.token;  // signed in: this company's brand; before that, the platform's
      const b = await fetch('/api/branding', t ? {headers: {Authorization: `Bearer ${t}`}} : {}).then(r => r.json());
      if (b.primary_color) { document.documentElement.style.setProperty('--accent', b.primary_color); }
      const name = b.company_name || 'CANE-IT';
      document.querySelectorAll('[data-brand-name]').forEach(el => el.textContent = name);
      document.querySelectorAll('[data-brand-tagline]').forEach(el => el.textContent = b.tagline || '');
      document.querySelectorAll('.brand-mark').forEach(el => {
        if (b.has_logo) { el.innerHTML = `<img src="${b.logo_url}${b.logo_url.includes('?') ? '&' : '?'}v=${Date.now()}" alt="">`; el.classList.add('has-logo'); }
        else { el.textContent = (name.match(/\b\w/g)||['C','I']).slice(0,2).join('').toUpperCase(); el.classList.remove('has-logo'); }
      });
      if (b.company_name) document.title = `${b.company_name} | Attendance Hub`;
    } catch {}
  }

  window.CaneITControl = { render, applyBranding };
  document.addEventListener('DOMContentLoaded', applyBranding);
})();
