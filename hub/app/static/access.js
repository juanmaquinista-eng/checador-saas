/* CANE-IT · Seguridad de cuentas (0.7.0): inicio de sesión en dos pasos, recuperación de contraseña,
   «Mi cuenta», «Usuarios y roles» y «Bitácora de seguridad». */
(() => {
  const $ = (id) => document.getElementById(id);
  const C = () => window.CaneIT;
  const esc = (v) => C().esc(v);
  const dateFmt = (v) => v ? C().dateFmt(v) : '—';
  const POLICY = 'Mínimo 8 caracteres, con mayúscula, número y un carácter especial.';
  const ACCESS = {tab: 'users', reqFilter: 'pending'};
  const LOG = {category: 'all', outcome: 'all', q: '', start: '', end: ''};

  // ------------------------------------------------------------ utilidades
  async function publicApi(path, body) {
    const r = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const data = (r.headers.get('content-type') || '').includes('json') ? await r.json() : {};
    if (!r.ok) throw new Error(Array.isArray(data.detail) ? 'Revisa los datos capturados.' : (data.detail || `Error HTTP ${r.status}`));
    return data;
  }
  function modal(html, {wide = false} = {}) {
    const holder = document.createElement('div');
    holder.innerHTML = `<div class="modal-backdrop" role="presentation"><section class="access-modal${wide ? ' wide' : ''}" role="dialog" aria-modal="true">${html}</section></div>`;
    document.body.appendChild(holder);
    const close = () => holder.remove();
    holder.querySelectorAll('[data-close]').forEach(b => b.addEventListener('click', close));
    holder.querySelector('.modal-backdrop').addEventListener('mousedown', e => { if (e.target.classList.contains('modal-backdrop')) close(); });
    return {el: holder, close};
  }
  const pwField = (name, label, auto = 'new-password') => `<div class="field"><label>${label}<input name="${name}" type="password" autocomplete="${auto}" required maxlength="128"></label></div>`;
  function samePasswords(form) {
    if (form.new_password.value !== form.confirm_password.value) { C().toast('La confirmación no coincide con la contraseña nueva.', true); return false; }
    return true;
  }
  function download(name, text, type = 'text/plain;charset=utf-8') {
    const url = URL.createObjectURL(new Blob([text], {type}));
    const a = Object.assign(document.createElement('a'), {href: url, download: name});
    document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function tempPasswordModal(username, password, title = 'Contraseña temporal') {
    const m = modal(`<div class="modal-header"><div><h3>${esc(title)}</h3><p>Entrégala en persona a <strong>${esc(username)}</strong>. Al iniciar sesión se le pedirá cambiarla.</p></div></div>
      <div class="secret-box"><code id="temp-pass">${esc(password)}</code><button class="btn btn-secondary btn-small" id="copy-temp" type="button">Copiar</button></div>
      <p class="hint">No se volverá a mostrar. Todas las sesiones abiertas de la cuenta se cerraron.</p>
      <div class="form-actions"><button class="btn btn-primary" data-close>Listo</button></div>`);
    m.el.querySelector('#copy-temp').addEventListener('click', () => navigator.clipboard?.writeText(password).then(() => C().toast('Copiada.')));
  }

  // ------------------------------------------------------------ pantalla de acceso (tarjeta de login)
  const card = () => document.querySelector('#login-view .login-card');
  function showLoginForm() {
    $('login-form').classList.remove('hidden'); $('login-step').innerHTML = ''; $('login-error').textContent = '';
    document.querySelector('.login-links')?.classList.remove('hidden');
  }
  function step(html) {
    $('login-view').classList.remove('hidden'); $('app-view').classList.add('hidden');
    $('login-form').classList.add('hidden'); $('login-error').textContent = '';
    document.querySelector('.login-links')?.classList.add('hidden');
    $('login-step').innerHTML = html;
    $('login-step').querySelectorAll('[data-back]').forEach(b => b.addEventListener('click', () => { C().logout(false); showLoginForm(); }));
    const first = $('login-step').querySelector('input:not([type=hidden])'); if (first) first.focus();
    return $('login-step');
  }
  const stepError = (msg) => { $('login-error').textContent = msg; };

  function mfa(data) {
    const el = step(`<form class="form-stack" id="mfa-form"><h3 class="step-title">Verificación en dos pasos</h3>
      <p class="hint">Escribe el código de 6 dígitos que muestra Google Authenticator o Microsoft Authenticator. Si no tienes tu teléfono, usa uno de tus códigos de recuperación.</p>
      <label>Código<input name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="9" required placeholder="000 000"></label>
      <button class="btn btn-primary btn-block" type="submit">Verificar <span>→</span></button>
      <button class="link-button" type="button" data-back>Volver</button></form>`);
    el.querySelector('#mfa-form').addEventListener('submit', async e => {
      e.preventDefault(); stepError('');
      try { const r = await publicApi('/api/auth/login/mfa', {mfa_token: data.mfa_token, code: e.target.code.value.trim()}); showLoginForm(); await C().afterLogin(r); }
      catch (err) { stepError(err.message); e.target.code.value = ''; e.target.code.focus(); }
    });
  }

  async function forgot() {
    let emailOk = false;
    try { emailOk = (await (await fetch('/api/auth/reset/options')).json()).email; } catch { /* sin correo */ }
    const el = step(`<div class="step-title">¿Olvidaste tu contraseña?</div>
      <div class="choice-list">
        <button type="button" class="choice" data-mode="totp"><strong>Con mi app de verificación (en el servidor)</strong><small>Solo funciona abriendo CANE-IT en el propio servidor. Usa el código de Google o Microsoft Authenticator (o un código de recuperación).</small></button>
        <button type="button" class="choice" data-mode="email" ${emailOk ? '' : 'disabled'}><strong>Enviarme un enlace por correo</strong><small>${emailOk ? 'Llega al correo registrado en tu cuenta y vale 30 minutos. Si usas verificación en dos pasos, también te pedirá el código de tu app.' : 'No disponible: el correo del servidor aún no está configurado.'}</small></button>
        <button type="button" class="choice" data-mode="request"><strong>Pedirlo a un administrador</strong><small>Recibirás una contraseña temporal que cambiarás al entrar.</small></button>
      </div><button class="link-button" type="button" data-back>Volver a iniciar sesión</button>`);
    el.querySelectorAll('[data-mode]').forEach(b => b.addEventListener('click', () => forgotMode(b.dataset.mode)));
  }
  function forgotMode(mode) {
    const user = `<label>Usuario${mode === 'email' ? ' o correo' : ''}<input name="username" autocomplete="username" required maxlength="${mode === 'email' ? 200 : 80}"></label>`;
    const forms = {
      totp: `<h3 class="step-title">Restablecer con mi app</h3>${user}<label>Código de la app o de recuperación<input name="code" inputmode="numeric" autocomplete="one-time-code" required maxlength="9"></label>
        <label>Contraseña nueva<input name="new_password" type="password" autocomplete="new-password" required></label><label>Confirmar contraseña nueva<input name="confirm_password" type="password" autocomplete="new-password" required></label><p class="hint">${POLICY}</p>`,
      email: `<h3 class="step-title">Enlace por correo</h3>${user}<p class="hint">Si la cuenta tiene un correo registrado, te llegará un enlace de un solo uso.</p>`,
      request: `<h3 class="step-title">Pedir a un administrador</h3>${user}<label>Mensaje (opcional)<input name="note" maxlength="300" placeholder="Ej.: cambié de teléfono"></label>`,
    };
    const el = step(`<form class="form-stack" id="forgot-form">${forms[mode]}<button class="btn btn-primary btn-block" type="submit">${mode === 'totp' ? 'Restablecer contraseña' : mode === 'email' ? 'Enviar enlace' : 'Enviar solicitud'}</button>
      <button class="link-button" type="button" id="forgot-back">Elegir otra opción</button></form>`);
    el.querySelector('#forgot-back').addEventListener('click', forgot);
    el.querySelector('#forgot-form').addEventListener('submit', async e => {
      e.preventDefault(); stepError(''); const f = e.target;
      try {
        let r;
        if (mode === 'totp') { if (!samePasswords(f)) return; r = await publicApi('/api/auth/reset/totp', {username: f.username.value.trim(), code: f.code.value.trim(), new_password: f.new_password.value}); }
        if (mode === 'email') r = await publicApi('/api/auth/reset/email', {username: f.username.value.trim()});
        if (mode === 'request') r = await publicApi('/api/auth/reset/request', {username: f.username.value.trim(), note: f.note.value.trim() || null});
        done(r.message);
      } catch (err) { stepError(err.message); }
    });
  }
  function done(message) {
    const el = step(`<div class="notice green">${esc(message)}</div><button class="btn btn-primary btn-block" type="button" id="done-back">Ir a iniciar sesión</button>`);
    el.querySelector('#done-back').addEventListener('click', showLoginForm);
  }
  function resetLink(token) {
    history.replaceState(null, '', location.pathname);
    const el = step(`<form class="form-stack" id="link-form"><h3 class="step-title">Elige tu contraseña nueva</h3>
      <label>Contraseña nueva<input name="new_password" type="password" autocomplete="new-password" required></label>
      <label>Confirmar contraseña nueva<input name="confirm_password" type="password" autocomplete="new-password" required></label>
      <label>Código de tu app de verificación<input name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="9" placeholder="Solo si usas verificación en dos pasos"></label>
      <p class="hint">${POLICY}</p><button class="btn btn-primary btn-block" type="submit">Guardar contraseña</button>
      <button class="link-button" type="button" data-back>Cancelar</button></form>`);
    el.querySelector('#link-form').addEventListener('submit', async e => {
      e.preventDefault(); stepError(''); if (!samePasswords(e.target)) return;
      try { const r = await publicApi('/api/auth/reset/email/confirm', {token, new_password: e.target.new_password.value, code: e.target.code.value.trim() || null}); done(r.message); }
      catch (err) { stepError(err.message); }
    });
  }

  // ------------------------------------------------------------ sesión restringida: cambiar contraseña o activar dos pasos
  function restricted(data) {
    if (data.session_scope === 'password') {
      const el = step(`<form class="form-stack" id="force-pass"><h3 class="step-title">Cambia tu contraseña temporal</h3>
        <p class="hint">Hola, ${esc(data.user.full_name)}. Por seguridad, elige una contraseña nueva antes de continuar.</p>
        <label>Contraseña temporal<input name="current_password" type="password" autocomplete="current-password" required></label>
        <label>Contraseña nueva<input name="new_password" type="password" autocomplete="new-password" required></label>
        <label>Confirmar contraseña nueva<input name="confirm_password" type="password" autocomplete="new-password" required></label>
        <p class="hint">${POLICY}</p><button class="btn btn-primary btn-block" type="submit">Guardar y continuar</button>
        <button class="link-button" type="button" data-back>Cerrar sesión</button></form>`);
      el.querySelector('#force-pass').addEventListener('submit', async e => {
        e.preventDefault(); stepError(''); if (!samePasswords(e.target)) return;
        try { const r = await C().api('/api/account/password', {method: 'POST', body: JSON.stringify({current_password: e.target.current_password.value, new_password: e.target.new_password.value})}); showLoginForm(); await C().afterLogin(r); }
        catch (err) { stepError(err.message); }
      });
      return;
    }
    const el = step(`<div class="step-title">Activa la verificación en dos pasos</div>
      <p class="hint">Tu rol (${esc(data.user.role_name)}) la exige. Necesitas Google Authenticator o Microsoft Authenticator en tu teléfono.</p>
      <div id="enroll-box"></div><button class="link-button" type="button" data-back>Cerrar sesión</button>`);
    enrollWizard(el.querySelector('#enroll-box'), async (session) => { showLoginForm(); await C().afterLogin(session); });
  }

  // Asistente de activación (se usa en la pantalla obligatoria y en «Mi cuenta»).
  function enrollWizard(box, onDone) {
    box.innerHTML = `<form class="form-stack" id="enroll-1"><label>Confirma tu contraseña<input name="current_password" type="password" autocomplete="current-password" required></label>
      <button class="btn btn-primary btn-block" type="submit">Generar código QR</button></form>`;
    box.querySelector('#enroll-1').addEventListener('submit', async e => {
      e.preventDefault();
      try {
        const s = await C().api('/api/account/2fa/setup', {method: 'POST', body: JSON.stringify({current_password: e.target.current_password.value})});
        box.innerHTML = `<ol class="steps-list"><li>Abre la app y elige <strong>Agregar cuenta → Escanear código QR</strong>.</li><li>Escanea este código:</li></ol>
          <div class="qr-box">${s.qr_svg}</div>
          <p class="hint center">¿No puedes escanear? Escribe esta clave en la app:<br><code class="secret-key">${esc(s.secret.replace(/(.{4})/g, '$1 ').trim())}</code></p>
          <form class="form-stack" id="enroll-2"><label>Código de 6 dígitos que muestra la app<input name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="7" required placeholder="000000"></label>
          <button class="btn btn-primary btn-block" type="submit">Activar</button></form>`;
        box.querySelector('#enroll-2').addEventListener('submit', async ev => {
          ev.preventDefault();
          try { const r = await C().api('/api/account/2fa/enable', {method: 'POST', body: JSON.stringify({code: ev.target.code.value.trim()})}); recoveryCodes(box, r.recovery_codes, () => onDone(r)); }
          catch (err) { C().toast(err.message, true); ev.target.code.value = ''; ev.target.code.focus(); }
        });
        box.querySelector('input[name=code]').focus();
      } catch (err) { C().toast(err.message, true); }
    });
  }
  function recoveryCodes(box, codes, onDone) {
    const text = `CANE-IT Attendance Hub · Códigos de recuperación\nCuenta: ${C().state.user?.username || ''}\nGenerados: ${new Date().toLocaleString('es-MX')}\n\nCada código sirve una sola vez.\n\n${codes.join('\n')}\n`;
    box.innerHTML = `<div class="notice green">Verificación en dos pasos activada.</div>
      <p class="hint">Guarda estos <strong>10 códigos de recuperación</strong> en un lugar seguro. Sirven para entrar o restablecer tu contraseña si pierdes el teléfono. Cada uno funciona una sola vez y no se volverán a mostrar.</p>
      <div class="codes-grid">${codes.map(c => `<code>${esc(c)}</code>`).join('')}</div>
      <div class="form-actions start"><button class="btn btn-secondary" type="button" id="codes-dl">Descargar .txt</button><button class="btn btn-secondary" type="button" id="codes-copy">Copiar</button></div>
      <label class="check-line"><input type="checkbox" id="codes-saved"> Ya guardé mis códigos</label>
      <button class="btn btn-primary btn-block" type="button" id="codes-done" disabled>Continuar</button>`;
    box.querySelector('#codes-dl').addEventListener('click', () => download('codigos-recuperacion-cane-it.txt', text));
    box.querySelector('#codes-copy').addEventListener('click', () => navigator.clipboard?.writeText(codes.join('\n')).then(() => C().toast('Códigos copiados.')));
    box.querySelector('#codes-saved').addEventListener('change', e => { box.querySelector('#codes-done').disabled = !e.target.checked; });
    box.querySelector('#codes-done').addEventListener('click', onDone);
  }

  // ------------------------------------------------------------ Mi cuenta
  async function account() {
    const me = await C().api('/api/account');
    const twofa = me.totp_enabled
      ? `<p><span class="badge green">Activa</span> <span class="hint">Te quedan ${me.recovery_codes_left} códigos de recuperación.</span></p>
         <div class="form-actions start"><button class="btn btn-secondary" type="button" id="acc-codes">Generar códigos nuevos</button>${me.requires_2fa ? '' : '<button class="btn btn-danger" type="button" id="acc-off">Desactivar</button>'}</div>
         ${me.requires_2fa ? '<p class="hint">Tu rol exige la verificación en dos pasos. Si cambias de teléfono, pide a un administrador que la restablezca.</p>' : ''}`
      : `<p><span class="badge gray">Sin configurar</span></p><div id="acc-enroll"><button class="btn btn-primary" type="button" id="acc-on">Activar verificación en dos pasos</button></div>`;
    const m = modal(`<div class="modal-header"><div><h3>Mi cuenta</h3><p>${esc(me.username)} · ${esc(me.role_name)}${me.last_login_at ? ' · último acceso ' + dateFmt(me.last_login_at) : ''}</p></div><button class="btn btn-secondary btn-small" data-close>Cerrar</button></div>
      ${me.weak_username ? `<div class="notice amber">Tu usuario «${esc(me.username)}» es de los que los atacantes prueban primero. Cámbialo por uno personal.</div>` : ''}
      <div class="account-grid">
        <form class="form-card full" id="acc-user"><h4>Nombre de usuario</h4><div class="form-stack">
          <div class="field"><label>Usuario nuevo<input name="new_username" value="${me.weak_username ? '' : esc(me.username)}" placeholder="Ej. jperez" minlength="3" maxlength="80" pattern="[A-Za-z0-9_.\\-]+" required autocomplete="username"></label><small>No se permiten admin, administrador, root, test, soporte ni sus variantes.</small></div>
          ${pwField('current_password', 'Contraseña actual', 'current-password')}
        </div><div class="form-actions"><button class="btn btn-primary" type="submit">Cambiar usuario</button></div></form>
        <form class="form-card" id="acc-profile"><h4>Datos</h4><div class="form-stack">
          <div class="field"><label>Nombre completo<input name="full_name" value="${esc(me.full_name)}" minlength="2" maxlength="160" required></label></div>
          <div class="field"><label>Correo electrónico<input name="email" type="email" value="${esc(me.email || '')}" maxlength="200" placeholder="nombre@empresa.com"></label><small>Para recibir el enlace si olvidas tu contraseña.</small></div>
        </div><div class="form-actions"><button class="btn btn-primary" type="submit">Guardar</button></div></form>
        <form class="form-card" id="acc-pass"><h4>Cambiar contraseña</h4><div class="form-stack">
          ${pwField('current_password', 'Contraseña actual', 'current-password')}${pwField('new_password', 'Contraseña nueva')}${pwField('confirm_password', 'Confirmar contraseña nueva')}
          <small class="hint">${POLICY} Se cerrarán tus demás sesiones.</small></div><div class="form-actions"><button class="btn btn-primary" type="submit">Cambiar contraseña</button></div></form>
        <section class="form-card full"><h4>Verificación en dos pasos</h4><p class="hint">Además de la contraseña, se pide un código de Google Authenticator o Microsoft Authenticator.</p><div id="acc-2fa">${twofa}</div></section>
      </div>`, {wide: true});
    const el = m.el;
    el.querySelector('#acc-profile').addEventListener('submit', async e => {
      e.preventDefault();
      try { await C().api('/api/account/profile', {method: 'PUT', body: JSON.stringify({full_name: e.target.full_name.value.trim(), email: e.target.email.value.trim()})}); await C().refreshUser(); C().toast('Datos guardados.'); }
      catch (err) { C().toast(err.message, true); }
    });
    el.querySelector('#acc-user').addEventListener('submit', async e => {
      e.preventDefault();
      try { const u = await C().api('/api/account/username', {method: 'POST', body: JSON.stringify({new_username: e.target.new_username.value.trim(), current_password: e.target.current_password.value})}); await C().refreshUser(); m.close(); C().reloadView(); C().toast(`Listo. Ahora entras como «${u.username}».`); }
      catch (err) { C().toast(err.message, true); }
    });
    el.querySelector('#acc-pass').addEventListener('submit', async e => {
      e.preventDefault(); if (!samePasswords(e.target)) return;
      try { const r = await C().api('/api/account/password', {method: 'POST', body: JSON.stringify({current_password: e.target.current_password.value, new_password: e.target.new_password.value})}); keepSession(r); e.target.reset(); C().toast('Contraseña cambiada. Tus demás sesiones se cerraron.'); }
      catch (err) { C().toast(err.message, true); }
    });
    el.querySelector('#acc-on')?.addEventListener('click', () => enrollWizard(el.querySelector('#acc-enroll'), (r) => { keepSession(r); m.close(); C().toast('Verificación en dos pasos activada.'); }));
    el.querySelector('#acc-codes')?.addEventListener('click', () => codePrompt(el.querySelector('#acc-2fa'), 'Generar códigos nuevos', async (pw, code) => {
      const r = await C().api('/api/account/2fa/recovery-codes', {method: 'POST', body: JSON.stringify({current_password: pw, code})});
      recoveryCodes(el.querySelector('#acc-2fa'), r.recovery_codes, () => m.close());
    }));
    el.querySelector('#acc-off')?.addEventListener('click', () => codePrompt(el.querySelector('#acc-2fa'), 'Desactivar', async (pw, code) => {
      const r = await C().api('/api/account/2fa/disable', {method: 'POST', body: JSON.stringify({current_password: pw, code})}); keepSession(r); m.close(); C().toast('Verificación en dos pasos desactivada.');
    }, true));
  }
  function codePrompt(box, label, action, danger = false) {
    box.innerHTML = `<form class="form-grid two" id="code-prompt">${pwField('pw', 'Contraseña actual', 'current-password')}<div class="field"><label>Código de la app<input name="code" inputmode="numeric" maxlength="9" required></label></div>
      <div class="form-actions full"><button class="btn ${danger ? 'btn-danger' : 'btn-primary'}" type="submit">${label}</button></div></form>`;
    box.querySelector('#code-prompt').addEventListener('submit', async e => { e.preventDefault(); try { await action(e.target.pw.value, e.target.code.value.trim()); } catch (err) { C().toast(err.message, true); } });
  }
  function keepSession(r) {
    if (!r || !r.access_token) return;
    C().state.token = r.access_token; sessionStorage.setItem('attendance_token', r.access_token);
    if (r.user) C().state.user = r.user;
  }

  // ------------------------------------------------------------ Usuarios y roles
  function weakBanner() {
    const u = C().state.user || {}; let b = $('weak-user-banner');
    if (!u.weak_username) { b?.remove(); return; }
    if (!b) {
      b = document.createElement('div'); b.id = 'weak-user-banner'; b.className = 'notice amber weak-banner';
      document.querySelector('.page-wrap')?.prepend(b);
    }
    b.innerHTML = `Tu usuario «${esc(u.username)}» es de los más usados en ataques. <button class="btn btn-small btn-secondary" type="button">Cambiar usuario</button>`;
    b.querySelector('button').onclick = () => account().catch(err => C().toast(err.message, true));
  }
  async function badge() {
    weakBanner();
    const el = $('nav-requests'); if (!el) return;
    if (!C().can('requests.view')) { el.classList.add('hidden'); return; }
    try { const rows = await C().api('/api/admin/access/requests?status_filter=pending'); el.textContent = rows.length; el.classList.toggle('hidden', !rows.length); }
    catch { el.classList.add('hidden'); }
  }
  const scopeText = (u) => u.scope_mode === 'all' ? 'Todo el personal'
    : ([...u.departments, ...u.user_group_ids.map(g => 'Grupo ' + g)].join(', ') || 'Sin asignar') + (u.employees_in_scope != null ? ` · ${u.employees_in_scope} empleado(s)` : '');

  async function renderUsers(view) {
    const can = C().can;
    const tabs = [['users', 'Usuarios', 'users.view'], ['roles', 'Roles', 'roles.view'], ['requests', 'Solicitudes', 'requests.view']]
      .filter(t => can(t[2]) || (t[0] === 'roles' && can('users.view')));
    if (C().state.user.role === 'admin') tabs.push(['policy', 'Políticas de acceso', 'system.edit']);
    if (!tabs.find(t => t[0] === ACCESS.tab)) ACCESS.tab = tabs[0][0];
    view.innerHTML = `<div class="page-heading"><div><h3>Usuarios y roles</h3><p>Quién entra al panel, qué puede hacer cada rol y sobre qué personal. Los empleados que checan desde el teléfono se administran en el Directorio de empleados.</p></div></div>
      <div class="tabs" role="tablist">${tabs.map(t => `<button class="tab ${ACCESS.tab === t[0] ? 'active' : ''}" data-tab="${t[0]}">${t[1]}${t[0] === 'requests' ? ' <span class="nav-count hidden" id="tab-requests"></span>' : ''}</button>`).join('')}</div><div id="access-body"><div class="empty">Cargando…</div></div>`;
    view.querySelectorAll('[data-tab]').forEach(b => b.addEventListener('click', () => { ACCESS.tab = b.dataset.tab; renderUsers(view); }));
    const body = view.querySelector('#access-body');
    try {
      if (ACCESS.tab === 'users') await usersTab(body, view);
      if (ACCESS.tab === 'roles') await rolesTab(body, view);
      if (ACCESS.tab === 'requests') await requestsTab(body, view);
      if (ACCESS.tab === 'policy') await policyTab(body);
    } catch (err) { body.innerHTML = `<div class="empty">${esc(err.message)}</div>`; }
    if (can('requests.view')) C().api('/api/admin/access/requests?status_filter=pending').then(rows => { const t = view.querySelector('#tab-requests'); if (t) { t.textContent = rows.length; t.classList.toggle('hidden', !rows.length); } }).catch(() => {});
    badge();
  }

  async function usersTab(body, view) {
    const can = C().can;
    const [users, roles] = await Promise.all([C().api('/api/admin/access/users'), C().api('/api/admin/access/roles')]);
    const me = C().state.user;
    const row = (u) => {
      const status = !u.active ? '<span class="badge gray">Inactivo</span>' : u.locked_minutes ? `<span class="badge red">Bloqueado ${u.locked_minutes} min</span>` : u.must_change_password ? '<span class="badge amber">Contraseña temporal</span>' : '<span class="badge green">Activo</span>';
      const weak = u.weak_username ? ' <span class="badge amber" title="Usuario de los más usados en ataques">Usuario vulnerable</span>' : '';
      const twofa = u.totp_enabled ? '<span class="badge green">Activa</span>' : u.requires_2fa ? '<span class="badge amber">Pendiente</span>' : '<span class="badge gray">No</span>';
      const editable = can('users.edit') && (u.manageable ?? (!u.is_admin || me.role === 'admin'));
      const actions = editable ? `<button class="btn btn-secondary btn-small" data-edit="${u.id}">Editar</button>
        <select class="search-input row-menu" data-menu="${u.id}" aria-label="Más acciones"><option value="">Más…</option>${u.id === me.id ? '' : '<option value="reset-password">Restablecer contraseña</option>'}${u.totp_enabled && u.id !== me.id ? '<option value="reset-2fa">Restablecer dos pasos</option>' : ''}<option value="logout">Cerrar sesiones</option>${u.locked_minutes ? '<option value="unlock">Desbloquear</option>' : ''}</select>` : '';
      return `<tr><td class="user-cell"><strong>${esc(u.full_name)}</strong>${u.id === me.id ? '<span class="badge gray">Tú</span>' : ''}<small class="muted">${esc(u.username)}</small>${u.email ? `<small class="muted">${esc(u.email)}</small>` : ''}${u.pending_request ? '<span class="badge amber">Pidió cambio de contraseña</span>' : ''}</td>
        <td>${esc(u.role_name)}</td><td>${esc(scopeText(u))}</td><td>${twofa}</td><td>${u.last_login_at ? dateFmt(u.last_login_at) : '<span class="muted">Nunca</span>'}</td><td>${status}${weak}</td><td class="row-actions">${actions}</td></tr>`;
    };
    body.innerHTML = `<div class="table-card"><div class="table-toolbar"><h4>Usuarios del panel <span class="muted">(${users.length})</span></h4>${can('users.create') ? '<button class="btn btn-primary" id="user-new">Nuevo usuario</button>' : ''}</div>
      <div class="table-scroll"><table><thead><tr><th>Usuario</th><th>Rol</th><th>Alcance</th><th>Dos pasos</th><th>Último acceso</th><th>Estado</th><th></th></tr></thead><tbody>${users.map(row).join('') || '<tr><td colspan="7" class="empty">Sin usuarios.</td></tr>'}</tbody></table></div></div>`;
    body.querySelector('#user-new')?.addEventListener('click', () => userModal(null, roles, () => renderUsers(view)));
    body.querySelectorAll('[data-edit]').forEach(b => b.addEventListener('click', () => userModal(users.find(u => String(u.id) === b.dataset.edit), roles, () => renderUsers(view))));
    body.querySelectorAll('[data-menu]').forEach(sel => sel.addEventListener('change', async () => {
      const action = sel.value; sel.value = ''; if (!action) return;
      const u = users.find(x => String(x.id) === sel.dataset.menu);
      const ask = {'reset-password': `Se generará una contraseña temporal para «${u.username}» y se cerrarán sus sesiones. ¿Continuar?`, 'reset-2fa': `«${u.username}» tendrá que configurar de nuevo la app de verificación. ¿Continuar?`, logout: `¿Cerrar todas las sesiones abiertas de «${u.username}»?`, unlock: null}[action];
      if (ask && !confirm(ask)) return;
      try {
        const r = await C().api(`/api/admin/access/users/${u.id}/${action}`, {method: 'POST'});
        if (r.temporary_password) tempPasswordModal(r.username, r.temporary_password); else C().toast('Listo.');
        renderUsers(view);
      } catch (err) { C().toast(err.message, true); }
    }));
  }

  async function userModal(user, roles, onSaved) {
    const options = await C().api('/api/admin/access/scope-options');
    const me = C().state.user;
    const assignable = roles.filter(r => r.assignable ?? (me.role === 'admin' || (!r.locked && r.scope_mode !== 'all' && r.permissions.every(p => me.permissions.includes(p)))));
    if (user && !assignable.some(r => r.id === user.role_id)) { const cur = roles.find(r => r.id === user.role_id); if (cur) assignable.unshift(cur); }
    const sel = (list = [], value) => list.includes(value) ? 'checked' : '';
    const m = modal(`<form id="user-form"><div class="modal-header"><div><h3>${user ? 'Editar ' + esc(user.full_name) : 'Nuevo usuario del panel'}</h3><p>${user ? esc(user.username) : 'Para supervisores, Recursos Humanos, auditores o cualquier rol personalizado.'}</p></div></div>
      <div class="form-grid two">
        ${user ? '' : '<div class="field"><label>Usuario<input name="username" required minlength="3" maxlength="80" pattern="[A-Za-z0-9_.\\-]+" autocomplete="off"></label><small>Letras, números, punto, guion o guion bajo.</small></div>'}
        <div class="field"><label>Nombre completo<input name="full_name" required minlength="2" maxlength="160" value="${esc(user?.full_name || '')}"></label></div>
        <div class="field"><label>Correo electrónico<input name="email" type="email" maxlength="200" value="${esc(user?.email || '')}" placeholder="Opcional"></label></div>
        <div class="field"><label>Rol<select name="role_id" required>${assignable.map(r => `<option value="${r.id}" ${user?.role_id === r.id ? 'selected' : ''}>${esc(r.name)}</option>`).join('')}</select></label><small id="role-hint"></small></div>
      </div>
      <div id="scope-box" class="scope-box"><h4>Personal asignado</h4><p class="hint">Este rol solo ve a los empleados de los departamentos o grupos que marques.</p>
        <div class="grid-two"><div><div class="mini-label">Departamentos</div><div class="check-grid">${options.departments.map(d => `<label class="check-line"><input type="checkbox" name="departments" value="${esc(d)}" ${sel(user?.departments, d)}> ${esc(d)}</label>`).join('') || '<span class="hint">Sincroniza primero el directorio de BioStar X.</span>'}</div></div>
        <div><div class="mini-label">Grupos de usuarios</div><div class="check-grid">${options.user_groups.map(g => `<label class="check-line"><input type="checkbox" name="user_group_ids" value="${esc(g.id)}" ${sel(user?.user_group_ids, g.id)}> ${esc(g.name)}</label>`).join('') || '<span class="hint">Sin grupos sincronizados.</span>'}</div></div></div></div>
      ${user ? `<label class="check-line spaced"><input type="checkbox" name="active" ${user.active ? 'checked' : ''} ${user.id === me.id ? 'disabled' : ''}> Cuenta activa</label>`
        : `<div class="form-stack spaced"><label class="check-line"><input type="radio" name="pw_mode" value="temp" checked> Generar una contraseña temporal (recomendado)</label><label class="check-line"><input type="radio" name="pw_mode" value="own"> Definir la contraseña inicial</label>
           <div class="field hidden" id="own-pass"><label>Contraseña inicial<input name="password" type="password" autocomplete="new-password" maxlength="128"></label><small>${POLICY} Se pedirá cambiarla al entrar.</small></div></div>`}
      <div class="form-actions"><button type="button" class="btn btn-secondary" data-close>Cancelar</button><button class="btn btn-primary" type="submit">${user ? 'Guardar cambios' : 'Crear usuario'}</button></div></form>`, {wide: true});
    const form = m.el.querySelector('#user-form');
    const sync = () => {
      const role = roles.find(r => String(r.id) === form.role_id.value);
      m.el.querySelector('#scope-box').classList.toggle('hidden', !role || role.scope_mode === 'all');
      m.el.querySelector('#role-hint').textContent = role ? `${role.description || ''}${role.require_2fa ? ' Exige verificación en dos pasos.' : ''}` : '';
    };
    form.role_id.addEventListener('change', sync); sync();
    form.querySelectorAll('[name=pw_mode]').forEach(r => r.addEventListener('change', () => m.el.querySelector('#own-pass').classList.toggle('hidden', form.pw_mode.value !== 'own')));
    form.addEventListener('submit', async e => {
      e.preventDefault();
      const fd = new FormData(form);
      const payload = {full_name: fd.get('full_name').trim(), email: (fd.get('email') || '').trim() || null, role_id: Number(fd.get('role_id')), departments: fd.getAll('departments'), user_group_ids: fd.getAll('user_group_ids')};
      try {
        if (user) { payload.active = user.id === me.id ? true : form.active.checked; await C().api(`/api/admin/access/users/${user.id}`, {method: 'PUT', body: JSON.stringify(payload)}); m.close(); C().toast('Usuario actualizado.'); }
        else {
          Object.assign(payload, {username: fd.get('username').trim(), password: fd.get('pw_mode') === 'own' ? fd.get('password') : null});
          const r = await C().api('/api/admin/access/users', {method: 'POST', body: JSON.stringify(payload)}); m.close();
          if (r.temporary_password) tempPasswordModal(r.username, r.temporary_password, 'Usuario creado'); else C().toast('Usuario creado. Se le pedirá cambiar la contraseña al entrar.');
        }
        onSaved();
      } catch (err) { C().toast(err.message, true); }
    });
  }

  async function rolesTab(body, view) {
    const can = C().can;
    const me = C().state.user;
    const [roles, catalog] = await Promise.all([C().api('/api/admin/access/roles'), C().api('/api/admin/access/catalog')]);
    const total = catalog.modules.reduce((n, m) => n + m.actions.length, 0);
    body.innerHTML = `<div class="table-card"><div class="table-toolbar"><h4>Roles <span class="muted">(${roles.length})</span></h4>${can('roles.create') ? '<button class="btn btn-primary" id="role-new">Nuevo rol</button>' : ''}</div>
      <div class="table-scroll"><table><thead><tr><th>Rol</th><th>Alcance</th><th>Permisos</th><th>Dos pasos</th><th>Usuarios</th><th></th></tr></thead><tbody>${roles.map(r => `<tr>
        <td><strong>${esc(r.name)}</strong> ${r.locked ? '<span class="badge gray">Bloqueado</span>' : r.builtin ? '<span class="badge gray">Incluido</span>' : '<span class="badge green">Personalizado</span>'}<br><small class="muted">${esc(r.description)}</small></td>
        <td>${r.scope_mode === 'all' ? 'Todo el personal' : 'Personal asignado'}</td><td>${r.permissions.length} de ${total}</td><td>${r.require_2fa ? '<span class="badge amber">Obligatoria</span>' : '<span class="muted">Opcional</span>'}</td><td>${r.users}</td>
        <td class="row-actions"><button class="btn btn-secondary btn-small" data-role="${r.id}">${r.locked || !can('roles.edit') || r.editable === false ? 'Ver' : 'Editar'}</button>${can('roles.create') && (me.role === 'admin' || r.scope_mode !== 'all') ? `<button class="btn btn-secondary btn-small" data-dup="${r.id}">Duplicar</button>` : ''}${!r.builtin && can('roles.delete') && r.editable !== false ? `<button class="btn btn-danger btn-small" data-del="${r.id}">Eliminar</button>` : ''}</td></tr>`).join('')}</tbody></table></div></div>
      <p class="hint spaced">Los roles incluidos se pueden ajustar, pero no eliminar. El rol Administrador siempre tiene todos los permisos. Para crear un rol parecido a otro, usa «Duplicar».</p>`;
    body.querySelector('#role-new')?.addEventListener('click', () => roleModal(null, catalog, () => renderUsers(view)));
    body.querySelectorAll('[data-role]').forEach(b => b.addEventListener('click', () => roleModal(roles.find(r => String(r.id) === b.dataset.role), catalog, () => renderUsers(view))));
    body.querySelectorAll('[data-dup]').forEach(b => b.addEventListener('click', async () => { try { const r = await C().api(`/api/admin/access/roles/${b.dataset.dup}/duplicate`, {method: 'POST'}); C().toast(`Se creó «${r.name}».`); await renderUsers(view); roleModal(r, catalog, () => renderUsers(view)); } catch (err) { C().toast(err.message, true); } }));
    body.querySelectorAll('[data-del]').forEach(b => b.addEventListener('click', async () => { const r = roles.find(x => String(x.id) === b.dataset.del); if (!confirm(`¿Eliminar el rol «${r.name}»?`)) return; try { await C().api(`/api/admin/access/roles/${r.id}`, {method: 'DELETE'}); C().toast('Rol eliminado.'); renderUsers(view); } catch (err) { C().toast(err.message, true); } }));
  }

  function roleModal(role, catalog, onSaved) {
    const readOnly = role && (role.locked || !C().can('roles.edit') || role.editable === false);
    const isAdmin = C().state.user.role === 'admin';
    const mine = C().state.user.permissions;
    const has = (p) => role ? role.permissions.includes(p) : p.endsWith('.view') && ['dashboard.view'].includes(p);
    const dis = (p) => readOnly || !mine.includes(p) ? 'disabled' : '';
    const rows = catalog.modules.map(mod => `<tr><th scope="row">${esc(mod.label)}</th><td><div class="perm-row">${mod.actions.map(a => `<label class="check-line"><input type="checkbox" name="perm" value="${a.permission}" ${has(a.permission) ? 'checked' : ''} ${dis(a.permission)}> ${esc(a.label)}</label>`).join('')}</div></td>
      <td class="perm-quick">${readOnly ? '' : `<button type="button" class="link-button" data-all="${mod.key}">Todo</button><button type="button" class="link-button" data-none="${mod.key}">Nada</button>`}</td></tr>`).join('');
    const m = modal(`<form id="role-form"><div class="modal-header"><div><h3>${role ? esc(role.name) : 'Nuevo rol'}</h3><p>${readOnly ? (role.locked ? 'El rol Administrador no se puede modificar.' : role.editable === false && C().can('roles.edit') ? 'Solo un administrador puede modificar este rol (rol incluido, con acceso a todo el personal o usado por cuentas que no administras).' : 'Solo lectura.') : 'Marca lo que este rol puede hacer. Ver es necesario para que aparezca la sección en el menú.'}</p></div></div>
      <div class="form-grid two"><div class="field"><label>Nombre<input name="name" required minlength="2" maxlength="80" value="${esc(role?.name || '')}" ${readOnly ? 'disabled' : ''}></label></div>
        <div class="field"><label>Descripción<input name="description" maxlength="300" value="${esc(role?.description || '')}" ${readOnly ? 'disabled' : ''} placeholder="Para qué sirve este rol"></label></div></div>
      <div class="form-grid two spaced"><div class="field"><div class="mini-label">Personal que puede ver</div>
          <label class="check-line"><input type="radio" name="scope_mode" value="all" ${role?.scope_mode === 'all' ? 'checked' : ''} ${readOnly || !isAdmin ? 'disabled' : ''}> Todo el personal${isAdmin ? '' : ' <small>(solo un administrador)</small>'}</label>
          <label class="check-line"><input type="radio" name="scope_mode" value="assigned" ${!role || role.scope_mode !== 'all' ? 'checked' : ''} ${readOnly ? 'disabled' : ''}> Solo los departamentos o grupos asignados a cada usuario</label></div>
        <div class="field"><div class="mini-label">Seguridad</div><label class="check-line"><input type="checkbox" name="require_2fa" ${role?.require_2fa ? 'checked' : ''} ${readOnly ? 'disabled' : ''}> Exigir verificación en dos pasos</label></div></div>
      <div class="table-card perm-table spaced"><div class="table-scroll"><table><thead><tr><th>Módulo</th><th>Permisos</th><th></th></tr></thead><tbody>${rows}</tbody></table></div></div>
      ${!readOnly && C().state.user.role !== 'admin' ? '<p class="hint">Los permisos que tu propio rol no tiene aparecen deshabilitados.</p>' : ''}
      <div class="form-actions"><button type="button" class="btn btn-secondary" data-close>${readOnly ? 'Cerrar' : 'Cancelar'}</button>${readOnly ? '' : `<button class="btn btn-primary" type="submit">${role ? 'Guardar rol' : 'Crear rol'}</button>`}</div></form>`, {wide: true});
    const form = m.el.querySelector('#role-form');
    const toggle = (key, on) => form.querySelectorAll(`input[name=perm][value^="${key}."]:not(:disabled)`).forEach(i => { i.checked = on; });
    form.querySelectorAll('[data-all]').forEach(b => b.addEventListener('click', () => toggle(b.dataset.all, true)));
    form.querySelectorAll('[data-none]').forEach(b => b.addEventListener('click', () => toggle(b.dataset.none, false)));
    form.querySelectorAll('input[name=perm]').forEach(i => i.addEventListener('change', () => {  // sin «Ver» no tiene sentido lo demás
      const [mod, act] = i.value.split('.');
      const viewBox = form.querySelector(`input[name=perm][value="${mod}.view"]`);
      if (act !== 'view' && i.checked && viewBox && !viewBox.disabled) viewBox.checked = true;
      if (act === 'view' && !i.checked) toggle(mod, false);
    }));
    form.addEventListener('submit', async e => {
      e.preventDefault();
      const fd = new FormData(form);
      const payload = {name: fd.get('name').trim(), description: (fd.get('description') || '').trim(), scope_mode: fd.get('scope_mode'), require_2fa: form.require_2fa.checked,
        permissions: [...form.querySelectorAll('input[name=perm]:checked')].map(i => i.value)};
      try { await C().api(role ? `/api/admin/access/roles/${role.id}` : '/api/admin/access/roles', {method: role ? 'PUT' : 'POST', body: JSON.stringify(payload)}); m.close(); C().toast(role ? 'Rol guardado. Sus usuarios deberán iniciar sesión de nuevo.' : 'Rol creado.'); onSaved(); }
      catch (err) { C().toast(err.message, true); }
    });
  }

  async function requestsTab(body, view) {
    const can = C().can;
    const rows = await C().api(`/api/admin/access/requests?status_filter=${ACCESS.reqFilter}`);
    const st = {pending: '<span class="badge amber">Pendiente</span>', approved: '<span class="badge green">Aprobada</span>', rejected: '<span class="badge gray">Rechazada</span>'};
    body.innerHTML = `<div class="table-card"><div class="table-toolbar"><h4>Solicitudes de cambio de contraseña</h4><select class="search-input" id="req-filter"><option value="pending" ${ACCESS.reqFilter === 'pending' ? 'selected' : ''}>Pendientes</option><option value="all" ${ACCESS.reqFilter === 'all' ? 'selected' : ''}>Todas</option></select></div>
      <div class="table-scroll"><table><thead><tr><th>Usuario</th><th>Fecha</th><th>Equipo (IP)</th><th>Mensaje</th><th>Estado</th><th></th></tr></thead><tbody>${rows.map(r => `<tr>
        <td><strong>${esc(r.full_name)}</strong><br><small class="muted">${esc(r.username)}</small></td><td>${dateFmt(r.requested_at)}</td><td>${esc(r.ip || '—')}</td><td>${esc(r.note || '—')}</td>
        <td>${st[r.status] || esc(r.status)}${r.resolved_by ? `<br><small class="muted">${esc(r.resolved_by)} · ${dateFmt(r.resolved_at)}</small>` : ''}</td>
        <td class="row-actions">${r.status === 'pending' && can('requests.approve') ? `<button class="btn btn-primary btn-small" data-approve="${r.id}">Aprobar</button><button class="btn btn-secondary btn-small" data-reject="${r.id}">Rechazar</button>` : ''}</td></tr>`).join('') || '<tr><td colspan="6" class="empty">No hay solicitudes.</td></tr>'}</tbody></table></div></div>
      <p class="hint spaced">Antes de aprobar, confirma con la persona que la solicitud es suya (por teléfono o en persona). Al aprobar se genera una contraseña temporal.</p>`;
    body.querySelector('#req-filter').addEventListener('change', e => { ACCESS.reqFilter = e.target.value; renderUsers(view); });
    body.querySelectorAll('[data-approve]').forEach(b => b.addEventListener('click', async () => { try { const r = await C().api(`/api/admin/access/requests/${b.dataset.approve}/approve`, {method: 'POST'}); tempPasswordModal(r.username, r.temporary_password, 'Solicitud aprobada'); renderUsers(view); } catch (err) { C().toast(err.message, true); } }));
    body.querySelectorAll('[data-reject]').forEach(b => b.addEventListener('click', async () => { if (!confirm('¿Rechazar la solicitud?')) return; try { await C().api(`/api/admin/access/requests/${b.dataset.reject}/reject`, {method: 'POST'}); C().toast('Solicitud rechazada.'); renderUsers(view); } catch (err) { C().toast(err.message, true); } }));
  }

  async function policyTab(body) {
    const all = await C().api('/api/admin/system/settings');
    const s = all.security, mail = all.alerts;
    const mailOk = mail.smtp_host && (mail.smtp_from || mail.smtp_username);
    body.innerHTML = `<form class="form-card" id="policy-form"><h4>Políticas de acceso</h4><div class="form-grid two">
      <div class="field"><label>Intentos fallidos antes de bloquear<input name="login_max_attempts" type="number" min="3" max="20" value="${esc(s.login_max_attempts)}"></label></div>
      <div class="field"><label>Minutos de bloqueo<input name="login_lock_minutes" type="number" min="1" max="1440" value="${esc(s.login_lock_minutes)}"></label></div>
      <div class="field"><label>Vigencia del enlace por correo (minutos)<input name="password_reset_minutes" type="number" min="5" max="1440" value="${esc(s.password_reset_minutes)}"></label></div>
      <div class="field"><label>Dirección del panel para los enlaces<input name="panel_public_url" type="url" maxlength="200" value="${esc(s.panel_public_url || '')}" placeholder="https://asistencia.empresa.com"></label><small>Vacío: se usa el nombre de este servidor.</small></div>
      </div><p class="hint">Correo para restablecer contraseñas: ${mailOk ? '<span class="badge green">Configurado</span>' : '<span class="badge amber">Sin configurar</span> — configúralo en Servicios y configuración → Respaldos y alertas.'} La verificación en dos pasos es obligatoria para administradores.</p>
      <div class="form-actions"><button class="btn btn-primary" type="submit">Guardar políticas</button></div></form>`;
    body.querySelector('#policy-form').addEventListener('submit', async e => {
      e.preventDefault(); const f = e.target;
      const payload = {login_max_attempts: Number(f.login_max_attempts.value), login_lock_minutes: Number(f.login_lock_minutes.value), password_reset_minutes: Number(f.password_reset_minutes.value), panel_public_url: f.panel_public_url.value.trim()};
      try { const r = await C().api('/api/admin/system/settings/security', {method: 'PUT', body: JSON.stringify(payload)}); C().toast(r.changed.length ? 'Políticas guardadas.' : 'Sin cambios.'); }
      catch (err) { C().toast(err.message, true); }
    });
  }

  // ------------------------------------------------------------ Bitácora de seguridad
  function logQuery() {
    const p = new URLSearchParams({category: LOG.category, outcome: LOG.outcome});
    if (LOG.q) p.set('q', LOG.q); if (LOG.start) p.set('start', LOG.start); if (LOG.end) p.set('end', LOG.end);
    return p.toString();
  }
  async function renderLog(view) {
    const cats = [['all', 'Todos los eventos'], ['login', 'Inicios de sesión'], ['account', 'Cambios en cuentas propias'], ['reset', 'Restablecimientos'], ['users', 'Usuarios'], ['roles', 'Roles']];
    view.innerHTML = `<div class="page-heading"><div><h3>Bitácora de seguridad</h3><p>Inicios de sesión, intentos fallidos, bloqueos, cambios de contraseña y de dos pasos, solicitudes, restablecimientos y cambios de usuarios y roles, con fecha, hora y equipo (IP).</p></div></div>
      <form class="table-card log-filters" id="log-form"><div class="filters-row">
        <div class="field"><label>Tipo<select name="category">${cats.map(c => `<option value="${c[0]}" ${LOG.category === c[0] ? 'selected' : ''}>${c[1]}</option>`).join('')}</select></label></div>
        <div class="field"><label>Resultado<select name="outcome"><option value="all">Todos</option><option value="ok" ${LOG.outcome === 'ok' ? 'selected' : ''}>Correctos</option><option value="failed" ${LOG.outcome === 'failed' ? 'selected' : ''}>Fallidos</option></select></label></div>
        <div class="field"><label>Desde<input type="date" name="start" value="${esc(LOG.start)}"></label></div>
        <div class="field"><label>Hasta<input type="date" name="end" value="${esc(LOG.end)}"></label></div>
        <div class="field grow"><label>Buscar<input name="q" value="${esc(LOG.q)}" placeholder="Usuario, IP o detalle"></label></div>
        <div class="filters-actions"><button class="btn btn-primary" type="submit">Filtrar</button>${C().can('audit.export') ? '<button class="btn btn-secondary" type="button" id="log-csv">Exportar CSV</button>' : ''}</div>
      </div></form>
      <div class="table-card"><div class="table-scroll"><table><thead><tr><th>Fecha y hora</th><th>Evento</th><th>Realizado por</th><th>Cuenta afectada</th><th>Equipo (IP)</th></tr></thead><tbody id="log-rows"><tr><td colspan="5" class="empty">Cargando…</td></tr></tbody></table></div></div>`;
    const form = view.querySelector('#log-form');
    form.addEventListener('submit', e => { e.preventDefault(); const fd = new FormData(form); Object.assign(LOG, {category: fd.get('category'), outcome: fd.get('outcome'), start: fd.get('start'), end: fd.get('end'), q: fd.get('q').trim()}); renderLog(view); });
    view.querySelector('#log-csv')?.addEventListener('click', async () => {
      try {
        const r = await fetch('/api/admin/security-log/export.csv?' + logQuery(), {headers: {Authorization: `Bearer ${C().state.token}`}});
        if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `Error HTTP ${r.status}`);
        const blob = await r.blob(); const url = URL.createObjectURL(blob);
        const a = Object.assign(document.createElement('a'), {href: url, download: `bitacora-seguridad-${new Date().toISOString().slice(0, 10)}.csv`}); document.body.appendChild(a); a.click(); a.remove();
      } catch (err) { C().toast(err.message, true); }
    });
    try {
      const rows = await C().api('/api/admin/security-log?' + logQuery());
      view.querySelector('#log-rows').innerHTML = rows.map(r => `<tr><td class="nowrap">${dateFmt(r.at)}</td><td class="log-event"><span class="badge ${r.failed ? 'red' : 'gray'}">${esc(r.label)}</span>${r.details ? `<div class="log-detail">${esc(r.details)}</div>` : ''}</td>
        <td>${esc(r.actor || '—')}</td><td>${esc(r.target || '—')}</td><td class="nowrap">${esc(r.ip || '—')}</td></tr>`).join('') || '<tr><td colspan="5" class="empty">Sin eventos con estos filtros.</td></tr>';
    } catch (err) { view.querySelector('#log-rows').innerHTML = `<tr><td colspan="5" class="empty">${esc(err.message)}</td></tr>`; }
  }

  // ------------------------------------------------------------ arranque
  document.addEventListener('DOMContentLoaded', () => {
    $('forgot-link')?.addEventListener('click', forgot);
    $('user-chip')?.addEventListener('click', () => account().catch(err => C().toast(err.message, true)));
  });
  window.CaneITAccess = {mfa, restricted, resetLink, renderUsers, renderLog, account, badge, modal};
})();
