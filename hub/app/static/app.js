(() => {
  const $ = (id) => document.getElementById(id);
  const state = { token: sessionStorage.getItem('attendance_token'), user: null, view: 'dashboard', maps: {}, geofences: [], users: [], dashboard: null, geoCenter: [28.6353, -106.0889], gisConfig: null, editingFenceId: null, geoDraftLayer: null, activityLayer: null, reverseLookupSeq: 0 };
  const titles = {dashboard:'Resumen',employees:'Directorio de empleados',geofences:'Geocercas',punches:'Checadas',integration:'Integración BioStar X',sync:'Cola de eventos',reports:'Reportes de asistencia',license:'Licencia y teléfonos',anomalies:'Alertas de checada',access:'Usuarios y roles',security:'Bitácora de seguridad',system:'Salud y respaldos',control:'Servicios y configuración',companies:'Empresas',schedules:'Grupos y horarios',leaves:'Vacaciones y permisos',overtime:'Horas extra'};
  const VIEW_PERMS = {dashboard:'dashboard.view',employees:'employees.view',geofences:'geofences.view',punches:'punches.view',integration:'integration.view',sync:'integration.view',reports:'reports.view',license:'license.view',anomalies:'anomalies.view',access:['users.view','roles.view','requests.view'],security:'audit.view',system:'system.view',control:'system.view',companies:'license.edit',schedules:'employees.view',leaves:'employees.view',overtime:'employees.view'};
  // 0.7.2: one random id per browser installation (the user agent is the same on thousands of phones).
  const deviceId = () => { try { let id = localStorage.getItem('caneit_device_id'); if (!id) { id = 'web-' + (crypto.randomUUID ? crypto.randomUUID() : Date.now().toString(36) + Math.random().toString(36).slice(2)); localStorage.setItem('caneit_device_id', id); } return id; } catch { return 'web-sin-almacenamiento'; } };
  const can = (perm) => !!state.user && (state.user.permissions||[]).includes(perm);
  const canView = (view) => { if(!state.user) return false; if(view==='system'&&!can('license.view')) return false; /* server health and backups belong to the platform */ if(state.user.role==='employee') return ['dashboard','geofences','punches'].includes(view); const need=VIEW_PERMS[view]; if(!need) return false; return Array.isArray(need)?need.some(can):can(need); };
  const days = ['Lun','Mar','Mié','Jue','Vie','Sáb','Dom'];
  const RADIUS_MIN=20, RADIUS_MAX=100;
  // 0.8.1: «Personal autorizado» picker. Pick from a list with checkboxes, or type a name/ID and every match is shown.
  function peoplePicker(root,people){
    const selected=new Set();const norm=t=>String(t||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLocaleLowerCase('es-MX');
    const byId=new Map(people.map(p=>[p.id,p]));
    root.innerHTML=`<div class="pp-box"><div class="pp-chips" aria-live="polite"></div><div class="pp-input-row"><input type="search" class="pp-search" placeholder="Escribe un nombre o abre la lista…" autocomplete="off" aria-label="Buscar empleado"><button type="button" class="btn btn-secondary pp-toggle" aria-expanded="false">Lista ▾</button></div></div><div class="pp-panel hidden" role="listbox" aria-multiselectable="true"><div class="pp-panel-head"><span class="pp-count"></span><span><button type="button" class="pp-link pp-all">Marcar coincidencias</button><button type="button" class="pp-link pp-none">Quitar todos</button></span></div><div class="pp-list"></div></div>`;
    const q=root.querySelector('.pp-search'),panel=root.querySelector('.pp-panel'),list=root.querySelector('.pp-list'),chips=root.querySelector('.pp-chips'),toggle=root.querySelector('.pp-toggle');
    const matches=()=>{const t=norm(q.value).trim();return t?people.filter(p=>t.split(/\s+/).every(w=>norm(`${p.full_name} ${p.username} ${p.biostar_user_id||''}`).includes(w))):people;};
    function drawChips(){chips.innerHTML=selected.size?[...selected].map(id=>byId.get(id)).filter(Boolean).map(p=>`<span class="pp-chip">${esc(p.full_name)}<button type="button" data-id="${p.id}" aria-label="Quitar ${esc(p.full_name)}">×</button></span>`).join(''):'<span class="pp-all-staff">Todos los empleados</span>';chips.querySelectorAll('button').forEach(b=>b.addEventListener('click',()=>{selected.delete(Number(b.dataset.id));draw();}));}
    function drawList(){const rows=matches();root.querySelector('.pp-count').textContent=`${rows.length} de ${people.length} empleado(s)${q.value.trim()?' coinciden':''}`;
      list.innerHTML=rows.map(p=>`<label class="pp-row"><input type="checkbox" value="${p.id}" ${selected.has(p.id)?'checked':''}><span><b>${esc(p.full_name)}</b><small>${esc(p.username)}${p.biostar_user_id?` · BioStar X ${esc(p.biostar_user_id)}`:''}</small></span></label>`).join('')||`<div class="pp-empty">${people.length?'Ningún empleado coincide con la búsqueda.':'Todavía no hay empleados con cuenta móvil. Créalas en Directorio de empleados.'}</div>`;
      list.querySelectorAll('input').forEach(c=>c.addEventListener('change',()=>{const id=Number(c.value);c.checked?selected.add(id):selected.delete(id);drawChips();}));}
    function draw(){drawChips();if(!panel.classList.contains('hidden'))drawList();}
    const open=()=>{panel.classList.remove('hidden');toggle.setAttribute('aria-expanded','true');toggle.textContent='Lista ▴';drawList();};
    const close=()=>{panel.classList.add('hidden');toggle.setAttribute('aria-expanded','false');toggle.textContent='Lista ▾';};
    toggle.addEventListener('click',()=>panel.classList.contains('hidden')?open():close());
    q.addEventListener('input',open);q.addEventListener('focus',()=>{if(q.value.trim())open();});
    q.addEventListener('keydown',e=>{if(e.key==='Escape'){close();}if(e.key==='Enter'){e.preventDefault();const rows=matches();if(rows.length===1){selected.add(rows[0].id);q.value='';draw();drawList();}}});
    root.querySelector('.pp-all').addEventListener('click',()=>{matches().forEach(p=>selected.add(p.id));draw();});
    root.querySelector('.pp-none').addEventListener('click',()=>{selected.clear();draw();});
    document.addEventListener('click',e=>{if(root.isConnected&&!root.contains(e.target))close();});
    draw();
    return {get:()=>[...selected],set:ids=>{selected.clear();(ids||[]).forEach(id=>selected.add(Number(id)));q.value='';close();draw();},unknown:ids=>(ids||[]).filter(id=>!byId.has(Number(id)))};
  }
  function setRadius(value){const r=$('geo-radius');if(!r)return;const v=Math.max(RADIUS_MIN,Math.min(RADIUS_MAX,Number(value)||RADIUS_MAX));r.value=v;$('radius-label').textContent=`${v} metros`;const warn=$('radius-warn');if(warn){const over=Number(value)>RADIUS_MAX;warn.classList.toggle('hidden',!over);if(over)warn.textContent=`Esta geocerca tenía ${value} m. Al guardar quedará en ${v} m (máximo permitido ${RADIUS_MAX} m).`;}}
  const esc = (value) => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const toast = (message, error=false) => { const el=$('toast'); el.textContent=message; el.className='toast show'+(error?' error':''); setTimeout(()=>el.className='toast',3600); };
  // 0.9.1: sensitive actions answer 428 until the person confirms password + two-step code (valid 5 minutes).
  let confirmToken = null, confirmUntil = 0;
  const askConfirmation = (message) => new Promise((resolve) => {
    const holder = document.createElement('div');
    const twofa = !!(state.user && state.user.totp_enabled);
    holder.innerHTML = `<div class="modal-backdrop" role="presentation"><section class="access-modal" role="dialog" aria-modal="true" aria-labelledby="confirm-title"><div class="modal-header"><div><h3 id="confirm-title">Confirma que eres tú</h3><p>${esc(message)}</p></div></div><form id="confirm-form" class="form-grid"><div class="field full"><label for="confirm-password">Tu contraseña</label><input id="confirm-password" name="current_password" type="password" autocomplete="current-password" required></div>${twofa?'<div class="field full"><label for="confirm-code">Código de tu app de verificación</label><input id="confirm-code" name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="9" required></div>':''}<p class="helper full" id="confirm-error" role="alert"></p><div class="form-actions full"><button type="button" class="btn btn-secondary" id="confirm-cancel">Cancelar</button><button type="submit" class="btn btn-primary">Confirmar</button></div></form></section></div>`;
    document.body.appendChild(holder);
    const close = (value) => { holder.remove(); resolve(value); };
    holder.querySelector('#confirm-cancel').addEventListener('click', () => close(null));
    holder.querySelector('#confirm-password').focus();
    holder.querySelector('#confirm-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const f = e.target;
      try {
        const r = await fetch('/api/account/confirm', {method: 'POST', headers: {'Authorization': `Bearer ${state.token}`, 'Content-Type': 'application/json'},
          body: JSON.stringify({current_password: f.current_password.value, code: f.code ? f.code.value.trim() : null})});
        const b = await r.json().catch(() => ({}));
        if (!r.ok) { holder.querySelector('#confirm-error').textContent = (typeof b.detail === 'string' && b.detail) || 'No se pudo confirmar.'; return; }
        close(b);
      } catch { holder.querySelector('#confirm-error').textContent = 'No hay conexión con el servidor.'; }
    });
  });
  const ACTING_PATHS = ['/api/admin/integrations/biostar', '/api/admin/biostar/sync', '/api/admin/biostar/pending-removals'];
  const api = async (path, options={}, retried=false) => {
    const headers = new Headers(options.headers || {});
    if (state.token) headers.set('Authorization', `Bearer ${state.token}`);
    if (confirmToken && Date.now() < confirmUntil) headers.set('X-CANEIT-Confirm', confirmToken);
    // 1.0.0: the platform administrator configuring a client company's BioStar X (the server only accepts it on these paths)
    if (state.acting && ACTING_PATHS.some(p => path.startsWith(p))) headers.set('X-CANEIT-Company', String(state.acting.id));
    if (options.body && !(options.body instanceof FormData)) headers.set('Content-Type','application/json');
    const response = await fetch(path, {...options, headers});
    if (response.status === 428 && !retried) {
      const d = (await response.json().catch(() => ({}))).detail;
      const ok = await askConfirmation(typeof d === 'string' ? d : 'Confirma tu identidad para continuar.');
      if (!ok) throw new Error('Acción cancelada.');
      confirmToken = ok.confirm_token; confirmUntil = Date.now() + (ok.expires_in - 15) * 1000;
      return api(path, options, true);
    }
    if (options.raw && response.ok) return response;
    if (response.status === 401 && !path.includes('/auth/login')) { logout(false); throw new Error('La sesión caducó. Inicia sesión de nuevo.'); }
    const contentType=response.headers.get('content-type')||'';
    const body=contentType.includes('application/json')?await response.json():await response.text();
    if(!response.ok){const d=body?.detail;throw new Error(Array.isArray(d)?d.map(x=>String(x?.msg||x).replace(/^Value error, /,'')).join(' '):(d||`Error HTTP ${response.status}`));}
    return body;
  };
  const initials = (name='') => name.split(/\s+/).slice(0,2).map(v=>v[0]||'').join('').toUpperCase();
  const dateFmt = (s) => { try{return new Intl.DateTimeFormat('es-MX',{dateStyle:'medium',timeStyle:'short'}).format(new Date(s));}catch{return s;} };
  const badge = (status) => { const map={synced:['Verificado en BioStar X','green'],pending:['Pendiente','amber'],failed:['Error','red'],uncertain:['Revisar','red'],not_configured:['Local','gray']}; const v=map[status]||[status,'gray']; return `<span class="badge ${v[1]}">${v[0]}</span>`; };
  const punchLabel = (type) => ({entry:'Entrada',exit:'Salida',break_start:'Inicio de comida',break_end:'Regreso de comida'}[type]||type);

  window.CaneIT = { api, toast, esc, dateFmt, state, can, initials, privacyCard: () => privacyCard(), afterLogin: (data) => afterLogin(data), logout: (show) => logout(show), refreshUser: () => refreshUser(), reloadView: () => navigate(state.view), go: (view) => navigate(view) };
  function showLogin(){ $('login-view').classList.remove('hidden'); $('app-view').classList.add('hidden'); }
  function showApp(){ $('login-view').classList.add('hidden'); $('app-view').classList.remove('hidden'); $('user-name').textContent=state.user.full_name; $('user-role').textContent=state.user.role_name||'Empleado'; $('user-avatar').textContent=initials(state.user.full_name); document.querySelectorAll('#navigation [data-view]').forEach(el=>el.classList.toggle('hidden',!canView(el.dataset.view))); titles.control=can('license.view')?'Servicios y configuración':'Configuración'; document.querySelector('#navigation [data-view=control]').textContent=titles.control; if(window.CaneITAccess)window.CaneITAccess.badge(); }
  async function refreshUser(){ state.user=await api('/api/auth/me'); showApp(); return state.user; }
  async function afterLogin(data){
    state.token=data.access_token; state.user=data.user; sessionStorage.setItem('attendance_token',state.token);
    if(data.session_scope && data.session_scope!=='full'){ window.CaneITAccess.restricted(data); return; }
    if(state.user.role!=='employee')await ensurePanelAccepted();
    state.gisConfig=await api('/api/gis/config'); showApp(); window.CaneITControl?.applyBranding(); await navigate((location.hash||'').slice(1)||firstView());
    requireBackupPassword();
  }
  // 0.9.2: without the backup password there is no backup at all. Whoever can configure it is asked right away.
  async function requireBackupPassword(){
    if(!can('system.edit')||!can('license.edit'))return;  // backups belong to the platform, not to client companies
    let cfg;try{cfg=await api('/api/admin/system/settings');}catch{return;}
    const group=(cfg.groups||[]).find(g=>g.id==='backups')||{};const values=group.values||cfg.backups||{};
    const pw=values.backup_password;if(pw&&pw.configured)return;
    const holder=document.createElement('div');
    holder.innerHTML=`<div class="modal-backdrop" role="presentation"><section class="access-modal" role="dialog" aria-modal="true" aria-labelledby="bk-title"><div class="modal-header"><div><h3 id="bk-title">Configura los respaldos</h3><p>Este servidor no tiene contraseña de respaldos, así que <b>no se está respaldando</b>. Defínela ahora: cada noche se crea un respaldo completo cifrado con la base, las llaves y el certificado.</p></div></div><form id="bk-form" class="form-grid"><div class="field full"><label for="bk-pass">Contraseña de respaldos (mínimo 12 caracteres)</label><input id="bk-pass" type="password" autocomplete="new-password" minlength="12" required></div><div class="field full"><label for="bk-pass2">Confírmala</label><input id="bk-pass2" type="password" autocomplete="new-password" minlength="12" required></div><div class="field full"><label for="bk-dir">Carpeta fuera del servidor (recomendado)</label><input id="bk-dir" placeholder="\\\\servidor\\respaldos o E:\\Respaldos"></div><p class="field full hint">Guarda la contraseña fuera del servidor: sin ella el respaldo no se puede abrir.</p><p id="bk-error" class="form-error full"></p><div class="modal-actions full"><button class="btn btn-primary" type="submit">Guardar y respaldar</button></div></form></section></div>`;
    document.body.appendChild(holder);holder.querySelector('#bk-pass').focus();
    holder.querySelector('#bk-form').addEventListener('submit',async e=>{e.preventDefault();const p=holder.querySelector('#bk-pass').value,p2=holder.querySelector('#bk-pass2').value,dir=holder.querySelector('#bk-dir').value.trim();
      if(p!==p2){holder.querySelector('#bk-error').textContent='Las contraseñas no coinciden.';return;}
      try{const body={backup_password:p};if(dir)body.backup_copy_dir=dir;await api('/api/admin/system/settings/backups',{method:'PUT',body:JSON.stringify(body)});
        holder.remove();toast('Contraseña de respaldos guardada.');try{const r=await api('/api/admin/system/backups',{method:'POST'});toast('Respaldo cifrado creado: '+r.file);}catch(err){toast(err.message,true);}}
      catch(err){holder.querySelector('#bk-error').textContent=err.message;}});
  }
  function firstView(){ return ['dashboard','employees','punches','reports','anomalies','access','security','geofences','system'].find(canView)||'dashboard'; }
  function logout(show=true){if(show&&state.token)fetch('/api/auth/logout',{method:'POST',headers:{Authorization:`Bearer ${state.token}`}}).catch(()=>{});state.token=null;state.user=null;sessionStorage.removeItem('attendance_token');showLogin();window.CaneITControl?.applyBranding();if(show)toast('Sesión cerrada.');}

  $('login-form').addEventListener('submit', async e=>{
    e.preventDefault(); $('login-error').textContent='';
    try{const data=await api('/api/auth/login',{method:'POST',body:JSON.stringify({username:$('login-user').value.trim(),password:$('login-pass').value})});$('login-pass').value='';if(data.mfa_required){window.CaneITAccess.mfa(data);return;}await afterLogin(data);}
    catch(err){$('login-error').textContent=err.message;}
  });
  $('logout-btn').addEventListener('click',()=>logout());
  window.addEventListener('hashchange',()=>{const v=(location.hash||'').slice(1);if(state.user&&v&&v!==state.view)navigate(v);});
  $('menu-toggle').addEventListener('click',()=>$('sidebar').classList.toggle('open'));
  $('navigation').addEventListener('click',e=>{const btn=e.target.closest('[data-view]');if(btn)navigate(btn.dataset.view);});

  async function navigate(view){
    if(!titles[view] || !canView(view)) view=firstView();
    if(view!=='integration') state.acting=null;
    state.view=view;
    if((location.hash||'').slice(1)!==view)history.replaceState(null,'',`#${view}`);
    document.querySelectorAll('.view').forEach(el=>el.classList.add('hidden'));
    $(`view-${view}`).classList.remove('hidden');
    document.querySelectorAll('.nav-item').forEach(el=>el.classList.toggle('active',el.dataset.view===view));
    $('page-title').textContent=titles[view];$('top-eyebrow').textContent=(view==='integration'||view==='sync')?'Conectividad y sincronización':'Panel de control';$('sidebar').classList.remove('open');
    try{
      if(view==='dashboard')await renderDashboard();
      if(view==='employees')await renderEmployees();
      if(view==='geofences')await renderGeofences();
      if(view==='punches')await renderPunches();
      if(view==='integration')await renderIntegration();
      if(view==='sync')await renderSyncQueue();
      if(view==='reports')await renderReports();
      if(view==='license')await renderLicense();
      if(view==='anomalies')await renderAnomalies();
      if(view==='access')await window.CaneITAccess.renderUsers($('view-access'));
      if(view==='security')await window.CaneITAccess.renderLog($('view-security'));
      if(view==='system')await renderSystem();
      if(view==='control')await window.CaneITControl.render($('view-control'));
      if(view==='companies')await window.CaneITCompanies.render($('view-companies'));
      if(view==='schedules')await window.CaneITSchedules.render($('view-schedules'));
      if(view==='leaves')await window.CaneITSchedules.renderLeaves($('view-leaves'));
      if(view==='overtime')await window.CaneITSchedules.renderOvertime($('view-overtime'));
    }catch(err){toast(err.message,true);}
  }

  function stat(title,value,note,ico){return `<article class="stat-card"><div class="stat-top"><span>${title}</span><span class="stat-icon">${ico}</span></div><div class="stat-value">${value}</div><div class="stat-note">${note}</div></article>`;}
  async function loadGeofences(){state.geofences=await api('/api/admin/geofences');return state.geofences;}
  async function loadUsers(){state.users=await api('/api/admin/users');return state.users;}
  async function loadPunches(){return api('/api/admin/punches?limit=80');}

  async function renderDashboard(){
    state.dashboard=await api('/api/dashboard');
    const employee=state.user.role==='employee';
    const stats=employee?[
      stat('Mis checadas de hoy',state.dashboard.today_punches,'Registros del día','◷'),
      stat('Total de registros',state.dashboard.total_punches,'Historial acumulado','▤'),
      stat('Pendientes de sincronizar',state.dashboard.pending_sync,'Estado de integración','↻')
    ].join(''):[
      stat('Empleados activos',state.dashboard.employees,'Cuentas habilitadas','♙'),
      stat('Geocercas activas',state.dashboard.active_geofences,'Ubicaciones autorizadas','◎'),
      stat('Checadas de hoy',state.dashboard.today_punches,'Todos los empleados','◷'),
      stat('Sincronización pendiente',state.dashboard.pending_sync,'BioStar X / middleware','↻')
    ].join('');
    const quick=employee?`<div class="panel"><div class="panel-head"><h4>Registrar asistencia</h4><span>Validación de ubicación requerida</span></div><div class="employee-clock"><div class="clock-label">Hora del dispositivo</div><div class="clock-time" id="live-clock">--:--:--</div><p>La hora oficial del registro será asignada por el servidor.</p></div><div class="punch-buttons">${[['entry','↗','Entrada'],['exit','↙','Salida'],['break_start','Ⅱ','Comida'],['break_end','▶','Regreso']].map(v=>`<button class="punch-btn" data-punch="${v[0]}"><span>${v[1]}</span>${v[2]}</button>`).join('')}</div><div class="helper">Activa los servicios de ubicación y permite el acceso del navegador. Al pulsar una checada se consulta tu ubicación en ese momento para validar la asistencia; no hay rastreo continuo. El servidor comprobará geocerca, horario y precisión GPS.</div></div>`:
      `<div class="panel"><div class="panel-head"><h4>Accesos rápidos</h4><span>Administración</span></div><div class="quick-actions"><button class="quick-link" data-go="employees"><span class="quick-ico">♙</span><span><b>Administrar empleados</b><small>Dar de alta personal y enviar su código QR</small></span></button><button class="quick-link" data-go="geofences"><span class="quick-ico">◎</span><span><b>Configurar geocercas</b><small>Definir radios y horarios autorizados</small></span></button>${can('integration.view')?'<button class="quick-link" data-go="integration"><span class="quick-ico">⌘</span><span><b>Conectar BioStar X</b><small>Probar credenciales y dispositivo virtual</small></span></button><button class="quick-link" data-go="sync"><span class="quick-ico">⇅</span><span><b>Cola de eventos</b><small>Supervisar transferencias y conciliaciones</small></span></button>':''}</div></div>`;
    $('view-dashboard').innerHTML=`<div class="page-heading"><div><h3>${employee?'Hola, '+esc(state.user.full_name):'Vista general'}</h3><p>${employee?'Registra tu asistencia desde una ubicación autorizada.':'Indicadores de operación y estado de la plataforma.'}</p></div>${!employee?'<div class="actions"><button class="btn btn-secondary" data-go="punches">Ver checadas</button></div>':''}</div><div class="stats-grid">${stats}</div><div class="grid-two"><div class="panel"><div class="panel-head"><h4>${employee?'Ubicaciones permitidas':'Mapa de geocercas'}</h4><span>Vista geográfica</span></div><div id="dashboard-map" class="map"></div></div>${quick}</div>`;
    $('view-dashboard').querySelectorAll('[data-go]').forEach(b=>b.addEventListener('click',()=>navigate(b.dataset.go)));
    if(!can('integration.view'))$('view-dashboard').querySelectorAll('[data-go=integration],[data-go=sync]').forEach(el=>el.remove());
    if(employee)$('view-dashboard').querySelectorAll('[data-punch]').forEach(b=>b.addEventListener('click',()=>submitPunch(b.dataset.punch,b)));
    try{const fences=await loadGeofences();makeMap('dashboard-map',fences);}catch(e){toast(e.message,true);}
    if(employee){const tick=()=>{const el=$('live-clock');if(el)el.textContent=new Date().toLocaleTimeString('es-MX');};tick();setInterval(tick,1000);}
  }

  // 1.0.0: two separate boxes, each with its document: the terms (public page) and the company's notice (shown here).
  function legalModal({title,intro,boxes,body='',onAccept}){
    return new Promise(resolve=>{
      const holder=document.createElement('div');
      holder.innerHTML=`<div class="modal-backdrop"><section class="access-modal" role="dialog" aria-modal="true" aria-labelledby="legal-title"><div class="modal-header"><div><h3 id="legal-title">${title}</h3><p class="muted">${intro}</p></div></div>${body}<form class="form-stack legal-boxes">${boxes.map(b=>`<label class="check-line"><input type="checkbox" name="${b.name}" required> <span>${b.label}</span></label>`).join('')}<p class="form-error" role="alert"></p><div class="form-actions">${onAccept.optional?'<button class="btn btn-secondary" type="button" data-act="no">Ahora no</button>':''}<button class="btn btn-primary" type="submit">Aceptar y continuar</button></div></form></section></div>`;
      document.body.appendChild(holder);
      holder.querySelector('[data-act=no]')?.addEventListener('click',()=>{holder.remove();resolve(false);});
      holder.querySelectorAll('[data-scroll]').forEach(b=>b.addEventListener('click',e=>{e.preventDefault();const t=holder.querySelector(b.dataset.scroll);t.scrollIntoView({block:'nearest'});t.focus();}));
      holder.querySelector('form').addEventListener('submit',async e=>{e.preventDefault();const f=e.target;
        try{await onAccept(Object.fromEntries(boxes.map(b=>[b.name,f.elements[b.name].checked])));holder.remove();resolve(true);}
        catch(err){f.querySelector('.form-error').textContent=err.message;}});
    });
  }
  const docLink=(href,text)=>href[0]==='#'?`<button type="button" class="link-button" data-scroll="${href}">${text}</button>`:`<a href="${href}" target="_blank" rel="noopener">${text}</a>`;

  async function ensurePrivacyAccepted(){
    const notice=await api('/api/privacy/notice');
    if(!notice.required||notice.accepted)return true;
    const accept=async v=>api('/api/privacy/accept',{method:'POST',body:JSON.stringify(v)});accept.optional=true;
    return legalModal({title:'Antes de tu primera checada',intro:'Lee el aviso de privacidad de tu empresa y los términos de uso.',
      body:`<div id="notice-text" class="helper" tabindex="0" style="white-space:pre-wrap;max-height:40vh;overflow:auto;font-size:13px">${esc(notice.text)}</div>`,
      boxes:[{name:'terms',label:`Acepto los ${docLink('/legal/terminos','Términos y condiciones')}`},
             {name:'privacy',label:`Leí y acepto el ${docLink('#notice-text','Aviso de privacidad')} de mi empresa`}],onAccept:accept});
  }

  async function ensurePanelAccepted(){
    const status=await api('/api/auth/legal');
    if(!status.pending.length)return;
    await legalModal({title:'Términos y aviso de privacidad',intro:status.ready?'Para usar el panel acepta los dos documentos. Cada aceptación queda registrada con fecha, hora y versión.':'El proveedor todavía no completa sus datos legales; podrás aceptar cuando lo haga.',
      boxes:[{name:'terminos',label:`Acepto los ${docLink('/legal/terminos','Términos y condiciones')}, incluido el contrato de encargo de datos, en nombre de mi empresa`},
             {name:'privacidad',label:`Leí y acepto el ${docLink('/legal/privacidad','Aviso de privacidad')}`}],
      onAccept:v=>api('/api/auth/legal/accept',{method:'POST',body:JSON.stringify(v)})});
  }

  async function submitPunch(type,button){
    try{if(!(await ensurePrivacyAccepted()))return;}catch(err){toast(err.message,true);return;}
    if(!navigator.geolocation){toast('Este dispositivo no permite obtener la ubicación.',true);return;}
    button.disabled=true;button.textContent='Obteniendo ubicación…';
    navigator.geolocation.getCurrentPosition(async pos=>{
      try{
        const body={punch_type:type,latitude:pos.coords.latitude,longitude:pos.coords.longitude,accuracy_m:Math.max(1,pos.coords.accuracy||9999),device_id:deviceId(),idempotency_key:(crypto.randomUUID?crypto.randomUUID():`${Date.now()}-${Math.random().toString(36).slice(2)}`)};
        const result=await api('/api/mobile/punch',{method:'POST',body:JSON.stringify(body)});
        toast(`${punchLabel(type)} registrada. ${Math.round(result.distance_m)} m del centro autorizado.`);
        await renderDashboard();
      }catch(err){toast(err.message,true);button.disabled=false;button.innerHTML=`<span>↗</span>${punchLabel(type)}`;}
    },err=>{toast(err.code===1?'Debes permitir el acceso a la ubicación.':'No fue posible obtener una ubicación precisa.',true);button.disabled=false;button.textContent=punchLabel(type);},{enableHighAccuracy:true,timeout:15000,maximumAge:0});
  }

  const sourceStatusLabel = (value) => ({active:'Activo en BioStar X',disabled:'Deshabilitado en BioStar X',expired:'Vigencia vencida',not_yet_active:'Aún no vigente'}[value]||value);
  const punchTypes = [['entry','Entrada'],['exit','Salida'],['break_start','Inicio de comida'],['break_end','Regreso de comida']];
  const mobileAccessStatusLabel = value => ({authorized:'Autorizado para checar',no_account:'Sin cuenta móvil',account_suspended:'Cuenta CANE-IT suspendida',source_disabled:'Bloqueado: BioStar X deshabilitado',source_expired:'Bloqueado: usuario BioStar X vencido',source_not_yet_active:'Bloqueado: usuario BioStar X aún no vigente',not_enabled:'Checadas no habilitadas',pending:'Autorización aún no vigente',policy_expired:'Autorización vencida',no_geofences:'Sin geocercas asignadas',no_active_geofences:'Sin geocercas activas'}[value]||'No autorizado');
  const localDateTimeValue = (value) => {
    if(!value)return '';
    const d=new Date(value);if(Number.isNaN(d.getTime()))return '';
    const pad=n=>String(n).padStart(2,'0');
    return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  };
  const dateTimePayload = (value) => value ? new Date(value).toISOString() : null;

  async function renderEmployees(){
    const [employees,geofences,runs,status,held] = await Promise.all([
      api('/api/admin/biostar/employees'),
      api('/api/admin/geofences'),
      can('integration.view')?api('/api/admin/biostar/sync-runs?limit=5').catch(()=>[]):[],
      can('integration.view')?api('/api/admin/integrations/biostar/status').catch(()=>({})):{},
      can('employees.sync')?api('/api/admin/biostar/pending-removals').catch(()=>({pending:null})):{pending:null}
    ]);
    // BioStar X only shows up when the platform turned it on for this company (the server drops its permissions otherwise)
    const biostar=can('integration.view');
    const pend=held?.pending;const canSync=can('employees.sync');
    const linked=employees.filter(e=>e.mobile_account).length;
    const enabled=employees.filter(e=>e.mobile_access_status==='authorized').length;
    const sourceActive=employees.filter(e=>e.source_status==='active').length;
    $('view-employees').innerHTML=`
      <div class="page-heading"><div><h3>Directorio de empleados</h3><p>${biostar?'Agrega empleados aquí o tráelos de BioStar X. ':'Agrega a tu personal uno por uno o desde un archivo CSV. '}Después crea su cuenta móvil y envíale el código QR.</p></div><div class="actions">${can('employees.create')?'<button id="add-employee" class="btn btn-primary">Agregar empleado</button><button id="import-employees" class="btn btn-secondary">Importar CSV</button>':''}${biostar&&canSync?'<button id="sync-biostar-directory" class="btn btn-secondary">Sincronizar BioStar X</button>':''}${can('integration.edit')?'<button id="go-biostar-config" class="btn btn-secondary">Configuración</button>':''}</div></div>
      ${pend?`<div class="alert-card removal-hold"><div><strong>Se detuvieron ${pend.count} bajas del directorio</strong><p>La última sincronización recibió ${pend.total_received} empleados de BioStar X y faltaban ${pend.count} de ${pend.active} activos. Puede ser una respuesta incompleta (permisos, grupo equivocado o paginación), así que no se dio de baja a nadie. Revisa en BioStar X antes de confirmar.</p><small>Faltan, entre otros: ${pend.sample.map(esc).join(', ')}${pend.count>pend.sample.length?'…':''}</small></div>${canSync?`<div class="alert-actions"><button id="discard-removals" class="btn btn-secondary">Descartar</button><button id="confirm-removals" class="btn btn-danger">Confirmar ${pend.count} bajas</button></div>`:''}</div>`:''}
      <div class="stats-grid">
        <div class="stat-card"><div class="stat-top">Empleados<span class="stat-icon">♙</span></div><div class="stat-value">${employees.length}</div><div class="stat-note">${biostar?'Alta manual y BioStar X':'En el directorio'}</div></div>
        <div class="stat-card"><div class="stat-top">Activos<span class="stat-icon">✓</span></div><div class="stat-value">${sourceActive}</div><div class="stat-note">No dados de baja ni vencidos</div></div>
        <div class="stat-card"><div class="stat-top">Cuentas móviles<span class="stat-icon">▣</span></div><div class="stat-value">${linked}</div><div class="stat-note">Credenciales independientes de CANE-IT</div></div>
        <div class="stat-card"><div class="stat-top">Autorizados a checar<span class="stat-icon">◎</span></div><div class="stat-value">${enabled}</div><div class="stat-note">Cuenta activa, política habilitada y origen vigente</div></div>
      </div>
      <div class="table-card"><div class="table-toolbar"><div><h4>Personal (${employees.length})</h4>${biostar?`<small class="muted">Última sincronización con BioStar X: ${status.last_employee_sync?.finished_at?dateFmt(status.last_employee_sync.finished_at):'Sin ejecutar'}</small>`:''}</div><div class="employee-toolbar"><input id="employee-search" class="search-input" placeholder="Buscar nombre, ID, departamento o correo…"><select id="employee-filter" class="search-input"><option value="all">Todos</option><option value="unlinked">Sin cuenta móvil</option><option value="linked">Con cuenta móvil</option><option value="enabled">Autorizados para checar</option><option value="disabled">Dados de baja o vencidos</option></select></div></div>
      <div class="table-scroll"><table><thead><tr><th>Empleado</th><th>Departamento</th><th>Estado</th><th>Cuenta CANE-IT</th><th>Permiso móvil</th><th>Geocercas</th><th>Administración</th></tr></thead><tbody id="employee-rows">${employees.map(e=>`<tr data-source-status="${esc(e.source_status)}" data-account="${e.mobile_account?'linked':'unlinked'}" data-enabled="${e.mobile_access_status==='authorized'?'yes':'no'}"><td><div class="person"><div class="person-dot">${esc(initials(e.name))}</div><div><strong>${esc(e.name)}</strong><small>${e.source==='local'?'':`ID BioStar X: ${esc(e.biostar_user_id)}, `}${esc(e.email||'sin correo')}</small></div></div></td><td>${esc(e.department||'—')}</td><td>${e.source_status==='active'?'<span class="badge green">Activo</span>':`<span class="badge red">${esc(sourceStatusLabel(e.source_status))}</span>`}</td><td>${e.mobile_account?`<strong>${esc(e.mobile_account.username)}</strong><br>${e.mobile_account.active?'<span class="badge green">Cuenta activa</span>':'<span class="badge red">Cuenta suspendida</span>'}${appStatusHtml(e.mobile_account)}`:'<span class="badge gray">Sin cuenta</span>'}</td><td>${e.mobile_access_status==='authorized'?'<span class="badge green">Autorizado</span>':`<span class="badge amber">${esc(mobileAccessStatusLabel(e.mobile_access_status))}</span>`}</td><td>${esc((e.mobile_access?.geofence_names||[]).join(', ')||'Sin asignar')}</td><td class="employee-actions">${can('employees.edit')?`<button class="btn btn-secondary set-schedule" data-id="${esc(e.biostar_user_id)}">Horario</button>`:''}${e.source==='local'&&can('employees.edit')?`<button class="btn btn-secondary edit-employee" data-id="${esc(e.biostar_user_id)}">Editar datos</button>`:''}<button class="btn btn-secondary configure-mobile" data-id="${esc(e.biostar_user_id)}">${e.mobile_account?'Configurar':'Crear cuenta'}</button>${e.mobile_account&&e.mobile_account.active&&can('employees.edit')?`<button class="btn btn-secondary invite-app" data-id="${esc(e.biostar_user_id)}">${e.mobile_account.device||e.mobile_account.invitation?'Nuevo código QR':'Invitar a la app'}</button>`:''}${e.mobile_account?`<button class="btn btn-secondary toggle-local-account" data-id="${e.mobile_account.id}" data-active="${!e.mobile_account.active}">${e.mobile_account.active?'Suspender cuenta':'Reactivar cuenta'}</button>`:''}</td></tr>`).join('')||'<tr><td colspan="7" class="empty">Todavía no hay empleados. Pulsa «Agregar empleado» o «Importar CSV».</td></tr>'}</tbody></table></div></div>
      ${biostar?`<div class="content-grid employee-lower"><div class="sync-card"><h4>Últimas sincronizaciones</h4>${runs.map(r=>`<div class="sync-row"><span>${r.trigger==='scheduled'?'Automática':'Manual'} · ${r.finished_at?dateFmt(r.finished_at):dateFmt(r.started_at)}<br><small>${r.total} empleados · ${r.created} nuevos · ${r.updated} actualizados · ${r.unchanged} sin cambios${r.error_message?`<br><span class=\"danger-text\">${esc(r.error_message)}</span>`:''}</small></span><strong>${r.status==='success'?'<span class="badge green">Correcta</span>':'<span class="badge red">Error</span>'}</strong></div>`).join('')||'<p class="muted">Todavía no hay sincronizaciones registradas.</p>'}</div><div class="sync-card"><h4>Reglas de administración</h4><p>La sincronización solo lee el directorio de BioStar X. No cambia tarjetas, PIN, biometría, grupos ni permisos de puertas.</p><p>Una cuenta móvil solo puede checar cuando el usuario de origen está vigente, la cuenta CANE-IT está activa, el permiso móvil está habilitado y la geocerca y el tipo de movimiento están autorizados.</p><p>${status.employee_sync_enabled?(status.configured?`Sincronización automática: cada ${status.employee_sync_interval_minutes} minutos.`:'Sincronización automática habilitada; espera la configuración de credenciales BioStar X.'):'Sincronización automática desactivada.'}</p></div></div>`:''}
      <div id="mobile-access-modal"></div>`;

    $('sync-biostar-directory')?.addEventListener('click',async()=>{
      const button=$('sync-biostar-directory');button.disabled=true;button.textContent='Sincronizando…';
      try{const r=await api('/api/admin/biostar/sync',{method:'POST'});toast(r.removal_held?`Sincronización hecha, pero se detuvieron ${r.removal_held} bajas: revisa el aviso.`:`Sincronización correcta: ${r.total} empleados, ${r.created} nuevos y ${r.updated} actualizados.`,Boolean(r.removal_held));await renderEmployees();}
      catch(err){toast(err.message,true);button.disabled=false;button.textContent='Sincronizar BioStar X';}
    });
    $('go-biostar-config')?.addEventListener('click',()=>navigate('integration'));
    $('add-employee')?.addEventListener('click',()=>openEmployeeForm(null));
    $('import-employees')?.addEventListener('click',openImport);
    $('view-employees').querySelectorAll('.set-schedule').forEach(b=>b.addEventListener('click',()=>window.CaneITSchedules.openAssign($('mobile-access-modal'),employees.find(e=>e.biostar_user_id===b.dataset.id),renderEmployees)));
    $('view-employees').querySelectorAll('.edit-employee').forEach(b=>b.addEventListener('click',()=>openEmployeeForm(employees.find(e=>e.biostar_user_id===b.dataset.id))));
    $('confirm-removals')?.addEventListener('click',async()=>{if(!confirm(`Se darán de baja ${pend.count} empleados en CANE-IT y se les retirará la checada móvil. ¿Continuar?`))return;try{const r=await api('/api/admin/biostar/pending-removals/confirm',{method:'POST'});toast(`${r.removed} bajas aplicadas; ${r.mobile_access_revoked} accesos móviles retirados.`);renderEmployees();}catch(err){toast(err.message,true);}});
    $('discard-removals')?.addEventListener('click',async()=>{try{await api('/api/admin/biostar/pending-removals',{method:'DELETE'});toast('Aviso descartado. Nadie fue dado de baja.');renderEmployees();}catch(err){toast(err.message,true);}});
    const applyEmployeeFilter=()=>{const q=$('employee-search').value.toLocaleLowerCase('es-MX');const filter=$('employee-filter').value;$('employee-rows').querySelectorAll('tr[data-source-status]').forEach(row=>{const matchesText=row.textContent.toLocaleLowerCase('es-MX').includes(q);let matchesFilter=true;if(filter==='unlinked')matchesFilter=row.dataset.account==='unlinked';if(filter==='linked')matchesFilter=row.dataset.account==='linked';if(filter==='enabled')matchesFilter=row.dataset.enabled==='yes';if(filter==='disabled')matchesFilter=row.dataset.sourceStatus!=='active';row.classList.toggle('hidden',!(matchesText&&matchesFilter));});};
    $('employee-search').addEventListener('input',applyEmployeeFilter);$('employee-filter').addEventListener('change',applyEmployeeFilter);
    $('view-employees').querySelectorAll('.invite-app').forEach(button=>button.addEventListener('click',()=>openInviteModal(employees.find(e=>e.biostar_user_id===button.dataset.id))));
    $('view-employees').querySelectorAll('.configure-mobile').forEach(button=>button.addEventListener('click',()=>openMobileAccessModal(employees.find(e=>e.biostar_user_id===button.dataset.id),geofences)));
    $('view-employees').querySelectorAll('.toggle-local-account').forEach(button=>button.addEventListener('click',async()=>{try{await api(`/api/admin/users/${button.dataset.id}/active?active=${button.dataset.active}`,{method:'PATCH'});toast(button.dataset.active==='true'?'Cuenta móvil reactivada.':'Cuenta móvil suspendida.');await renderEmployees();}catch(err){toast(err.message,true);}}));
  }

  // 1.0.0: the company's own directory (employees added here, not from BioStar X)
  function openEmployeeForm(employee){
    const modal=$('mobile-access-modal');const v=k=>esc(employee?.[k]||'');
    modal.innerHTML=`<div class="modal-backdrop" role="presentation"><section class="access-modal" role="dialog" aria-modal="true" aria-labelledby="emp-title"><div class="modal-header"><div><h3 id="emp-title">${employee?'Editar empleado':'Agregar empleado'}</h3><p>Solo el nombre es obligatorio. El correo sirve para enviarle su código QR.</p></div><button type="button" class="modal-close" data-close aria-label="Cerrar">×</button></div>
      <form id="emp-form" class="form-grid"><div class="field full"><label for="emp-name">Nombre completo</label><input id="emp-name" name="name" required minlength="2" maxlength="160" value="${v('name')}"></div>
      <div class="field"><label for="emp-email">Correo</label><input id="emp-email" name="email" type="email" maxlength="180" value="${v('email')}" placeholder="persona@empresa.com"></div>
      
      <div class="field"><label for="emp-dept">Departamento</label><input id="emp-dept" name="department" maxlength="120" value="${v('department')}"></div>
      <div class="field"><label for="emp-title-in">Puesto</label><input id="emp-title-in" name="title" maxlength="120" value="${v('title')}"></div>
      ${employee?`<div class="field full"><label class="check-line"><input type="checkbox" name="disabled" ${employee.biostar_disabled?'checked':''}> Dado de baja (su teléfono deja de poder checar)</label></div>`:''}
      <div class="form-actions full"><button type="button" class="btn btn-secondary" data-close>Cancelar</button><button class="btn btn-primary" type="submit">${employee?'Guardar cambios':'Agregar'}</button></div></form></section></div>`;
    modal.querySelectorAll('[data-close]').forEach(b=>b.addEventListener('click',()=>{modal.innerHTML='';}));
    $('emp-name').focus();
    $('emp-form').addEventListener('submit',async e=>{e.preventDefault();const f=e.currentTarget;const btn=f.querySelector('[type=submit]');btn.disabled=true;
      const body={name:f.name.value,email:f.email.value.trim()||null,department:f.department.value,title:f.title.value,disabled:!!f.disabled?.checked};
      try{await api(employee?`/api/admin/directory/employees/${encodeURIComponent(employee.biostar_user_id)}`:'/api/admin/directory/employees',{method:employee?'PUT':'POST',body:JSON.stringify(body)});toast(employee?'Datos guardados.':'Empleado agregado. Ahora puedes crear su cuenta móvil.');await renderEmployees();}
      catch(err){toast(err.message,true);btn.disabled=false;}});
  }
  function openImport(){
    const modal=$('mobile-access-modal');
    modal.innerHTML=`<div class="modal-backdrop" role="presentation"><section class="access-modal" role="dialog" aria-modal="true" aria-labelledby="imp-title"><div class="modal-header"><div><h3 id="imp-title">Importar empleados</h3><p>Un archivo CSV con encabezados: <code>nombre</code> (obligatorio), <code>correo</code>, <code>departamento</code>, <code>puesto</code>. Sirve el que exporta Excel.</p></div><button type="button" class="modal-close" data-close aria-label="Cerrar">×</button></div>
      <form id="imp-form" class="form-grid"><div class="field full"><label for="imp-file">Archivo</label><input id="imp-file" type="file" accept=".csv,text/csv" required></div>
      <p class="helper full">Si una fila tiene un error no se importa nada: corrige el archivo y vuelve a subirlo.</p><div id="imp-errors" class="full" role="alert"></div>
      <div class="form-actions full"><button type="button" class="btn btn-secondary" data-close>Cancelar</button><button class="btn btn-primary" type="submit">Importar</button></div></form></section></div>`;
    modal.querySelectorAll('[data-close]').forEach(b=>b.addEventListener('click',()=>{modal.innerHTML='';}));
    $('imp-form').addEventListener('submit',async e=>{e.preventDefault();const btn=e.currentTarget.querySelector('[type=submit]');const file=$('imp-file').files[0];if(!file)return;btn.disabled=true;
      try{const r=await api('/api/admin/directory/import',{method:'POST',body:JSON.stringify({csv:await file.text()})});
        if(r.errors.length){$('imp-errors').innerHTML=`<p class="danger-text">No se importó nada. Corrige ${r.errors.length===1?'esta fila':`estas ${r.errors.length} filas`}:</p><ul>${r.errors.slice(0,20).map(x=>`<li>Fila ${x.line}: ${esc(x.error)}</li>`).join('')}</ul>${r.errors.length>20?`<p class="muted">Y ${r.errors.length-20} más.</p>`:''}`;btn.disabled=false;return;}
        toast(`${r.created} empleados importados.`);await renderEmployees();}
      catch(err){toast(err.message,true);btn.disabled=false;}});
  }

  const inviteLabel=v=>({pending:'Invitación pendiente',used:'App activada',expired:'Invitación vencida',revoked:'Invitación cancelada'}[v]||v);
  const emailLabel=v=>({sent:'correo enviado',failed:'el correo falló',no_email:'sin correo',smtp_not_configured:'correo no configurado',not_requested:'código mostrado en pantalla'}[v]||v);
  function appStatusHtml(acc){
    if(acc.device)return `<br><span class="badge blue" title="Último uso: ${esc(dateFmt(acc.device.last_used_at))}">App en ${esc(acc.device.name||(acc.device.platform==='ios'?'iPhone':'Android'))}</span>`;
    const inv=acc.invitation;if(!inv)return '<br><span class="badge gray">App sin activar</span>';
    const color={pending:'amber',used:'green',expired:'red',revoked:'gray'}[inv.status]||'gray';
    return `<br><span class="badge ${color}" title="${esc(inv.email_error||'')}">${esc(inviteLabel(inv.status))}${inv.status==='pending'?` · ${esc(emailLabel(inv.email_status))}`:''}</span>`;
  }
  function openInviteModal(employee){
    if(!employee||!employee.mobile_account)return;
    const acc=employee.mobile_account;const modal=$('mobile-access-modal');
    modal.innerHTML=`<div class="modal-backdrop" role="presentation"><section class="access-modal invite-modal" role="dialog" aria-modal="true" aria-labelledby="invite-title"><div class="modal-header"><div><h3 id="invite-title">Invitar a la app móvil</h3><p>${esc(employee.name)} · ${esc(acc.username)}</p></div><button type="button" class="modal-close" id="invite-close" aria-label="Cerrar">×</button></div>
      <form id="invite-form"><p class="helper">Se genera un código QR nuevo, de un solo uso. ${acc.device?'<b>El teléfono que usa ahora la app dejará de funcionar cuando se active el nuevo.</b> ':''}Cualquier código anterior pendiente queda cancelado.</p>
      <div class="form-grid"><div class="field full"><label class="check-line"><input type="checkbox" name="send_email" ${employee.email?'checked':''}> Enviar por correo</label></div><div class="field full"><label>Correo del empleado<input name="email" type="email" maxlength="200" value="${esc(employee.email||'')}" placeholder="persona@empresa.com"></label><small>Por omisión, el correo registrado en BioStar X.</small></div></div>
      <div class="form-actions"><button type="button" class="btn btn-secondary" id="invite-cancel">Cancelar</button><button class="btn btn-primary" type="submit">Generar código QR</button></div></form></section></div>`;
    const close=()=>{modal.innerHTML='';};$('invite-close').addEventListener('click',close);$('invite-cancel').addEventListener('click',close);
    $('invite-form').addEventListener('submit',async e=>{e.preventDefault();const f=e.currentTarget;const b=f.querySelector('[type=submit]');b.disabled=true;b.textContent='Generando…';
      try{const email=f.email.value.trim();const r=await api(`/api/admin/mobile/users/${acc.id}/invitation`,{method:'POST',body:JSON.stringify({send_email:f.send_email.checked,email:email||null})});await renderEmployees();showInvitation(employee,r);}
      catch(err){toast(err.message,true);b.disabled=false;b.textContent='Generar código QR';}});
  }
  function showInvitation(employee,r){
    const inv=r.invitation||{};const modal=$('mobile-access-modal');
    const mail=inv.email_status==='sent'?`<div class="notice green">✓ Invitación enviada a <b>${esc(inv.email_to)}</b>.</div>`:inv.email_status==='not_requested'?'':`<div class="notice amber">No se envió el correo: ${esc(inv.email_error||emailLabel(inv.email_status))} Muestra o imprime este código.</div>`;
    modal.innerHTML=`<div class="modal-backdrop" role="presentation"><section class="access-modal invite-modal" role="dialog" aria-modal="true" aria-labelledby="qr-title"><div class="modal-header"><div><h3 id="qr-title">Código de activación</h3><p>${esc(employee.name)}</p></div><button type="button" class="modal-close" id="qr-close" aria-label="Cerrar">×</button></div>
      ${mail}<div class="invite-qr" id="invite-print"><div class="qr-box">${r.qr_svg}</div><div class="qr-info"><p><b>1.</b> Instala la app <b>CANE-IT Asistencia</b>.</p><p><b>2.</b> Ábrela, toca «Escanear código QR» y apunta a este código.</p><p class="muted">O elige «Escribir el código»:</p><dl class="kv"><dt>Dirección</dt><dd><code>${esc(r.server)}</code></dd><dt>Código</dt><dd><code class="invite-code">${esc(r.code)}</code></dd><dt>Vence</dt><dd>${esc(r.expires_local)}</dd></dl><small class="muted">Funciona una sola vez. Este código no se vuelve a mostrar: si se pierde, genera otro.</small></div></div>
      <div class="form-actions"><button type="button" class="btn btn-secondary" id="qr-copy">Copiar enlace</button><button type="button" class="btn btn-secondary" id="qr-print">Imprimir</button><button type="button" class="btn btn-primary" id="qr-done">Listo</button></div></section></div>`;
    const close=()=>{modal.innerHTML='';};$('qr-close').addEventListener('click',close);$('qr-done').addEventListener('click',close);
    $('qr-copy').addEventListener('click',async()=>{try{await navigator.clipboard.writeText(r.link);toast('Enlace copiado. Envíalo solo al empleado.');}catch{prompt('Copia el enlace:',r.link);}});
    $('qr-print').addEventListener('click',()=>{document.body.classList.add('printing-invite');window.print();setTimeout(()=>document.body.classList.remove('printing-invite'),500);});
  }

  function openMobileAccessModal(employee,geofences){
    if(!employee)return;
    const isProvision=!employee.mobile_account;
    const policy=employee.mobile_access||{};
    const selectedTypes=policy.allowed_punch_types||['entry','exit','break_start','break_end'];
    const selectedFences=policy.allowed_geofence_ids||[];
    const modal=$('mobile-access-modal');
    modal.innerHTML=`<div class="modal-backdrop" role="presentation"><section class="access-modal" role="dialog" aria-modal="true" aria-labelledby="mobile-modal-title"><div class="modal-header"><div><h3 id="mobile-modal-title">${isProvision?'Crear cuenta de asistencia móvil':'Administrar permisos móviles'}</h3><p>${esc(employee.name)} · ID BioStar X ${esc(employee.biostar_user_id)}</p></div><button type="button" id="close-mobile-modal" class="modal-close" aria-label="Cerrar">×</button></div><form id="mobile-access-form"><div class="form-grid"><div class="field"><label>Usuario CANE-IT</label><input name="username" ${isProvision?'required pattern="[A-Za-z0-9_.-]{3,80}"':'readonly'} value="${isProvision?'':esc(employee.mobile_account.username)}" placeholder="nombre.apellido"></div><div class="field"><label>${isProvision?'Contraseña (opcional)':'Nueva contraseña (opcional)'}</label><input name="password" type="password" minlength="12" autocomplete="new-password" placeholder="${isProvision?'Vacía: entra solo con el código QR':'Mínimo 12 caracteres'}"></div>${isProvision?`<div class="field full"><label class="check-line"><input type="checkbox" name="send_invitation" checked> Enviar invitación a la app con código QR ${employee.email?`a <b>${esc(employee.email)}</b>`:'(no tiene correo en BioStar X: se mostrará el código en pantalla)'}</label><small>El código sirve una sola vez, en un solo teléfono, y vence a las 24 horas (se ajusta en Sistema → Red y acceso remoto).</small></div>`:''}<div class="field full"><label class="check-line"><input type="checkbox" name="enabled" ${policy.enabled?'checked':''}> Habilitar checadas móviles</label><small>Este permiso es independiente de los privilegios de acceso físico de BioStar X.</small></div><div class="field full"><label>Tipos de checada permitidos</label><div class="permission-checks">${punchTypes.map(([value,label])=>`<label class="check-line"><input type="checkbox" name="punch_type" value="${value}" ${selectedTypes.includes(value)?'checked':''}> ${label}</label>`).join('')}</div></div><div class="field full"><label>Geocercas autorizadas</label><div class="permission-checks fence-checks">${geofences.map(f=>`<label class="check-line"><input type="checkbox" name="geofence_id" value="${f.id}" ${selectedFences.includes(f.id)?'checked':''}> ${esc(f.name)} <small>(${f.radius_m} m)</small></label>`).join('')||'<small>No existen geocercas activas. Crea una antes de habilitar asistencia móvil.</small>'}</div></div><div class="field"><label>Válida desde (opcional)</label><input type="datetime-local" name="valid_from" value="${localDateTimeValue(policy.valid_from)}"></div><div class="field"><label>Válida hasta (opcional)</label><input type="datetime-local" name="valid_until" value="${localDateTimeValue(policy.valid_until)}"></div></div><div class="helper">La contraseña se almacena con hash Argon2 y no se sincroniza con BioStar X. Si suspendes la cuenta CANE-IT, el usuario no podrá iniciar sesión aunque BioStar X siga activo.</div><div class="form-actions"><button type="button" id="cancel-mobile-modal" class="btn btn-secondary">Cancelar</button><button type="submit" class="btn btn-primary">${isProvision?'Crear cuenta y guardar permisos':'Guardar permisos'}</button></div></form></section></div>`;
    const close=()=>{modal.innerHTML='';};
    $('close-mobile-modal').addEventListener('click',close);$('cancel-mobile-modal').addEventListener('click',close);
    modal.querySelector('.modal-backdrop').addEventListener('click',e=>{if(e.target.classList.contains('modal-backdrop'))close();});
    $('mobile-access-form').addEventListener('submit',async e=>{
      e.preventDefault();const f=new FormData(e.currentTarget);
      const body={enabled:f.get('enabled')==='on',allowed_punch_types:f.getAll('punch_type'),allowed_geofence_ids:f.getAll('geofence_id').map(Number),valid_from:dateTimePayload(f.get('valid_from')),valid_until:dateTimePayload(f.get('valid_until'))};
      if(!body.allowed_punch_types.length){toast('Selecciona al menos un tipo de checada.',true);return;}
      if(body.enabled&&!body.allowed_geofence_ids.length){toast('Selecciona al menos una geocerca para habilitar la cuenta.',true);return;}
      const submit=e.currentTarget.querySelector('button[type="submit"]');submit.disabled=true;submit.textContent='Guardando…';
      try{
        if(isProvision){body.username=String(f.get('username')).trim();const pw=String(f.get('password')||'');if(pw)body.password=pw;body.send_invitation=f.get('send_invitation')==='on';const r=await api(`/api/admin/biostar/employees/${encodeURIComponent(employee.biostar_user_id)}/mobile-account`,{method:'POST',body:JSON.stringify(body)});toast('Cuenta CANE-IT creada.');await renderEmployees();if(r.invitation)showInvitation(employee,r.invitation);else if(r.invitation_skipped)toast(r.invitation_skipped,true);return;}
        else{const password=String(f.get('password')||'');if(password)body.new_password=password;await api(`/api/admin/biostar/employees/${encodeURIComponent(employee.biostar_user_id)}/mobile-access`,{method:'PUT',body:JSON.stringify(body)});toast('Permisos de asistencia móvil actualizados.');}
        await renderEmployees();
      }catch(err){toast(err.message,true);submit.disabled=false;submit.textContent=isProvision?'Crear cuenta y guardar permisos':'Guardar permisos';}
    });
  }

  function mapLayer(map,fences){
    fences.forEach(f=>{
      const circle=L.circle([f.latitude,f.longitude],{radius:f.radius_m,color:'#2e6be6',weight:2,fillColor:'#4d83e6',fillOpacity:.13}).addTo(map);
      circle.bindPopup(`<strong>${esc(f.name)}</strong><br>Radio autorizado: ${f.radius_m} m`);
      L.circleMarker([f.latitude,f.longitude],{radius:5,color:'#fff',weight:2,fillColor:'#2e6be6',fillOpacity:1}).addTo(map);
    });
  }
  function makeMap(id,fences,clickHandler){
    if(!window.L){$(id).innerHTML='<div class="empty">El mapa necesita conexión a Internet. Puedes capturar las coordenadas manualmente.</div>';return null;}
    if(state.maps[id]){state.maps[id].remove();delete state.maps[id];}
    const map=L.map(id,{scrollWheelZoom:true}).setView(state.geoCenter,12);
    if(state.gisConfig?.online_maps===false){map.attributionControl.setPrefix('Mapa sin fondo: los mapas en línea están desactivados (Servicios y configuración → Privacidad)');}
    else{const tileUrl=state.gisConfig?.tile_url||'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
    L.tileLayer(tileUrl,{maxZoom:19,attribution:'<a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">© OpenStreetMap contributors</a>'}).addTo(map);}
    mapLayer(map,fences||[]);
    if(fences?.length===1){map.setView([fences[0].latitude,fences[0].longitude],15);}
    else if(fences?.length>1){const bounds=L.latLngBounds(fences.map(f=>[f.latitude,f.longitude]));if(bounds.isValid())map.fitBounds(bounds.pad(0.18),{maxZoom:14,padding:[24,24]});}
    if(clickHandler)map.on('click',e=>clickHandler(e.latlng));
    state.maps[id]=map;setTimeout(()=>map.invalidateSize(),160);return map;
  }
  function setDraftLocation(lat,lng,label=''){
    $('geo-lat').value=Number(lat).toFixed(7);$('geo-lon').value=Number(lng).toFixed(7);
    const labelEl=$('selected-address');if(labelEl)labelEl.textContent=label||`Punto seleccionado: ${Number(lat).toFixed(6)}, ${Number(lng).toFixed(6)}`;
    updateDraftPreview();
  }
  function updateDraftPreview(){
    const map=state.maps['geofence-map'];if(!map||!window.L||!$('geo-lat'))return;
    const lat=Number($('geo-lat').value),lng=Number($('geo-lon').value),radius=Number($('geo-radius')?.value||100);
    if(!Number.isFinite(lat)||!Number.isFinite(lng)||Math.abs(lat)>90||Math.abs(lng)>180)return;
    if(state.geoDraftLayer)map.removeLayer(state.geoDraftLayer);
    state.geoDraftLayer=L.layerGroup([
      L.circle([lat,lng],{radius:Math.max(RADIUS_MIN,Math.min(RADIUS_MAX,radius)),color:'#dd8a20',weight:2,fillColor:'#f3b34b',fillOpacity:.20,dashArray:'6 5'}),
      L.marker([lat,lng]).bindPopup('Centro de la geocerca en edición')
    ]).addTo(map);
  }
  async function reverseLookup(lat,lng){
    const requestId=++state.reverseLookupSeq;const label=$('selected-address');if(label)label.textContent='Consultando dirección aproximada…';
    try{const r=await api(`/api/admin/gis/reverse?lat=${encodeURIComponent(lat)}&lon=${encodeURIComponent(lng)}`);if(requestId!==state.reverseLookupSeq)return;const place=r.result;if(label)label.textContent=place?.display_name||'No se encontró una dirección; se conservarán las coordenadas.';}
    catch(err){if(requestId===state.reverseLookupSeq&&label)label.textContent=`No se pudo resolver la dirección: ${err.message} Las coordenadas siguen disponibles.`;}
  }
  function chooseSearchResult(item){
    const map=state.maps['geofence-map'];setDraftLocation(item.latitude,item.longitude,item.display_name);
    if(map){map.setView([item.latitude,item.longitude],17);updateDraftPreview();}
    const results=$('address-results');if(results)results.innerHTML='';
  }
  async function searchAddress(){
    const input=$('address-query'),button=$('address-search-button'),results=$('address-results');
    const q=input?.value.trim();if(!q){toast('Escribe una dirección o lugar para buscar.',true);return;}
    button.disabled=true;button.textContent='Buscando…';results.innerHTML='<div class="gis-loading">Consultando OpenStreetMap…</div>';
    try{
      const data=await api(`/api/admin/gis/search?q=${encodeURIComponent(q)}&limit=6`);
      if(!data.results.length){results.innerHTML='<div class="gis-empty">No se encontraron coincidencias. Prueba con calle, número, colonia y ciudad.</div>';return;}
      results.innerHTML=data.results.map((r,i)=>`<button type="button" class="gis-result" data-result="${i}"><strong>${esc(r.display_name)}</strong><small>${esc([r.category,r.type].filter(Boolean).join(' · '))}</small></button>`).join('');
      results.querySelectorAll('[data-result]').forEach(b=>b.addEventListener('click',()=>chooseSearchResult(data.results[Number(b.dataset.result)])));
    }catch(err){results.innerHTML=`<div class="gis-empty">${esc(err.message)}</div>`;}
    finally{button.disabled=false;button.textContent='Buscar dirección';}
  }
  function locateAdministrator(){
    if(!navigator.geolocation){toast('Este navegador no ofrece geolocalización.',true);return;}
    const b=$('locate-admin');b.disabled=true;b.textContent='Localizando…';
    navigator.geolocation.getCurrentPosition(async pos=>{
      const {latitude:lat,longitude:lng}=pos.coords;const map=state.maps['geofence-map'];setDraftLocation(lat,lng,'Ubicación actual del administrador');
      if(map)map.setView([lat,lng],17);await reverseLookup(lat,lng);b.disabled=false;b.textContent='Usar mi ubicación';
    },err=>{toast(err.code===1?'Debes permitir el acceso a la ubicación.':'No fue posible obtener tu ubicación.',true);b.disabled=false;b.textContent='Usar mi ubicación';},{enableHighAccuracy:true,timeout:15000,maximumAge:0});
  }
  async function loadGeoActivity(){
    const map=state.maps['geofence-map'];if(!map||!state.user||!(can('geofences.create')||can('geofences.edit')))return;
    const fenceId=$('activity-geofence')?.value||'';const daysCount=$('activity-days')?.value||'7';const employeeId=$('activity-employee')?.value||'';
    try{
      const rows=await api(`/api/admin/gis/activity?days=${encodeURIComponent(daysCount)}&limit=250${fenceId?`&geofence_id=${encodeURIComponent(fenceId)}`:''}${employeeId?`&employee_id=${encodeURIComponent(employeeId)}`:''}`);
      if(state.activityLayer)map.removeLayer(state.activityLayer);
      state.activityLayer=L.layerGroup();
      rows.forEach(row=>{
        const marker=L.circleMarker([row.latitude,row.longitude],{radius:7,color:'#fff',weight:2,fillColor:'#169b72',fillOpacity:.95});
        marker.bindPopup(`<strong>${esc(row.employee_name)}</strong><br>${esc(punchLabel(row.punch_type))}<br>${esc(dateFmt(row.recorded_at))}<br>${esc(row.geofence_name)}<br>Precisión GPS: ${Number(row.accuracy_m).toFixed(0)} m`);
        state.activityLayer.addLayer(marker);
      });
      state.activityLayer.addTo(map);
      const count=$('activity-count');if(count)count.textContent=`${rows.length} checada(s) en el periodo seleccionado`;
    }catch(err){toast(`No se pudo consultar la actividad geográfica: ${err.message}`,true);}
  }
  function resetGeofenceForm(){
    const form=$('geofence-form');if(!form)return;
    form.reset();state.editingFenceId=null;
    $('geofence-form-title').textContent='Crear geocerca';$('save-geofence').textContent='Guardar geocerca';$('cancel-geofence-edit').classList.add('hidden');
    $('geo-lat').value='28.6353';$('geo-lon').value='-106.0889';setRadius(RADIUS_MAX);state.peoplePicker?.set([]);
    document.querySelectorAll('#geofence-form input[name="weekdays"]').forEach(c=>c.checked=true);
    const label=$('selected-address');if(label)label.textContent='Selecciona un punto del mapa o busca una dirección.';
    updateDraftPreview();
  }
  function beginEditGeofence(fence){
    state.editingFenceId=fence.id;
    const form=$('geofence-form');form.elements.name.value=fence.name;form.elements.description.value=fence.description||'';
    $('geo-lat').value=fence.latitude;$('geo-lon').value=fence.longitude;setRadius(fence.radius_m);
    state.peoplePicker?.set(fence.allowed_user_ids||[]);
    form.elements.start_time.value=fence.start_time||'';form.elements.end_time.value=fence.end_time||'';
    form.querySelectorAll('input[name="weekdays"]').forEach(c=>c.checked=(fence.allowed_weekdays||[]).includes(Number(c.value)));
    $('geofence-form-title').textContent=`Editar geocerca: ${fence.name}`;$('save-geofence').textContent='Guardar cambios';$('cancel-geofence-edit').classList.remove('hidden');
    const map=state.maps['geofence-map'];if(map){map.setView([fence.latitude,fence.longitude],17);updateDraftPreview();}
    $('selected-address').textContent=`Editando ${fence.name} · ${fence.latitude.toFixed(6)}, ${fence.longitude.toFixed(6)}`;
    $('geofence-form').scrollIntoView({behavior:'smooth',block:'start'});
  }
  function staffCell(ids,people){ids=ids||[];if(!ids.length)return 'Todos';const names=ids.map(id=>people.find(p=>p.id===id)?.full_name).filter(Boolean);if(!names.length)return `${ids.length} empleado(s)`;const shown=names.slice(0,3).map(esc).join(', ');return `<span title="${esc(names.join(', '))}">${shown}${ids.length>3?` y ${ids.length-3} más`:''}</span>`;}
  async function renderGeofences(){
    const fences=await loadGeofences();const admin=can('geofences.create')||can('geofences.edit');const people=admin?(await loadUsers()).filter(u=>u.role==='employee'):[];
    $('view-geofences').innerHTML=`
      <div class="page-heading"><div><h3>Geocercas y administración geográfica</h3><p>Busca direcciones, define áreas autorizadas y consulta la actividad registrada por zona.</p></div></div>
      <div class="gis-workspace">
        <section class="panel gis-map-panel">
          <div class="panel-head"><h4>Mapa interactivo</h4><span>${fences.length} geocerca(s) activa(s)</span></div>
          ${admin?`<form id="address-search-form" class="gis-search-row"><input id="address-query" type="search" maxlength="240" placeholder="Buscar dirección, calle, colonia o lugar…" aria-label="Buscar dirección"><button id="address-search-button" class="btn btn-primary" type="submit">Buscar dirección</button><button id="locate-admin" class="btn btn-secondary" type="button">Usar mi ubicación</button></form><div id="address-results" class="gis-results" aria-live="polite"></div><div id="selected-address" class="gis-selected-address">Selecciona un punto del mapa o busca una dirección.</div>`:''}
          <div id="geofence-map" class="map gis-main-map"></div>
          <div class="map-legend"><span><i class="legend-fence"></i>Geocercas autorizadas</span>${admin?'<span><i class="legend-draft"></i>Geocerca en edición</span><span><i class="legend-punch"></i>Checadas registradas</span>':''}</div>
          ${admin?`<div class="gis-activity-toolbar"><div><strong>Actividad por zona</strong><small id="activity-count">Consulta de checadas recientes</small></div><div class="gis-filters"><select id="activity-geofence" aria-label="Filtrar por geocerca"><option value="">Todas las sucursales</option>${fences.map(f=>`<option value="${f.id}">${esc(f.name)}</option>`).join('')}</select><select id="activity-employee" aria-label="Filtrar por empleado"><option value="">Todo el personal</option>${people.map(u=>`<option value="${u.id}">${esc(u.full_name)}</option>`).join('')}</select><select id="activity-days" aria-label="Periodo de actividad"><option value="1">Últimas 24 horas</option><option value="7" selected>Últimos 7 días</option><option value="15">Últimos 15 días</option><option value="31">Últimos 31 días</option></select><button id="refresh-activity" class="btn btn-secondary" type="button">Actualizar</button></div></div>`:''}
        </section>
        ${admin?`<form id="geofence-form" class="form-card gis-form-card"><h4 id="geofence-form-title">Crear geocerca</h4><div class="form-grid">
          <div class="field full"><label>Nombre de la ubicación</label><input name="name" required maxlength="120" placeholder="Ej. Oficina Norte"></div>
          <div class="field full"><label>Descripción</label><input name="description" maxlength="300" placeholder="Sucursal, obra o instalación"></div>
          <div class="field"><label>Latitud</label><input name="latitude" id="geo-lat" type="number" step="any" min="-90" max="90" required value="28.6353"></div>
          <div class="field"><label>Longitud</label><input name="longitude" id="geo-lon" type="number" step="any" min="-180" max="180" required value="-106.0889"></div>
          <div class="field full"><label for="geo-radius">Radio permitido: <strong id="radius-label">100 metros</strong></label><input name="radius_m" id="geo-radius" type="range" min="${RADIUS_MIN}" max="${RADIUS_MAX}" step="5" value="${RADIUS_MAX}"><div class="range-scale"><span>${RADIUS_MIN} m</span><span>${(RADIUS_MIN+RADIUS_MAX)/2} m</span><span>${RADIUS_MAX} m</span></div><small id="radius-warn" class="range-warn hidden"></small><small>Mínimo ${RADIUS_MIN} m y máximo ${RADIUS_MAX} m. El círculo del mapa se ajusta al mover la barra.</small></div>
          <div class="field full"><label>Personal autorizado</label><div id="people-picker" class="people-picker"></div><small>Sin nadie seleccionado, todos los empleados pueden checar aquí. Escribe para buscar, o abre la lista y marca varios.</small></div>
          <div class="field"><label>Hora de inicio</label><input name="start_time" type="time"></div><div class="field"><label>Hora de cierre</label><input name="end_time" type="time"></div>
          <div class="field full"><label>Días permitidos</label><div class="weekday-row">${days.map((d,i)=>`<label><input type="checkbox" name="weekdays" value="${i}" checked>${d}</label>`).join('')}</div></div>
        </div><div class="form-actions"><button id="cancel-geofence-edit" class="btn btn-secondary hidden" type="button">Cancelar edición</button><button id="save-geofence" class="btn btn-primary" type="submit">Guardar geocerca</button></div><div class="helper">Haz clic en el mapa para colocar el centro. La búsqueda de direcciones se ejecuta únicamente al pulsar «Buscar dirección»; no se utiliza autocompletado. Las direcciones son aproximadas y deben confirmarse visualmente.</div></form>`:`<div class="sync-card"><h4>Asignaciones de geocerca</h4><p>Las ubicaciones visibles son las que el administrador habilitó para tu cuenta. El servidor vuelve a validar geocerca, horario y precisión al registrar cada checada.</p></div>`}
      </div>
      <section class="table-card gis-fence-table"><div class="table-toolbar"><h4>Directorio de ubicaciones</h4><input id="fence-filter" class="search-input" placeholder="Filtrar sucursal o descripción…"></div><div class="table-scroll"><table><thead><tr><th>Ubicación</th><th>Coordenadas</th><th>Radio</th><th>Horario</th><th>Personal asignado</th>${admin?'<th>Acciones</th>':''}</tr></thead><tbody id="fence-rows">${fences.map(f=>`<tr><td><strong>${esc(f.name)}</strong><br><small>${esc(f.description||'')}</small></td><td>${f.latitude.toFixed(5)}, ${f.longitude.toFixed(5)}</td><td>${f.radius_m} m</td><td>${esc(f.start_time||'Todo el día')}${f.end_time?` – ${esc(f.end_time)}`:''}</td><td>${staffCell(f.allowed_user_ids,people)}</td>${admin?`<td class="gis-actions"><button class="btn btn-secondary edit-fence" data-id="${f.id}">Editar</button><button class="btn btn-danger delete-fence" data-id="${f.id}">Desactivar</button></td>`:''}</tr>`).join('')||`<tr><td colspan="${admin?6:5}" class="empty">No hay geocercas activas.</td></tr>`}</tbody></table></div></section>
      <div class="gis-footer-note">Cartografía © OpenStreetMap contributors · <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">Licencia y atribución</a> · <a href="https://www.openstreetmap.org/fixthemap" target="_blank" rel="noopener">Reportar un problema del mapa</a>. La cartografía puede no estar disponible temporalmente; las coordenadas guardadas siguen siendo consultables.</div>`;
    const map=makeMap('geofence-map',fences,ll=>{if(admin){setDraftLocation(ll.lat,ll.lng);reverseLookup(ll.lat,ll.lng);}});
    if(admin){
      $('address-search-form').addEventListener('submit',e=>{e.preventDefault();searchAddress();});
      $('locate-admin').addEventListener('click',locateAdministrator);
      state.peoplePicker=peoplePicker($('people-picker'),people.filter(u=>u.active!==false).sort((a,b)=>a.full_name.localeCompare(b.full_name,'es-MX')));
      $('geo-radius').addEventListener('input',()=>{setRadius($('geo-radius').value);updateDraftPreview();});
      ['geo-lat','geo-lon'].forEach(id=>$(id).addEventListener('change',()=>{const map=state.maps['geofence-map'];if(map){const lat=Number($('geo-lat').value),lon=Number($('geo-lon').value);if(Number.isFinite(lat)&&Number.isFinite(lon))map.setView([lat,lon],16);}updateDraftPreview();}));
      $('geofence-form').addEventListener('submit',async e=>{
        e.preventDefault();const f=new FormData(e.currentTarget);
        const ids=state.peoplePicker.get();
        const body={name:String(f.get('name')).trim(),description:f.get('description')||null,latitude:Number(f.get('latitude')),longitude:Number(f.get('longitude')),radius_m:Number(f.get('radius_m')),active:true,allowed_user_ids:ids,allowed_weekdays:f.getAll('weekdays').map(Number),start_time:f.get('start_time')||null,end_time:f.get('end_time')||null};
        if(Boolean(body.start_time)!==Boolean(body.end_time)){toast('Captura tanto la hora de inicio como la hora de cierre.',true);return;}
        if(!body.allowed_weekdays.length){toast('Selecciona al menos un día permitido.',true);return;}
        try{const editing=state.editingFenceId;await api(editing?`/api/admin/geofences/${editing}`:'/api/admin/geofences',{method:editing?'PUT':'POST',body:JSON.stringify(body)});toast(editing?'Geocerca actualizada correctamente.':'Geocerca creada correctamente.');state.editingFenceId=null;renderGeofences();}
        catch(err){toast(err.message,true);}
      });
      $('cancel-geofence-edit').addEventListener('click',resetGeofenceForm);
      $('view-geofences').querySelectorAll('.edit-fence').forEach(b=>b.addEventListener('click',()=>{const fence=fences.find(f=>f.id===Number(b.dataset.id));if(fence)beginEditGeofence(fence);}));
      $('view-geofences').querySelectorAll('.delete-fence').forEach(b=>b.addEventListener('click',async()=>{if(!confirm('¿Desactivar esta geocerca?'))return;try{await api(`/api/admin/geofences/${b.dataset.id}`,{method:'DELETE'});toast('Geocerca desactivada.');renderGeofences();}catch(err){toast(err.message,true);}}));
      $('activity-geofence').addEventListener('change',loadGeoActivity);$('activity-employee').addEventListener('change',loadGeoActivity);$('activity-days').addEventListener('change',loadGeoActivity);$('refresh-activity').addEventListener('click',loadGeoActivity);
      $('fence-filter').addEventListener('input',e=>{const q=e.target.value.toLocaleLowerCase('es-MX');$('fence-rows').querySelectorAll('tr').forEach(tr=>tr.classList.toggle('hidden',!tr.textContent.toLocaleLowerCase('es-MX').includes(q)));});
      setRadius(RADIUS_MAX);updateDraftPreview();
      await loadGeoActivity();
    }
  }

  // 0.9.3 · selfie de evidencia
  function photoCell(p){
    const ph=p.photo; if(!ph) return '<span class="muted">—</span>';
    if(ph.status==='deleted') return '<span class="muted" title="Se eliminó al cumplirse el tiempo de conservación">Eliminada</span>';
    const sig=ph.signed?'':' <span class="badge amber" title="La foto no quedó dentro de la firma del teléfono">Sin firma</span>';
    return can('punches.photo')?`<button type="button" class="btn btn-secondary btn-photo" data-id="${p.id}">Ver foto</button>${sig}`:`<span class="muted">Con foto</span>${sig}`;
  }
  async function showPhoto(id, title){
    const holder=document.createElement('div');let url=null;
    const close=()=>{if(url)URL.revokeObjectURL(url);holder.remove();document.removeEventListener('keydown',onKey);};
    const onKey=e=>{if(e.key==='Escape')close();};
    holder.innerHTML=`<div class="modal-backdrop" role="presentation"><section class="access-modal photo-modal" role="dialog" aria-modal="true" aria-labelledby="photo-title"><div class="modal-header"><div><h3 id="photo-title">Foto de evidencia</h3><p>${esc(title||'')}</p></div><button type="button" class="modal-close" aria-label="Cerrar">×</button></div><div class="photo-frame" id="photo-frame"><span class="muted">Cargando…</span></div><p class="helper" id="photo-info"></p></section></div>`;
    document.body.appendChild(holder);document.addEventListener('keydown',onKey);
    holder.querySelector('.modal-close').addEventListener('click',close);
    holder.querySelector('.modal-backdrop').addEventListener('click',e=>{if(e.target.classList.contains('modal-backdrop'))close();});
    try{
      const response=await fetch(`/api/admin/punches/${id}/photo`,{headers:{Authorization:`Bearer ${state.token}`},cache:'no-store'});
      if(!response.ok){let msg='No fue posible abrir la foto.';try{msg=(await response.json()).detail||msg;}catch(_){}throw new Error(msg);}
      const signed=response.headers.get('X-Evidence-SHA256')&&response.headers.get('X-Evidence-Signed')==='1';
      url=URL.createObjectURL(await response.blob());
      holder.querySelector('#photo-frame').innerHTML=`<img src="${url}" alt="Foto de evidencia de la checada">`;
      holder.querySelector('#photo-info').innerHTML=(signed?'<span class="badge green">✓ Firmada por el teléfono</span> La foto es la misma que el empleado confirmó con huella, rostro o PIN.':'<span class="badge amber">Sin firma</span> Esta foto no quedó dentro de la firma del teléfono.')+'<br>Esta consulta quedó registrada en la bitácora de seguridad.';
    }catch(err){holder.querySelector('#photo-frame').innerHTML=`<span class="form-error">${esc(err.message)}</span>`;}
  }
  function bindPhotoButtons(container, rows){
    container.querySelectorAll('.btn-photo').forEach(b=>b.addEventListener('click',()=>{const p=rows.find(r=>String(r.id)===b.dataset.id)||{};showPhoto(b.dataset.id,[p.employee_name,p.punch_type?punchLabel(p.punch_type):'',p.recorded_at?dateFmt(p.recorded_at):''].filter(Boolean).join(' · '));}));
  }
  async function renderPunches(){
    const rows=await loadPunches();const admin=can('punches.edit');const staff=state.user.role!=='employee';const photos=staff&&rows.some(p=>p.photo);
    $('view-punches').innerHTML=`<div class="page-heading"><div><h3>Registro de checadas</h3><p>${staff?'Consulta y audita las checadas registradas en CANE-IT.':'Consulta tu historial de asistencia.'}</p></div>${admin?'<div class="actions"><button id="export-csv" class="btn btn-primary">Exportar CSV</button></div>':''}</div><div class="table-card"><div class="table-toolbar"><h4>Historial reciente</h4><input id="punch-search" class="search-input" placeholder="Buscar por empleado, tipo o estado…"></div><div class="table-scroll"><table><thead><tr><th>Fecha y hora</th>${staff?'<th>Empleado</th>':''}<th>Movimiento</th><th>Ubicación</th><th>Distancia</th><th>Precisión GPS</th>${photos?'<th>Foto</th>':''}<th>BioStar X</th></tr></thead><tbody id="punch-rows">${rows.map(p=>`<tr><td>${dateFmt(p.recorded_at)}</td>${staff?`<td>${esc(p.employee_name)}</td>`:''}<td>${punchLabel(p.punch_type)}</td><td>${esc(p.geofence_name)}${p.channel?`<br><small class="muted">${p.channel==='app'?'App':'Navegador'}</small>`:''}</td><td>${p.distance_m} m</td><td>${p.accuracy_m} m</td>${photos?`<td>${photoCell(p)}</td>`:''}<td>${badge(p.sync_status)+((p.flags||[]).length?' <span class="badge red" title="Revisa Alertas de checada">⚑ Alerta</span>':'')}${p.sync_status==='failed'&&admin?`<button class="btn btn-secondary retry-sync" data-id="${p.id}" style="margin-left:5px">Reintentar</button>`:''}</td></tr>`).join('')||`<tr><td colspan="${(staff?7:6)+(photos?1:0)}" class="empty">Todavía no hay checadas registradas.</td></tr>`}</tbody></table></div></div><div class="helper">La hora de registro es asignada por el servidor. Una checada con estado “Local” permanece registrada en CANE-IT, pero todavía no se ha enviado a BioStar X.</div>`;
    $('punch-search').addEventListener('input',e=>{const q=e.target.value.toLowerCase();$('punch-rows').querySelectorAll('tr').forEach(tr=>tr.classList.toggle('hidden',!tr.textContent.toLowerCase().includes(q)));});
    if(photos)bindPhotoButtons($('view-punches'),rows);
    if(admin){$('export-csv').addEventListener('click',async()=>{try{const response=await fetch('/api/admin/export.csv',{headers:{Authorization:`Bearer ${state.token}`}});if(!response.ok)throw new Error('No fue posible exportar.');const blob=await response.blob();const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download='checadas.csv';a.click();URL.revokeObjectURL(url);}catch(err){toast(err.message,true);}});$('view-punches').querySelectorAll('.retry-sync').forEach(b=>b.addEventListener('click',async()=>{try{await api(`/api/admin/punches/${b.dataset.id}/sync`,{method:'POST'});toast('Se procesó el reintento de sincronización.');renderPunches();}catch(err){toast(err.message,true);}}));}
  }

  async function renderSyncQueue(){
    const [summary,rows]=await Promise.all([
      api('/api/admin/integrations/biostar/outbox/summary'),
      api('/api/admin/integrations/biostar/outbox?limit=150')
    ]);
    const statusLabel={queued:['En cola','amber'],processing:['En proceso','amber'],retry:['Reintento programado','amber'],accepted:['Aceptado · sin verificar','blue'],uncertain:['Resultado incierto','red'],verified:['Verificado en BioStar X','green'],failed:['Error permanente','red'],duplicate_review:['Revisión manual','red']};
    const pill=(v)=>{const x=statusLabel[v]||[v,'gray'];return `<span class="badge ${x[1]}">${x[0]}</span>`;};
    const cards=[
      ['En cola',summary.queued,'amber'],['Procesando',summary.processing,'amber'],['Reintentos',summary.retry,'amber'],
      ['Aceptados sin verificar',summary.accepted_unverified,'blue'],['Verificados',summary.verified,'green'],
      ['Resultado incierto',summary.uncertain,'red'],['Fallidos',summary.failed,'red'],['Revisión manual',summary.duplicate_review,'red']
    ];
    $('view-sync').innerHTML=`<div class="page-heading"><div><h3>Cola de transferencia BioStar X</h3><p>Registro persistente, envío por lotes y conciliación de eventos importados.</p></div><div class="actions">${can('integration.edit')?'<button id="process-outbox" class="btn btn-primary">Procesar cola ahora</button>':''}<button id="refresh-outbox" class="btn btn-secondary">Actualizar</button></div></div><div class="stats-grid sync-stats">${cards.map(c=>stat(c[0],c[1],c[0]==='Verificados'?'Confirmados mediante /api/events/search':'Eventos en estado '+c[0].toLowerCase(),'⇅')).join('')}</div><div class="sync-card"><h4>Cómo se interpreta el estado</h4><p><b>Aceptado</b> significa que BioStar X respondió correctamente a la importación. <b>Verificado</b> significa que el evento también apareció en la búsqueda de eventos. <b>Resultado incierto</b> significa que el servidor pudo haber recibido el evento, pero no confirmó la respuesta; no se reenvía automáticamente para evitar duplicados.</p><p>La cola guarda la checada en CANE-IT antes de transferirla. La disponibilidad de BioStar X no bloquea el registro del empleado.</p><p><b>Licenciamiento:</b> la importación requiere la licencia Event Log API. La búsqueda de eventos permite conciliar los registros. Los dispositivos virtuales no pueden seleccionarse como dispositivos de la configuración nativa de Time &amp; Attendance; CANE-IT conserva el cálculo maestro de asistencia.</p></div><div class="table-card"><div class="table-toolbar"><h4>Eventos de asistencia</h4><div class="employee-toolbar"><select id="outbox-filter" class="search-input"><option value="all">Todos los estados</option><option value="queued">En cola</option><option value="retry">Reintento programado</option><option value="accepted">Aceptado sin verificar</option><option value="uncertain">Resultado incierto</option><option value="verified">Verificado</option><option value="failed">Error permanente</option><option value="duplicate_review">Posible duplicado</option></select><input id="outbox-search" class="search-input" placeholder="Buscar empleado o ID BioStar X…"></div></div><div class="table-scroll"><table><thead><tr><th>Fecha de checada</th><th>Empleado</th><th>ID BioStar</th><th>Movimiento</th><th>Estado</th><th>Intentos</th><th>Último mensaje</th><th>Acciones</th></tr></thead><tbody id="outbox-rows">${rows.map(r=>outboxRow(r,pill)).join('')||'<tr><td colspan="8" class="empty">Todavía no hay eventos en la cola.</td></tr>'}</tbody></table></div></div><div class="helper">La conciliación usa POST /api/events/search con filtros de dispositivo virtual, usuario y ventana UTC. El estado verificado confirma presencia en los registros de eventos de BioStar X; no implica por sí solo procesamiento en los cálculos nativos de Time & Attendance.</div>`;
    const attachActions=()=>{
      $('outbox-rows').querySelectorAll('[data-outbox-action]').forEach(btn=>btn.addEventListener('click',async()=>{
        const id=Number(btn.dataset.id),action=btn.dataset.outboxAction;btn.disabled=true;
        try{
          if(action==='reconcile'){
            const result=await api(`/api/admin/integrations/biostar/outbox/${id}/reconcile`,{method:'POST'});
            toast(result.status==='verified'?'Evento verificado en BioStar X.':result.status==='duplicate_review'?'Requiere revisión manual: '+(result.last_error||'posible duplicado.'):'La consulta no confirmó el evento; se mantiene protegido contra reenvíos automáticos.');
          }else{
            const row=rows.find(x=>x.id===id);let confirmAbsent=false;
            if(['uncertain','accepted','duplicate_review'].includes(row?.status)){
              confirmAbsent=confirm('ATENCIÓN: revisa primero el evento en BioStar X. ¿Confirmas que NO existe allí y autorizas reenviarlo?');
              if(!confirmAbsent){btn.disabled=false;return;}
            }else if(!confirm('¿Deseas reencolar este evento para un nuevo intento?')){btn.disabled=false;return;}
            await api(`/api/admin/integrations/biostar/outbox/${id}/retry`,{method:'POST',body:JSON.stringify({confirm_absent:confirmAbsent})});
            toast('Evento reencolado.');
          }
          await renderSyncQueue();
        }catch(err){toast(err.message,true);btn.disabled=false;}
      }));
    };
    attachActions();
    $('refresh-outbox').addEventListener('click',renderSyncQueue);
    $('outbox-filter').addEventListener('change',async()=>{
      try{const filter=$('outbox-filter').value;const filtered=await api(`/api/admin/integrations/biostar/outbox?status_filter=${encodeURIComponent(filter)}&limit=150`);rows.splice(0,rows.length,...filtered);$('outbox-rows').innerHTML=rows.map(r=>outboxRow(r,pill)).join('')||'<tr><td colspan="8" class="empty">No hay eventos para este filtro.</td></tr>';attachActions();}
      catch(err){toast(err.message,true);}
    });
    $('outbox-search').addEventListener('input',e=>{const q=e.target.value.toLocaleLowerCase('es-MX');$('outbox-rows').querySelectorAll('tr').forEach(tr=>tr.classList.toggle('hidden',!tr.textContent.toLocaleLowerCase('es-MX').includes(q)));});
    $('process-outbox')?.addEventListener('click',async()=>{const b=$('process-outbox');b.disabled=true;b.textContent='Procesando…';try{const result=await api('/api/admin/integrations/biostar/outbox/process',{method:'POST'});toast(`${result.message} Enviados: ${result.processed.sent}; verificados: ${result.processed.verified}; inciertos: ${result.processed.uncertain}.`);await renderSyncQueue();}catch(err){toast(err.message,true);}finally{const current=$('process-outbox');if(current){current.disabled=false;current.textContent='Procesar cola ahora';}}});
  }

  function outboxRow(r,pill){
    const label=punchLabel(r.punch_type);
    let actions='';
    const edit=can('integration.edit');
    if(edit&&['accepted','uncertain','duplicate_review'].includes(r.status))actions+=`<button class="btn btn-secondary" data-outbox-action="reconcile" data-id="${r.id}">Verificar</button>`;
    if(edit&&['failed','retry','uncertain','accepted','duplicate_review'].includes(r.status))actions+=`<button class="btn btn-secondary" data-outbox-action="retry" data-id="${r.id}">Reencolar</button>`;
    return `<tr><td>${dateFmt(r.recorded_at)}</td><td>${esc(r.employee_name)}</td><td>${esc(r.biostar_user_id||'—')}</td><td>${esc(label||'—')}</td><td>${pill(r.status)}</td><td>${r.attempts} envío(s) · ${r.verification_attempts} consulta(s)</td><td class="outbox-message">${esc(r.last_error||r.response_message||'—')}</td><td class="outbox-actions">${actions||'—'}</td></tr>`;
  }

  async function renderIntegration(){
    const s=await api('/api/admin/integrations/biostar/status');
    const tna=s.tna_keys||{};const edit=can('integration.edit');
    $('view-integration').innerHTML=`
      <div class="page-heading">
        <div><h3>${state.acting?`BioStar X de ${esc(state.acting.name)}`:'Conexión con Suprema BioStar X'}</h3><p>${!edit?'Estado de la conexión de tu empresa con BioStar X. La configura tu proveedor del servicio.':state.acting?'Lo que guardes aquí solo aplica a esta empresa. Su personal ve el estado y puede sincronizar, pero no cambiar la conexión.':'Configura desde aquí la dirección del servidor, la cuenta de servicio, TLS y los módulos de sincronización.'}</p></div>
        <div class="actions">${state.acting?'<button id="back-companies" class="btn btn-secondary">Volver a Empresas</button>':'<button id="go-employee-directory" class="btn btn-secondary">Abrir directorio</button><button id="go-event-queue" class="btn btn-secondary">Cola de eventos</button>'}</div>
      </div>
      <div class="stats-grid bio-config-stats">
        <div class="stat-card"><div class="stat-top">Estado de conexión<span class="stat-icon">⇄</span></div><div class="stat-value" style="font-size:18px">${s.configured?'<span class="badge green">Configurada</span>':'<span class="badge amber">Pendiente</span>'}</div><div class="stat-note">${s.base_url?esc(s.base_url):'Sin servidor configurado'}</div></div>
        <div class="stat-card"><div class="stat-top">Directorio local<span class="stat-icon">♙</span></div><div class="stat-value">${s.employee_directory_count}</div><div class="stat-note">Empleados sincronizados</div></div>
        <div class="stat-card"><div class="stat-top">Transferencia de eventos<span class="stat-icon">⇧</span></div><div class="stat-value" style="font-size:18px">${s.sync_enabled?'<span class="badge green">Habilitada</span>':'<span class="badge amber">Deshabilitada</span>'}</div><div class="stat-note">La cola conserva eventos localmente</div></div>
        <div class="stat-card"><div class="stat-top">Verificación TLS<span class="stat-icon">▣</span></div><div class="stat-value" style="font-size:18px">${!s.tls_verification?'<span class="badge red">Desactivada</span>':s.tls_pinned?'<span class="badge green">Certificado aprobado</span>':'<span class="badge green">Activa</span>'}</div><div class="stat-note">${s.tls_pinned?'Solo se acepta el certificado aprobado':'Validación del certificado HTTPS'}</div></div>
      </div>
      <div class="biostar-config-layout">
        <form id="biostar-connection-form" class="form-card${edit?'':' hidden'}">
          <div class="integration-section-heading"><div><h4>1. Conexión al servidor BioStar X</h4><p>Introduce el servidor donde está instalado BioStar X y una cuenta de servicio con permiso de lectura del directorio.</p></div><span class="badge ${s.configured?'green':'amber'}">${s.configured?'Configuración existente':'Requiere configuración'}</span></div>
          <div class="form-grid">
            <div class="field full"><label for="biostar-base-url">Dirección del servidor (URL base)</label><input id="biostar-base-url" name="base_url" type="url" required maxlength="300" placeholder="https://127.0.0.1" value="${esc(s.base_url||'')}"><small>La del «Public Access Port (Unified Gateway)» de BioStar X: <code>https://127.0.0.1</code> si está en este mismo equipo, o <code>https://192.168.1.50</code>. Agrega <code>:puerto</code> solo si no es 443. No agregues /api.</small></div>
            <div class="field"><label for="biostar-username">Usuario de servicio BioStar X</label><input id="biostar-username" name="username" required maxlength="100" autocomplete="off" value="${esc(s.username||'')}" placeholder="svc_attendance"><small>Cuenta técnica de BioStar X; no es el usuario administrador de CANE-IT.</small></div>
            <div class="field"><label for="biostar-password">Contraseña de servicio</label><input id="biostar-password" name="password" type="password" maxlength="300" autocomplete="new-password" placeholder="${s.password_configured?'Guardada; dejar vacío para conservarla':'Introduce la contraseña'}"><small>${s.password_configured?'La contraseña ya está guardada. Si la dejas vacía, se conserva. Nunca se muestra.':'Se guarda cifrada en la base de datos de este servidor.'}</small></div>
            <div class="field"><label for="biostar-timeout">Tiempo de espera (segundos)</label><input id="biostar-timeout" name="timeout_seconds" type="number" min="3" max="60" step="1" required value="${Number(s.timeout_seconds||12)}"></div>
            <div class="field"><label for="biostar-user-group">ID de grupo de usuarios a consultar</label><input id="biostar-user-group" name="user_group_id" type="number" min="1" required value="${esc(s.employee_user_group_id||'1')}"><small>En muchas instalaciones el grupo raíz es 1; confirma el ID de tu BioStar X.</small></div>
            <div class="field full"><label class="check-line"><input id="biostar-verify-tls" type="checkbox" ${s.tls_verification?'checked':''}> Verificar certificado TLS/HTTPS <small>Obligatorio en producción. Si BioStar X usa su certificado de fábrica, apruébalo con «Ver certificado».</small></label>
              <div class="cert-line">${s.tls_pinned?`<span class="badge green">Certificado aprobado</span> <code class="fingerprint">${esc(s.tls_pinned.sha256)}</code> <button type="button" class="btn btn-secondary btn-small" id="cert-forget">Dejar de confiar</button>`:''}<button type="button" class="btn btn-secondary btn-small" id="cert-view">Ver certificado</button></div><div id="biostar-cert" aria-live="polite"></div></div>
          </div>
          <div class="integration-section-heading sub"><div><h4>2. Sincronización del directorio de empleados</h4><p>BioStar X permanece como fuente maestra; CANE-IT solo consulta empleados y estados.</p></div></div>
          <div class="form-grid">
            <div class="field"><label class="check-line"><input id="biostar-user-sync" type="checkbox" ${s.employee_sync_enabled?'checked':''}> Sincronización automática de empleados</label></div>
            <div class="field"><label for="biostar-user-sync-interval">Intervalo (minutos)</label><input id="biostar-user-sync-interval" type="number" min="5" max="1440" required value="${Number(s.employee_sync_interval_minutes||15)}"></div>
          </div>
          <div class="integration-section-heading sub"><div><h4>3. Envío de checadas a BioStar X</h4><p>Se requiere un dispositivo virtual creado en BioStar X y la licencia Event Log API.</p></div></div>
          <div class="form-grid">
            <div class="field"><label for="biostar-virtual-device">ID del dispositivo virtual</label><input id="biostar-virtual-device" type="number" min="100001" max="999999" value="${s.virtual_device_id||''}" placeholder="100001"></div>
            <div class="field"><label for="biostar-device-group">ID del grupo de dispositivos</label><input id="biostar-device-group" type="number" min="1" value="${s.device_group_id||''}" placeholder="1"></div>
            <div class="field full"><label class="check-line"><input id="biostar-event-sync" type="checkbox" ${s.sync_enabled?'checked':''}> Habilitar transferencia automática de checadas</label><small>Actívala solo después de probar la conexión, crear el dispositivo virtual y confirmar que Event Log API está licenciado.</small></div>
            <div class="field"><label for="biostar-tna-entry">Clave T&amp;A · Entrada</label><input id="biostar-tna-entry" value="${esc(tna.entry||'')}" maxlength="40" placeholder="ID confirmado en BioStar X"></div>
            <div class="field"><label for="biostar-tna-exit">Clave T&amp;A · Salida</label><input id="biostar-tna-exit" value="${esc(tna.exit||'')}" maxlength="40" placeholder="ID confirmado en BioStar X"></div>
            <div class="field"><label for="biostar-tna-break-start">Clave T&amp;A · Inicio de comida</label><input id="biostar-tna-break-start" value="${esc(tna.break_start||'')}" maxlength="40" placeholder="ID confirmado en BioStar X"></div>
            <div class="field"><label for="biostar-tna-break-end">Clave T&amp;A · Regreso de comida</label><input id="biostar-tna-break-end" value="${esc(tna.break_end||'')}" maxlength="40" placeholder="ID confirmado en BioStar X"></div>
          </div>
          <div class="form-actions integration-form-actions"><button id="test-biostar" type="button" class="btn btn-secondary">Probar conexión</button><button id="save-biostar-config" type="submit" class="btn btn-primary">Guardar configuración</button></div>
          <div id="biostar-result" class="helper" role="status">${esc(s.note)} ${s.configured?'Puedes probar la conexión o modificar los parámetros.':'Configura la URL, usuario y contraseña de servicio para conectar con BioStar X.'}</div>
        </form>
        <div>
          <div class="sync-card"><h4>Estado de la integración</h4>
            <div class="sync-row"><span>Servidor</span><strong>${s.base_url?esc(s.base_url):'No configurado'}</strong></div>
            <div class="sync-row"><span>Cuenta de servicio</span><strong>${s.username?esc(s.username):'No configurada'}</strong></div>
            <div class="sync-row"><span>Contraseña</span><strong>${s.password_configured?'<span class="badge green">Guardada</span>':'<span class="badge red">Falta configurar</span>'}</strong></div>
            <div class="sync-row"><span>Directorio de empleados</span><strong>${s.employee_sync_enabled?`Cada ${s.employee_sync_interval_minutes} min`:'Deshabilitado'}</strong></div>
            <div class="sync-row"><span>Última sincronización</span><strong>${s.last_employee_sync?.finished_at?dateFmt(s.last_employee_sync.finished_at):'Sin ejecutar'}</strong></div>
            <div class="sync-row"><span>Dispositivo virtual</span><strong>${esc(s.virtual_device_id||'No configurado')}</strong></div>
            <div class="sync-row"><span>Licencia Event Log API</span><strong><span class="badge amber">Requerida para importar</span></strong></div>
          </div>
          <div class="sync-card"><h4>Permisos y seguridad</h4><p>Recomendamos crear en BioStar X una cuenta de servicio dedicada con privilegios mínimos para consultar usuarios y administrar la integración necesaria.</p><p>La contraseña se guarda cifrada en la base de datos local; solo el servicio de CANE-IT puede leer la llave.</p><p>La verificación TLS debe permanecer activada. Si BioStar X usa su certificado de fábrica o uno de una autoridad interna, apruébalo con «Ver certificado»: CANE-IT aceptará solo ese certificado.</p></div>
          <div class="sync-card"><h4>Directorio maestro y T&amp;A</h4><p>La consulta de empleados utiliza <code>POST /api/v2/users/search</code>. CANE-IT no modifica credenciales biométricas, tarjetas, PIN ni permisos de puertas.</p><p>Los eventos se guardan primero en CANE-IT. Los dispositivos virtuales permiten importar y consultar eventos, pero no se seleccionan como dispositivos para el motor nativo de T&amp;A. CANE-IT mantiene sus propios cálculos de asistencia.</p></div>
        </div>
      </div>
      <form id="virtual-form" class="form-card virtual-device-form${edit?'':' hidden'}"><h4>Crear dispositivo virtual en BioStar X</h4><div class="form-grid"><div class="field"><label>ID del dispositivo virtual</label><input type="number" name="device_id" min="100001" max="999999" required value="${s.virtual_device_id||''}" placeholder="100001"></div><div class="field"><label>ID del grupo de dispositivos</label><input type="number" name="device_group_id" min="1" required value="${s.device_group_id||''}" placeholder="1"></div><div class="field full"><label>Nombre</label><input name="name" maxlength="80" value="CANE-IT Mobile Attendance"></div></div><div class="form-actions"><button class="btn btn-secondary" type="submit">Crear en BioStar X</button></div><div class="helper">Guarda primero la conexión y prueba sus credenciales. Esta acción crea un dispositivo virtual en Suprema; no modifica empleados ni sus permisos físicos.</div></form>`;

    const collectConnectionForm=()=>({
      base_url:$('biostar-base-url').value.trim(),
      username:$('biostar-username').value.trim(),
      password:$('biostar-password').value,
      verify_tls:$('biostar-verify-tls').checked,
      timeout_seconds:Number($('biostar-timeout').value),
      user_group_id:$('biostar-user-group').value.trim(),
      user_sync_enabled:$('biostar-user-sync').checked,
      user_sync_interval_minutes:Number($('biostar-user-sync-interval').value),
      sync_enabled:$('biostar-event-sync').checked,
      virtual_device_id:$('biostar-virtual-device').value?Number($('biostar-virtual-device').value):null,
      device_group_id:$('biostar-device-group').value?Number($('biostar-device-group').value):null,
      tna_keys:{entry:$('biostar-tna-entry').value.trim()||null,exit:$('biostar-tna-exit').value.trim()||null,break_start:$('biostar-tna-break-start').value.trim()||null,break_end:$('biostar-tna-break-end').value.trim()||null}
    });
    $('go-employee-directory')?.addEventListener('click',()=>navigate('employees'));
    $('go-event-queue')?.addEventListener('click',()=>navigate('sync'));
    $('back-companies')?.addEventListener('click',()=>navigate('companies'));
    $('biostar-connection-form').addEventListener('submit',async e=>{
      e.preventDefault();const b=$('save-biostar-config');b.disabled=true;b.textContent='Guardando…';
      try{
        const result=await api('/api/admin/integrations/biostar/config',{method:'PUT',body:JSON.stringify(collectConnectionForm())});
        $('biostar-result').textContent=result.message;toast('Configuración de BioStar X guardada correctamente.');
        await renderIntegration();
      }catch(err){$('biostar-result').textContent=err.message;toast(err.message,true);}
      finally{const button=$('save-biostar-config');if(button){button.disabled=false;button.textContent='Guardar configuración';}}
    });
    // 0.7.3: review BioStar X's own certificate and trust exactly that one (verification stays on).
    async function certReview(){
      const box=$('biostar-cert');const base=$('biostar-base-url').value.trim();
      const reveal=()=>box.scrollIntoView({behavior:'smooth',block:'nearest'});
      if(!base){box.innerHTML='<div class="notice amber">Escribe primero la dirección del servidor BioStar X (por ejemplo https://127.0.0.1).</div>';$('biostar-base-url').focus();return;}
      box.innerHTML=`<div class="cert-box helper">Leyendo el certificado de ${esc(base)}…</div>`;reveal();
      let c;try{c=await api('/api/admin/integrations/biostar/certificate',{method:'POST',body:JSON.stringify({base_url:base})});}catch(err){box.innerHTML=`<div class="notice red">No se pudo leer el certificado: ${esc(err.message)}</div>`;reveal();toast(err.message,true);return;}
      const until=new Date(c.valid_until).toLocaleDateString('es-MX',{day:'numeric',month:'long',year:'numeric'});
      box.innerHTML=`<div class="result-box cert-box"><b>Certificado que presenta BioStar X en ${esc(c.host)}:${esc(c.port)}</b>${c.trusted?' <span class="badge green">Ya aprobado</span>':''}
        <dl class="cert-dl"><dt>Emitido para</dt><dd>${esc(c.subject)}</dd><dt>Emitido por</dt><dd>${esc(c.issuer)}${c.self_signed?' <span class="badge amber">Autofirmado</span>':''}</dd>
        <dt>Vigente hasta</dt><dd>${esc(until)}${c.expired?' <span class="badge red">Vencido</span>':''}</dd><dt>Huella SHA-256</dt><dd><code class="fingerprint">${esc(c.sha256)}</code></dd></dl>
        ${c.expired?'<p class="helper"><b>Este certificado está vencido.</b> Puedes confiar en él para no detener la operación, pero conviene renovarlo en BioStar X y volver a aprobarlo.</p>':''}<p class="helper">Al confiar, CANE-IT acepta <b>solo este certificado</b>: si cambia, la conexión se detiene hasta que alguien lo revise. Para confirmarlo, ábrelo en el navegador desde BioStar X (candado → certificado) y compara la huella.</p>
        <div class="cert-actions"><button type="button" class="btn btn-secondary btn-small" id="cert-close">Cerrar</button>${c.trusted?'':'<button type="button" class="btn btn-primary btn-small" id="cert-trust">Confiar en este certificado</button>'}</div></div>`;
      reveal();$('cert-close').addEventListener('click',()=>{box.innerHTML='';});
      $('cert-trust')?.addEventListener('click',async ev=>{ev.target.disabled=true;ev.target.textContent='Guardando…';
        try{await api('/api/admin/integrations/biostar/certificate/trust',{method:'POST',body:JSON.stringify({base_url:base,sha256:c.sha256})});toast('Certificado de BioStar X aprobado.');box.innerHTML='';$('biostar-verify-tls').checked=true;$('test-biostar').click();}
        catch(err){box.innerHTML=`<div class="notice red">${esc(err.message)}</div>`;reveal();}});
    }
    $('cert-view').addEventListener('click',async ev=>{const b=ev.currentTarget;b.disabled=true;b.textContent='Leyendo…';try{await certReview();}finally{b.disabled=false;b.textContent='Ver certificado';}});
    $('cert-forget')?.addEventListener('click',async()=>{if(!confirm('CANE-IT dejará de aceptar el certificado aprobado de BioStar X. ¿Continuar?'))return;try{await api('/api/admin/integrations/biostar/certificate',{method:'DELETE'});toast('Certificado olvidado.');await renderIntegration();}catch(err){toast(err.message,true);}});
    $('test-biostar').addEventListener('click',async()=>{
      const b=$('test-biostar');b.disabled=true;b.textContent='Probando…';$('biostar-result').textContent='Conectando con BioStar X y validando permisos de lectura del directorio…';
      try{
        const r=await api('/api/admin/integrations/biostar/test',{method:'POST',body:JSON.stringify(collectConnectionForm())});
        $('biostar-result').textContent=r.message;toast(r.sample_count?'Conexión y lectura de directorio correctas.':'Autenticación correcta; revisa el grupo de usuarios.');
      }catch(err){$('biostar-result').textContent=err.message;toast(err.message,true);if(/certificado/i.test(err.message))await certReview();}
      finally{b.disabled=false;b.textContent='Probar conexión';}
    });
    $('virtual-form').addEventListener('submit',async e=>{e.preventDefault();if(!confirm('Se creará un dispositivo virtual en BioStar X. ¿Deseas continuar?'))return;const f=new FormData(e.currentTarget);try{await api('/api/admin/integrations/biostar/virtual-device',{method:'POST',body:JSON.stringify({device_id:Number(f.get('device_id')),device_group_id:Number(f.get('device_group_id')),name:f.get('name')})});$('biostar-virtual-device').value=String(f.get('device_id'));$('biostar-device-group').value=String(f.get('device_group_id'));toast('Dispositivo creado. Guarda la configuración para asociar sus IDs a CANE-IT.');}catch(err){toast(err.message,true);}});
  }

  // ------------------------------------------------------------ Reportes
  const isoDay=(d)=>new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,10);
  const srcLabel={device:'Checador',mobile:'Móvil',mobile_pending:'Móvil · pendiente'};
  async function renderReports(){
    const now=new Date();const from=state.reportFrom||isoDay(new Date(now.getFullYear(),now.getMonth(),1));const to=state.reportTo||isoDay(now);
    const [status]=await Promise.all([api('/api/admin/reports/events/status')]);
    $('view-reports').innerHTML=`<div class="page-heading"><div><h3>Reporte unificado de asistencia</h3><p>Combina los checadores de BioStar X y las checadas móviles, sin duplicar las que ya llegaron a BioStar X.</p></div><div class="actions"><button id="report-read" class="btn btn-secondary">Leer eventos de BioStar X</button>${can('reports.mail')?'<button id="report-mail" class="btn btn-secondary">Envío por correo</button>':''}<button id="report-xlsx" class="btn btn-secondary">Excel</button><button id="report-csv" class="btn btn-primary">Exportar CSV</button></div></div>
      <div class="form-card" style="margin-bottom:16px"><div class="form-grid" style="grid-template-columns:repeat(4,minmax(0,1fr))">
        <div class="field"><label>Desde</label><input id="report-from" type="date" value="${from}"></div>
        <div class="field"><label>Hasta</label><input id="report-to" type="date" value="${to}"></div>
        <div class="field"><label>Empleado o ID</label><input id="report-q" placeholder="Nombre o ID BioStar X" value="${esc(state.reportQ||'')}"></div>
        <div class="field"><label>&nbsp;</label><button id="report-run" class="btn btn-primary">Consultar</button></div></div>
        <p class="helper">Última lectura de eventos: ${status.last_run_at?dateFmt(status.last_run_at):'nunca'} · ${status.last_status==='failed'?'<b style="color:var(--red)">error: '+esc(status.last_error)+'</b>':'estado '+esc(status.last_status||'—')}. Se leen automáticamente cada ${status.interval_minutes} min.</p></div>
      <div id="report-stats" class="stats-grid"></div>
      <div class="table-card"><div class="table-toolbar"><h4>Asistencia por empleado y día</h4></div><div class="table-scroll"><table><thead><tr><th>Fecha</th><th>Empleado</th><th>Departamento</th><th>Horario</th><th>Entrada</th><th>Salida</th><th>Horas</th><th>Eventos</th><th>Fuentes</th><th>Estado</th>${can('attendance.waive')?'<th>Acciones</th>':''}</tr></thead><tbody id="report-rows"><tr><td colspan="11" class="empty">Consultando…</td></tr></tbody></table></div></div><div id="report-mail-modal"></div>`;
    const params=()=>{state.reportFrom=$('report-from').value;state.reportTo=$('report-to').value;state.reportQ=$('report-q').value.trim();const p=new URLSearchParams({date_from:state.reportFrom,date_to:state.reportTo});if(state.reportQ)p.set('q',state.reportQ);return p.toString();};
    const run=async()=>{try{const r=await api('/api/admin/reports/attendance?'+params());
      $('report-stats').innerHTML=[stat('Empleados',r.totals.employees,'con registros en el periodo','♙'),stat('Horas trabajadas',r.totals.worked_hours,'suma del periodo','◷'),stat('Retardos',r.totals.late_days,'entradas después de la tolerancia','◷'),stat('Faltas',r.totals.absences,'días laborables sin checar','!'),stat('Horas extra a pagar',r.totals.overtime_paid_hours,`${r.totals.overtime_double_hours} dobles, ${r.totals.overtime_triple_hours} triples; ${r.totals.overtime_unauthorized_hours} sin autorizar`,'＋'),stat('Días incompletos',r.totals.incomplete_days,'falta entrada o salida','!'),...(can('integration.view')?[stat('Pendientes en BioStar X',r.totals.pending_in_biostar,'checadas móviles aún no confirmadas','⇅')]:[])].join('');
      $('report-rows').innerHTML=r.rows.map(x=>`<tr><td>${esc(x.date)}</td><td><div class="person"><div class="person-dot">${esc(initials(x.name))}</div><div><strong>${esc(x.name)}</strong><small>${esc(x.biostar_user_id)}</small></div></div></td><td>${esc(x.department||'—')}</td><td>${esc(x.scheduled||'—')}</td><td>${esc(x.first_in||'—')}</td><td>${esc(x.last_out||'—')}</td><td>${x.worked_hours.toFixed(2)}</td><td>${x.events}</td><td>${x.sources.map(s=>srcLabel[s]||s).join(' + ')}</td><td>${x.absent?`<span class="badge red">${x.late_absence?'Falta por retardo':'Falta'}</span>`:x.leave&&!x.events?'':x.incomplete?'<span class="badge amber">Incompleto</span>':'<span class="badge green">Completo</span>'}${x.late_minutes?` <span class="badge amber">Retardo ${x.late_minutes} min</span>`:''}${x.leave?` <span class="badge gray">${esc(x.leave)}</span>`:''}${x.overtime_minutes?` <span class="badge ${x.overtime_paid_minutes?'green':'gray'}" title="${x.overtime_paid_minutes?`Autorizadas ${window.CaneITSchedules.hm(x.overtime_paid_minutes)}`:'Sin autorización: no se pagan'}">Extra ${window.CaneITSchedules.hm(x.overtime_minutes)}</span>`:''}${x.pending_in_biostar?' <span class="badge red">'+x.pending_in_biostar+' pendiente(s)</span>':''}${x.to_review?' <span class="badge amber" title="Checadas muy próximas: el empate con BioStar X debe revisarse en el detalle">Revisar empate</span>':''}${x.early_minutes?` <span class="badge amber">Salió ${x.early_minutes} min antes</span>`:''}${x.lunch_extra_minutes?` <span class="badge amber">Comida +${x.lunch_extra_minutes} min</span>`:''}${x.lates_absence?' <span class="badge red" title="Completa los retardos que la empresa cuenta como una falta">Retardos = falta</span>':''}${x.waived?` <span class="badge gray" title="${esc(x.comment)}">Penalización quitada</span>`:x.comment?` <span class="badge gray" title="${esc(x.comment)}">Comentario</span>`:''}</td>${can('attendance.waive')?`<td><button class="btn btn-secondary" data-note="${r.rows.indexOf(x)}">${x.comment?'Ver comentario':'Justificar'}</button></td>`:''}</tr>`).join('')||'<tr><td colspan="11" class="empty">Sin registros en este periodo.</td></tr>';
      $('report-rows').querySelectorAll('[data-note]').forEach(b=>b.addEventListener('click',()=>openNote($('report-mail-modal'),r.rows[Number(b.dataset.note)],run)));
    }catch(err){toast(err.message,true);}};
    $('report-run').addEventListener('click',run);
    const download=ext=>async()=>{try{const response=await fetch(`/api/admin/reports/attendance.${ext}?`+params(),{headers:{Authorization:`Bearer ${state.token}`}});if(!response.ok)throw new Error('No fue posible exportar.');const blob=await response.blob();const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=`asistencia_${state.reportFrom}_${state.reportTo}.${ext}`;a.click();URL.revokeObjectURL(url);}catch(err){toast(err.message,true);}};
    $('report-csv').addEventListener('click',download('csv'));$('report-xlsx').addEventListener('click',download('xlsx'));
    if($('report-mail'))$('report-mail').addEventListener('click',()=>{params();openReportMail($('report-mail-modal'),state.reportFrom,state.reportTo);});
    $('report-read').addEventListener('click',async()=>{const b=$('report-read');b.disabled=true;b.textContent='Leyendo…';try{params();const r=await api('/api/admin/reports/events/sync',{method:'POST',body:JSON.stringify({date_from:state.reportFrom,date_to:state.reportTo})});toast(`Eventos nuevos leídos de BioStar X: ${r.stored}.`);await renderReports();}catch(err){toast(err.message,true);b.disabled=false;b.textContent='Leer eventos de BioStar X';}});
    await run();
  }

  function openNote(holder,x,done){
    holder.innerHTML=`<div class="modal-backdrop" role="presentation"><section class="access-modal" role="dialog" aria-modal="true" aria-labelledby="nt-title"><div class="modal-header"><div><h3 id="nt-title">${esc(x.name)}, ${esc(x.date)}</h3><p>Deja un comentario sobre este día. Si quitas la penalización, el retardo, la falta o la incidencia ya no cuentan en el reporte.</p></div><button type="button" class="modal-close" data-close aria-label="Cerrar">×</button></div>
      <form id="nt-form" class="form-grid"><div class="field full"><label class="check-line"><input type="checkbox" id="nt-waive" ${x.waived||!x.comment?'checked':''}> Quitar la penalización de este día</label></div>
      <div class="field full"><label for="nt-comment">Comentario</label><textarea id="nt-comment" required minlength="3" maxlength="500" rows="3" placeholder="Por ejemplo: cita médica con comprobante">${esc(x.comment||'')}</textarea></div>
      <div class="form-actions full">${x.comment?'<button type="button" id="nt-delete" class="btn btn-danger">Borrar comentario</button>':''}<button type="button" class="btn btn-secondary" data-close>Cancelar</button><button class="btn btn-primary" type="submit">Guardar</button></div></form></section></div>`;
    const close=()=>{holder.innerHTML='';};holder.querySelectorAll('[data-close]').forEach(b=>b.addEventListener('click',close));
    holder.querySelector('#nt-comment').focus();
    holder.querySelector('#nt-form').addEventListener('submit',async e=>{e.preventDefault();try{await api('/api/admin/attendance-notes',{method:'PUT',body:JSON.stringify({biostar_user_id:x.biostar_user_id,day:x.date,waived:holder.querySelector('#nt-waive').checked,comment:holder.querySelector('#nt-comment').value})});toast('Guardado.');close();await done();}catch(err){toast(err.message,true);}});
    holder.querySelector('#nt-delete')?.addEventListener('click',async()=>{try{await api(`/api/admin/attendance-notes?biostar_user_id=${encodeURIComponent(x.biostar_user_id)}&day=${x.date}`,{method:'DELETE'});toast('Comentario borrado.');close();await done();}catch(err){toast(err.message,true);}});
  }

  async function openReportMail(holder,from,to){
    let cfg;try{cfg=await api('/api/admin/reports/mail');}catch(err){toast(err.message,true);return;}
    const known=new Set(cfg.users.map(u=>u.email.toLowerCase()));const others=cfg.to.filter(a=>!known.has(a));
    holder.innerHTML=`<div class="modal-backdrop" role="presentation"><section class="access-modal" role="dialog" aria-modal="true" aria-labelledby="rm-title"><div class="modal-header"><div><h3 id="rm-title">Envío del reporte por correo</h3><p>Llega en Excel, con las acotaciones de cada día: retardos, faltas, vacaciones o permisos y horas extra dobles, triples o sin autorizar.</p></div><button type="button" class="modal-close" data-close aria-label="Cerrar">×</button></div>
      <form id="rm-form" class="form-grid">${cfg.email_ready?'':'<p class="helper full" style="color:var(--red)">El correo de la plataforma aún no está configurado: puedes dejar listo el envío, y saldrá cuando el administrador de la plataforma lo configure.</p>'}
      <div class="field full" role="group" aria-labelledby="rm-users"><label id="rm-users">Destinatarios del panel</label>${cfg.users.map(u=>`<label class="check-line"><input type="checkbox" name="rm-user" value="${esc(u.email)}" ${cfg.to.includes(u.email.toLowerCase())?'checked':''}> ${esc(u.name)} <small>${esc(u.email)}${u.admin?', administrador':''}</small></label>`).join('')||'<p class="helper">No hay usuarios del panel con correo.</p>'}</div>
      <div class="field full"><label for="rm-others">Otros correos</label><input id="rm-others" value="${esc(others.join(', '))}" placeholder="nomina@empresa.mx, contador@despacho.mx"><p class="helper">Separados por coma.</p></div>
      <div class="field full"><label for="rm-freq">Envío automático</label><select id="rm-freq">${Object.entries(cfg.frequencies).map(([k,v])=>`<option value="${k}" ${k===cfg.frequency?'selected':''}>${esc(v)}</option>`).join('')}</select><p class="helper">Sale a partir de las 7:00 del día siguiente al cierre del periodo.${cfg.last?` Último periodo enviado o ya cerrado: ${esc(cfg.last.replace('..',' al '))}.`:''}</p></div>
      <div class="form-actions full"><button type="button" id="rm-now" class="btn btn-secondary">Enviar ahora del ${esc(from)} al ${esc(to)}</button><button class="btn btn-primary" type="submit">Guardar</button></div></form></section></div>`;
    const close=()=>{holder.innerHTML='';};holder.querySelectorAll('[data-close]').forEach(b=>b.addEventListener('click',close));
    const save=()=>api('/api/admin/reports/mail',{method:'PUT',body:JSON.stringify({to:[...holder.querySelectorAll('[name=rm-user]:checked')].map(c=>c.value).concat(holder.querySelector('#rm-others').value.split(',')).map(a=>a.trim()).filter(Boolean),frequency:holder.querySelector('#rm-freq').value})});
    holder.querySelector('#rm-form').addEventListener('submit',async e=>{e.preventDefault();try{await save();toast('Envío por correo guardado.');close();}catch(err){toast(err.message,true);}});
    holder.querySelector('#rm-now').addEventListener('click',async e=>{const b=e.currentTarget;b.disabled=true;try{await save();const r=await api('/api/admin/reports/mail/send',{method:'POST',body:JSON.stringify({date_from:from,date_to:to})});toast(`Reporte enviado a ${r.sent_to.join(', ')}.`);close();}catch(err){toast(err.message,true);b.disabled=false;}});
  }

  // ------------------------------------------------------------ Licencia
  async function renderLicense(){
    const [lic,devices]=await Promise.all([api('/api/admin/license'),api('/api/admin/mobile/devices')]);
    const tone={active:'green',demo:'gray',invalid:'red',other_machine:'red'}[lic.state]||'gray';
    const label={active:'Vitalicia · activa',demo:'Demostración',invalid:'No válida',other_machine:'De otro equipo'}[lic.state]||lic.state;
    const canEdit=can('license.edit');const hasLic=!!lic.license_id;
    const saveText=(name,text)=>{const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([text+'\r\n'],{type:'text/plain'}));a.download=name;document.body.appendChild(a);a.click();setTimeout(()=>{URL.revokeObjectURL(a.href);a.remove();},400);};
    const readFile=input=>input&&input.files&&input.files[0]?input.files[0].text():Promise.resolve('');
    $('view-license').innerHTML=`<div class="page-heading"><div><h3>Licencia de CANE-IT</h3><p>Licencia vitalicia por archivo, atada al hardware de este servidor. La licencia no usa internet: ningún dato de licencia sale del servidor.</p></div></div>
      <div class="stats-grid">${stat('Estado',`<span class="badge ${tone}" style="font-size:12px">${label}</span>`,esc(lic.customer||'Sin licencia instalada'),'✦')}${stat('Empleados con checada móvil',`${lic.seats_used} / ${lic.seats_allowed}`,`${lic.blocks||0} bloque(s) de ${lic.seats_per_block}`,'♙')}${stat('Disponibles',lic.seats_available,'lugares libres','＋')}${stat('Licencia',hasLic?esc(lic.license_id):'—',hasLic?`Versión ${esc(lic.sequence)} · sin vencimiento`:'Sin licencia','◷')}</div>
      ${lic.state==='other_machine'?`<div class="notice red">${esc(lic.message)}</div>`:''}
      <div class="grid-two lic-grid">
        <div class="form-card"><h4>Este equipo</h4>
          <p class="helper">El ID se calcula del hardware del servidor (tarjeta madre y componentes). No cambia al reinstalar CANE-IT y no viaja en los respaldos.</p>
          <div class="copy-row"><code id="lic-id" class="hw-id">${esc(lic.installation_id)}</code><button type="button" class="btn btn-secondary btn-small" id="lic-copy">Copiar</button></div>
          <p class="helper" style="margin-top:10px">${lic.hardware_stable?'<span class="badge green">Identidad de hardware estable</span>':'<span class="badge amber">Hardware con pocos datos</span> Este equipo expone pocos datos de hardware; si cambias componentes puede requerir traslado.'}</p>
          <p style="margin:10px 0 0"><b>${esc(lic.message)}</b></p>${(lic.warnings||[]).map(w=>`<p class="helper">⚠ ${esc(w)}</p>`).join('')}
          ${hasLic&&lic.licensed_installation_id&&lic.licensed_installation_id!==lic.installation_id&&lic.state==='active'?`<p class="helper">Licencia emitida para <code>${esc(lic.licensed_installation_id)}</code>: es este mismo equipo con algún componente cambiado.</p>`:''}
        </div>
        <div class="form-card"><h4>Solicitar a CANE-IT</h4>
          <p class="helper">Genera un código y envíalo a CANE-IT por correo o WhatsApp. Te devolverán un archivo de licencia (.caneitlic). El código no contiene números de serie, nombres ni ubicaciones.</p>
          ${canEdit?`<div class="lic-actions">${!hasLic||lic.state!=='active'?'<button class="btn btn-primary" data-req="alta">Licencia nueva</button>':''}${lic.state==='active'?'<button class="btn btn-primary" data-req="bloques">Más bloques de empleados</button>':''}<button class="btn btn-secondary" data-req="recuperar">Recuperar o trasladar licencia</button></div>`:'<p class="helper">Tu rol no permite gestionar la licencia.</p>'}
          <div id="req-out"></div>
        </div>
      </div>
      ${canEdit?`<form id="license-form" class="form-card" style="margin:16px 0"><h4>Instalar licencia</h4><p class="helper">Abre el archivo que te envió CANE-IT, o pega su contenido.</p>
        <div class="form-grid"><div class="field"><label>Archivo de licencia (.caneitlic)</label><input type="file" name="file" accept=".caneitlic,.txt"></div><div class="field"><label>O pega el texto (CANEIT-LIC-2…)</label><textarea name="license_text" rows="3"></textarea></div></div>
        <div class="form-actions">${hasLic?'<button type="button" class="btn btn-danger" id="lic-release">Liberar licencia de este equipo…</button>':''}<button class="btn btn-primary" type="submit">Instalar licencia</button></div></form>`:''}
      <div class="table-card"><div class="table-toolbar"><h4>Teléfonos vinculados</h4><span class="muted" style="font-size:12px">Un teléfono por empleado. Libéralo si cambia de equipo.</span></div><div class="table-scroll"><table><thead><tr><th>Empleado</th><th>Teléfono</th><th>Plataforma</th><th>Último uso</th><th></th></tr></thead><tbody>${devices.map(d=>`<tr><td>${esc(d.full_name)}<br><small class="muted">${esc(d.username)}</small></td><td>${esc(d.device_name||d.device_id)}</td><td>${esc(d.platform||'—')}</td><td>${dateFmt(d.last_used_at)}</td><td><button class="btn btn-secondary release-device" data-user="${d.app_user_id}">Liberar</button></td></tr>`).join('')||'<tr><td colspan="5" class="empty">Todavía no hay teléfonos vinculados.</td></tr>'}</tbody></table></div></div>`;
    $('lic-copy').addEventListener('click',()=>navigator.clipboard.writeText(lic.installation_id).then(()=>toast('ID copiado.')).catch(()=>toast('Selecciona y copia el ID.',true)));
    const showCode=r=>{$('req-out').innerHTML=`<div class="req-box"><div class="req-head"><b>${esc(r.reason_label)}</b>${r.with_release?' <span class="badge green">con código de baja</span>':''}</div><textarea readonly rows="4" class="req-code">${esc(r.code)}</textarea>
      <div class="form-actions"><button type="button" class="btn btn-secondary btn-small" id="req-copy">Copiar código</button><button type="button" class="btn btn-primary btn-small" id="req-save">Descargar .txt</button></div></div>`;
      $('req-copy').addEventListener('click',()=>navigator.clipboard.writeText(r.code).then(()=>toast('Código copiado. Envíalo a CANE-IT.')).catch(()=>toast('Selecciona y copia el código.',true)));
      $('req-save').addEventListener('click',()=>saveText(r.filename,r.code));};
    const request=async body=>{try{showCode(await api('/api/admin/license/request',{method:'POST',body:JSON.stringify(body)}));}catch(err){toast(err.message,true);}};
    $('view-license').querySelectorAll('[data-req]').forEach(b=>b.addEventListener('click',()=>{
      if(b.dataset.req!=='recuperar')return request({reason:b.dataset.req});
      const m=window.CaneITAccess.modal(`<form id="rec-form"><div class="modal-header"><div><h3>Recuperar o trasladar licencia</h3><p>Para reinstalaciones, cambio de servidor o de tarjeta madre. CANE-IT reemitirá tu licencia para este equipo (<code>${esc(lic.installation_id)}</code>) y el equipo anterior quedará revocado.</p></div></div>
        ${hasLic?`<div class="notice green">Se usará la licencia instalada: <b>${esc(lic.license_id)}</b> (${esc(lic.blocks)} bloque(s)).</div>`:`<div class="form-grid"><div class="field full"><label>Archivo de la licencia anterior (.caneitlic)</label><input type="file" name="old" accept=".caneitlic,.txt"><small>Recomendado: prueba que la licencia es tuya.</small></div>
        <div class="field full"><label>O el número de licencia</label><input name="license_id" maxlength="40" placeholder="CIT-2026-…"></div></div>`}
        <div class="form-grid"><div class="field full"><label>Código de baja del equipo anterior (opcional)</label><textarea name="release" rows="3" placeholder="CANEIT-BAJA-1… (si el equipo anterior sigue funcionando, genera el código con «Liberar licencia»)"></textarea><input type="file" name="release_file" accept=".txt" style="margin-top:6px"></div></div>
        <div class="form-actions"><button type="button" class="btn btn-secondary" data-close>Cancelar</button><button type="submit" class="btn btn-primary">Generar código de solicitud</button></div></form>`);
      const f=document.getElementById('rec-form');
      f.addEventListener('submit',async e=>{e.preventDefault();const old=f.old?await readFile(f.old):'';const rel=(f.release.value.trim()||(await readFile(f.release_file)).trim());
        try{const r=await api('/api/admin/license/request',{method:'POST',body:JSON.stringify({reason:'recuperar',previous_license_text:old||null,previous_license_id:f.license_id?f.license_id.value.trim()||null:null,release_code:rel||null})});m.close();showCode(r);}catch(err){toast(err.message,true);}});
    }));
    $('license-form')?.addEventListener('submit',async e=>{e.preventDefault();const f=e.target;const text=((await readFile(f.file))||f.license_text.value).trim();if(!text){toast('Elige el archivo de licencia o pega su texto.',true);return;}
      try{const r=await api('/api/admin/license',{method:'PUT',body:JSON.stringify({license_text:text})});toast(r.message);await renderLicense();}catch(err){toast(err.message,true);}});
    $('lic-release')?.addEventListener('click',async()=>{
      if(!confirm('Liberar la licencia quita la licencia de ESTE equipo de inmediato: queda en modo demostración (2 empleados) y las checadas de los demás se detienen.\n\nÚsalo solo cuando vas a dejar de usar este servidor. Se descargará un código de baja para adjuntarlo a la solicitud del equipo nuevo.\n\n¿Liberar la licencia?'))return;
      try{const r=await api('/api/admin/license/release',{method:'POST'});saveText(r.filename,r.code);toast('Licencia liberada. Se descargó el código de baja.');await renderLicense();$('req-out').innerHTML=`<div class="req-box"><div class="req-head"><b>Código de baja</b></div><textarea readonly rows="4" class="req-code">${esc(r.code)}</textarea><p class="helper">Adjúntalo a la solicitud de «Recuperar o trasladar licencia» del equipo nuevo.</p></div>`;}catch(err){toast(err.message,true);}});
    $('view-license').querySelectorAll('.release-device').forEach(b=>b.addEventListener('click',async()=>{if(!confirm('¿Liberar el teléfono de este empleado? Tendrá que iniciar sesión de nuevo.'))return;try{await api(`/api/admin/mobile/users/${b.dataset.user}/release-devices`,{method:'POST'});toast('Teléfono liberado.');await renderLicense();}catch(err){toast(err.message,true);}}));
  }

  // ------------------------------------------------------------ Alertas de checada
  async function renderAnomalies(){
    const filter=state.anomalyFilter||'open';
    const rows=await api('/api/admin/anomalies?status_filter='+filter);
    $('view-anomalies').innerHTML=`<div class="page-heading"><div><h3>Alertas de checada</h3><p>Checadas aceptadas que conviene revisar: desplazamientos imposibles o cambio de teléfono. No se bloquean; quedan para tu revisión.</p></div><div class="actions"><select id="anomaly-filter" class="search-input"><option value="open" ${filter==='open'?'selected':''}>Pendientes de revisar</option><option value="all" ${filter==='all'?'selected':''}>Todas</option></select></div></div>
      <div class="table-card"><div class="table-scroll"><table><thead><tr><th>Fecha</th><th>Empleado</th><th>Alerta</th><th>Detalle</th><th>Checada</th><th>Revisión</th></tr></thead><tbody>${rows.map(r=>`<tr><td>${dateFmt(r.created_at)}</td><td>${esc(r.employee.full_name)}<br><small class="muted">${esc(r.employee.biostar_user_id||'')}</small></td><td><span class="badge ${r.kind==='impossible_travel'?'red':'amber'}">${esc(r.label)}</span></td><td>${esc(r.detail)}</td><td>${punchLabel(r.punch.punch_type)} · ${dateFmt(r.punch.recorded_at)}<br><small class="muted">${esc(r.punch.geofence_name)}</small>${r.punch.photo?`<br>${photoCell({...r.punch,employee_name:r.employee.full_name})}`:''}</td><td>${r.reviewed_at?`<span class="badge green">Revisada</span><br><small class="muted">${esc(r.review_note||'')}</small>`:`<button class="btn btn-secondary review-flag" data-id="${r.id}">Marcar revisada</button>`}</td></tr>`).join('')||'<tr><td colspan="6" class="empty">Sin alertas.</td></tr>'}</tbody></table></div></div>`;
    $('anomaly-filter').addEventListener('change',e=>{state.anomalyFilter=e.target.value;renderAnomalies();});
    bindPhotoButtons($('view-anomalies'),rows.map(r=>({...r.punch,employee_name:r.employee.full_name})));
    $('view-anomalies').querySelectorAll('.review-flag').forEach(b=>b.addEventListener('click',async()=>{const note=prompt('Nota de revisión (opcional):')||'';try{await api(`/api/admin/anomalies/${b.dataset.id}/review`,{method:'POST',body:JSON.stringify({note})});toast('Alerta revisada.');await renderAnomalies();}catch(err){toast(err.message,true);}}));
  }

  // The employees' privacy notice and the evidence of who accepted it: in «Salud y respaldos» for the platform and in
  // «Configuración» for each client company (each one edits its own notice).
  async function privacyCard(){
    const priv=await api('/api/admin/privacy/settings');
    const box=document.createElement('div');
    box.innerHTML=`<form class="form-card privacy-form"><h4>Aviso de privacidad ${priv.is_template?'<span class="badge amber">Plantilla: revísala con tu área legal</span>':'<span class="badge green">Versión '+esc(priv.version)+'</span>'}</h4><p class="helper">Aceptado por ${priv.accepted_count} empleado(s) en esta versión. La ubicación exacta se borra a los ${priv.location_retention_days} días y los intentos rechazados a los ${priv.rejected_attempt_retention_days} días. Al guardar cambios, todos deben aceptarlo de nuevo.</p>${priv.photo_warning?`<p class="notice amber">${esc(priv.photo_warning)}</p>`:''}${priv.missing&&priv.missing.length?`<p class="notice amber">Falta ${esc(priv.missing.join(', '))}. Complétalo en Configuración → Privacidad y retención; mientras falte, nadie puede aceptar el aviso ni checar.</p>`:''}<div class="field full"><textarea name="text" rows="12">${esc(priv.text)}</textarea></div><div class="form-actions">${can('audit.view')?'<button class="btn btn-secondary" type="button" id="legal-csv">Descargar constancias de aceptación</button>':''}<button class="btn btn-primary" type="submit">Guardar nueva versión</button></div></form>`;
    const form=box.firstElementChild;
    if(!can('privacy.edit')){form.querySelector('textarea').readOnly=true;form.querySelector('[type=submit]').remove();}
    form.querySelector('#legal-csv')?.addEventListener('click',async()=>{try{const r=await api('/api/admin/legal/acceptances.csv',{raw:true});const url=URL.createObjectURL(await r.blob());const a=document.createElement('a');a.href=url;a.download='constancias-de-aceptacion.csv';a.click();URL.revokeObjectURL(url);}catch(err){toast(err.message,true);}});
    form.addEventListener('submit',async e=>{e.preventDefault();if(!confirm('Se publicará una nueva versión y todos los empleados deberán aceptarla. ¿Continuar?'))return;try{await api('/api/admin/privacy/notice',{method:'PUT',body:JSON.stringify({text:new FormData(form).get('text')})});toast('Aviso actualizado.');form.replaceWith(await privacyCard());}catch(err){toast(err.message,true);}});
    return form;
  }

  // ------------------------------------------------------------ Salud, respaldos y privacidad
  async function renderSystem(){
    $('view-system').innerHTML='<div class="empty">Revisando cada capa…</div>';
    const [health,bk,migrations]=await Promise.all([api('/api/admin/system/health'),api('/api/admin/system/backups'),api('/api/admin/system/migrations')]);
    const pill=s=>s==='ok'?'<span class="badge green">Correcto</span>':s==='fail'?'<span class="badge red">Falla</span>':'<span class="badge gray">Sin datos</span>';
    const size=b=>b>1e6?(b/1e6).toFixed(1)+' MB':(b/1e3).toFixed(0)+' KB';
    $('view-system').innerHTML=`<div class="page-heading"><div><h3>Salud del sistema</h3><p>Estado de cada capa, revisado cada 5 minutos. Las alertas por correo o webhook se configuran en Servicios y configuración.</p></div><div class="actions"><button id="health-refresh" class="btn btn-secondary">Revisar ahora</button></div></div>
      <div class="table-card" style="margin-bottom:16px"><div class="table-scroll"><table><thead><tr><th>Capa</th><th>Estado</th><th>Detalle</th></tr></thead><tbody>${health.checks.map(c=>`<tr><td><b>${esc(c.layer)}</b></td><td>${pill(c.status)}</td><td>${esc(c.detail)}${c.latency_ms!=null?` · ${c.latency_ms} ms`:''}</td></tr>`).join('')}</tbody></table></div></div>
      <div class="grid-two" style="margin-bottom:16px"><div class="table-card"><div class="table-toolbar"><h4>Respaldos</h4><div class="actions"><button id="backup-now" class="btn btn-secondary">Respaldar ahora</button>${can('system.edit')?'<button id="backup-full" class="btn btn-primary">Respaldo completo…</button>':''}</div></div>
        <p class="helper" style="margin:12px 18px">Automático diario a las ${bk.daily_hour}:00 · se conservan ${bk.retention_days} días · carpeta <code>${esc(bk.directory)}</code>.</p>
        ${bk.full_backup_password?`<p class="helper" style="margin:0 18px 12px"><span class="badge green">Respaldo completo diario activo</span>${bk.copy_dir?` · copia en <code>${esc(bk.copy_dir)}</code>`:' · <span class="badge amber">Sin copia fuera del servidor</span>'}${bk.full_status&&bk.full_status.last_error?` · <span class="badge red">Último falló: ${esc(bk.full_status.last_error)}</span>`:''}${bk.full_status&&bk.full_status.copy_error?` · <span class="badge red">Copia externa falló: ${esc(bk.full_status.copy_error)}</span>`:''}</p>`:'<div class="notice amber" style="margin:0 18px 12px">Solo se respalda la base de datos. Para poder restaurar en otro servidor configura la contraseña de respaldos completos en Servicios y configuración → Respaldos y alertas.</div>'}
        <div class="table-scroll"><table><thead><tr><th>Archivo</th><th>Tipo</th><th>Fecha</th><th>Tamaño</th><th></th></tr></thead><tbody>${bk.backups.slice(0,15).map(b=>`<tr><td>${esc(b.file)}</td><td>${b.kind==='full'?'<span class="badge green">Completo · cifrado</span>':'<span class="badge gray">Base de datos</span>'}</td><td>${dateFmt(b.created_at)}</td><td>${size(b.size_bytes)}</td><td>${b.kind==='full'&&can('system.edit')?`<button class="btn btn-secondary btn-small" data-download="${esc(b.file)}">Descargar</button>`:''}</td></tr>`).join('')||'<tr><td colspan="5" class="empty">Sin respaldos todavía.</td></tr>'}</tbody></table></div></div>
      <div class="table-card"><div class="table-toolbar"><h4>Versiones de la base de datos</h4></div><div class="table-scroll"><table><thead><tr><th>Versión</th><th>Cambio</th><th>Estado</th></tr></thead><tbody>${migrations.map(m=>`<tr><td>${esc(m.version)}</td><td>${esc(m.description)}</td><td>${m.applied?'<span class="badge green">Aplicada</span>':'<span class="badge amber">Pendiente</span>'}</td></tr>`).join('')}</tbody></table></div></div></div>
`;
    $('view-system').append(await privacyCard());
    $('health-refresh').addEventListener('click',renderSystem);
    $('backup-now').addEventListener('click',async()=>{const b=$('backup-now');b.disabled=true;b.textContent='Respaldando…';try{const r=await api('/api/admin/system/backups',{method:'POST'});toast('Respaldo creado: '+r.file);await renderSystem();}catch(err){toast(err.message,true);b.disabled=false;b.textContent='Copia de la base';}});
    $('backup-full')?.addEventListener('click',()=>{
      const m=window.CaneITAccess.modal(`<form id="full-form"><div class="modal-header"><div><h3>Respaldo completo</h3><p>Base de datos, llaves de cifrado, certificado HTTPS, configuración y logotipo en un solo archivo cifrado que se puede restaurar en otro servidor.</p></div></div>
        <div class="form-stack">${bk.full_backup_password?'<label class="check-line"><input type="radio" name="mode" value="saved" checked> Usar la contraseña de respaldos configurada</label><label class="check-line"><input type="radio" name="mode" value="own"> Usar otra contraseña para este archivo</label>':''}
        <div id="full-own" class="${bk.full_backup_password?'hidden':''}"><div class="field"><label>Contraseña del respaldo<input name="password" type="password" autocomplete="new-password" minlength="12" maxlength="200"></label><small>Mínimo 12 caracteres. Guárdala fuera del servidor: sin ella el respaldo no se puede abrir.</small></div>
        <div class="field"><label>Confirmar contraseña<input name="confirm" type="password" autocomplete="new-password" maxlength="200"></label></div></div></div>
        <div class="form-actions"><button class="btn btn-secondary" type="button" data-close>Cancelar</button><button class="btn btn-primary" type="submit">Crear respaldo</button></div></form>`);
      const f=m.el.querySelector('#full-form');
      f.querySelectorAll('[name=mode]').forEach(r=>r.addEventListener('change',()=>m.el.querySelector('#full-own').classList.toggle('hidden',f.mode.value!=='own')));
      f.addEventListener('submit',async e=>{e.preventDefault();
        const own=!bk.full_backup_password||f.mode.value==='own';
        if(own&&f.password.value.length<12){toast('La contraseña debe tener al menos 12 caracteres.',true);return;}
        if(own&&f.password.value!==f.confirm.value){toast('Las contraseñas no coinciden.',true);return;}
        const b=f.querySelector('[type=submit]');b.disabled=true;b.textContent='Creando…';
        try{const r=await api('/api/admin/system/backups/full',{method:'POST',body:JSON.stringify({password:own?f.password.value:null})});m.close();toast('Respaldo completo creado: '+r.file+(r.external_copy?' · copiado a la carpeta externa':'')+(r.external_copy_error?' · la copia externa falló: '+r.external_copy_error:''));await renderSystem();}
        catch(err){toast(err.message,true);b.disabled=false;b.textContent='Crear respaldo';}});
    });
    $('view-system').querySelectorAll('[data-download]').forEach(b=>b.addEventListener('click',async()=>{try{const response=await api(`/api/admin/system/backups/${encodeURIComponent(b.dataset.download)}/download`,{raw:true});const blob=await response.blob();const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=b.dataset.download;a.click();URL.revokeObjectURL(url);}catch(err){toast(err.message,true);}}));
  }

  async function init(){
    const resetToken=new URLSearchParams(location.search).get('reset');
    if(resetToken){showLogin();window.CaneITAccess.resetLink(resetToken);return;}
    if(!state.token){showLogin();return;}
    try{const me=await api('/api/auth/me');if(me.session_scope&&me.session_scope!=='full'){state.user=me;window.CaneITAccess.restricted({user:me,session_scope:me.session_scope,access_token:state.token});return;}state.user=me;state.gisConfig=await api('/api/gis/config');showApp();await navigate((location.hash||'').slice(1)||firstView());}
    catch{logout(false);}
  }
  document.addEventListener('DOMContentLoaded', init);
})();
