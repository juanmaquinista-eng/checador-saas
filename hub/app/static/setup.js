/* CANE-IT · Asistente de configuración inicial (0.6.0) */
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const toast = (m, err=false) => { const el = $('toast'); el.textContent = m; el.className = 'toast show' + (err ? ' error' : ''); setTimeout(() => el.className = 'toast', 4200); };
  const STEPS = ['admin','twofa','company','biostar','remote','backups','license','done'];
  const st = { token: sessionStorage.getItem('attendance_token'), status: null, step: 'admin', biostarSaved: false, done: {} };

  // 0.9.1: sensitive steps (BioStar X, address, license) ask once more for password + two-step code (valid 5 min).
  let confirmToken = null, confirmUntil = 0;
  function askConfirmation(message) {
    return new Promise(resolve => {
      const holder = document.createElement('div');
      holder.className = 'confirm-overlay';
      holder.innerHTML = `<div class="confirm-box" role="dialog" aria-modal="true" aria-labelledby="cf-title"><h3 id="cf-title">Confirma que eres tú</h3><p>${esc(message)}</p>
        <form id="cf-form"><label>Tu contraseña<input name="current_password" type="password" autocomplete="current-password" required></label>
        <label>Código de tu app de verificación<input name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="9" placeholder="Si ya activaste la verificación en dos pasos"></label>
        <p class="cf-error" role="alert"></p><div class="cf-actions"><button type="button" class="btn btn-secondary" data-cancel>Cancelar</button><button type="submit" class="btn btn-primary">Confirmar</button></div></form></div>`;
      document.body.appendChild(holder);
      const close = v => { holder.remove(); resolve(v); };
      holder.querySelector('[data-cancel]').addEventListener('click', () => close(null));
      holder.querySelector('input').focus();
      holder.querySelector('#cf-form').addEventListener('submit', async e => {
        e.preventDefault(); const f = e.target;
        const r = await fetch('/api/account/confirm', {method: 'POST', headers: {'Authorization': `Bearer ${st.token}`, 'Content-Type': 'application/json'},
          body: JSON.stringify({current_password: f.current_password.value, code: f.code.value.trim() || null})}).catch(() => null);
        const b = r ? await r.json().catch(() => ({})) : {};
        if (!r || !r.ok) { holder.querySelector('.cf-error').textContent = (typeof b.detail === 'string' && b.detail) || 'No se pudo confirmar.'; return; }
        close(b);
      });
    });
  }

  async function api(path, options = {}, retried = false) {
    const headers = new Headers(options.headers || {});
    if (st.token) headers.set('Authorization', `Bearer ${st.token}`);
    if (confirmToken && Date.now() < confirmUntil) headers.set('X-CANEIT-Confirm', confirmToken);
    if (options.body && !(options.body instanceof FormData)) headers.set('Content-Type', 'application/json');
    const r0 = await fetch(path, {...options, headers});
    if (r0.status === 428 && !retried) {
      const d = (await r0.json().catch(() => ({}))).detail;
      const ok = await askConfirmation(typeof d === 'string' ? d : 'Confirma tu identidad para continuar.');
      if (!ok) throw new Error('Acción cancelada.');
      confirmToken = ok.confirm_token; confirmUntil = Date.now() + (ok.expires_in - 15) * 1000;
      return api(path, options, true);
    }
    const r = r0;
    const ct = r.headers.get('content-type') || '';
    const body = ct.includes('application/json') ? await r.json() : await r.text();
    if (!r.ok) throw new Error((body && body.detail) || `Error HTTP ${r.status}`);
    return body;
  }

  function go(step) {
    st.step = step;
    const index = STEPS.indexOf(step);
    document.querySelectorAll('#setup-steps li').forEach((li, i) => { li.classList.toggle('current', i === index); li.classList.toggle('done', i < index); });
    ({admin: stepAdmin, twofa: stepTwofa, company: stepCompany, biostar: stepBiostar, remote: stepRemote, backups: stepBackups, license: stepLicense, done: stepDone})[step]();
    window.scrollTo(0, 0);
  }
  const card = () => $('setup-card');
  const nav = (backStep, nextLabel = 'Continuar', skip = null) => `<div class="setup-nav"><div>${backStep ? `<button type="button" class="link-btn" data-back="${backStep}">← Atrás</button>` : ''}</div><div class="right">${skip ? `<button type="button" class="btn btn-secondary" data-skip="${skip}">Omitir por ahora</button>` : ''}<button type="submit" class="btn btn-primary">${nextLabel}</button></div></div>`;
  function bindNav(form) {
    form.querySelector('[data-back]')?.addEventListener('click', e => go(e.target.dataset.back));
    form.querySelector('[data-skip]')?.addEventListener('click', e => go(e.target.dataset.skip));
  }
  async function busy(btn, label, fn) { const old = btn.textContent; btn.disabled = true; btn.textContent = label; try { return await fn(); } finally { btn.disabled = false; btn.textContent = old; } }

  // ------------------------------------------------------------ 1. Administrador
  const RULES = [['len','8 caracteres o más', p => p.length >= 8], ['upper','Una mayúscula', p => /[A-ZÁÉÍÓÚÑ]/.test(p)], ['digit','Un número', p => /\d/.test(p)], ['special','Un carácter especial', p => /[^\p{L}\p{N}\s]/u.test(p)]];
  function stepAdmin() {
    if (st.status.admin_exists) return stepLogin();
    if (!st.status.local_request) {
      card().innerHTML = `<div class="eyebrow">PASO 1 DE 8</div><h2>Abre este asistente en el servidor</h2><p>Por seguridad, la cuenta del administrador solo se crea desde el propio servidor donde instalaste CANE-IT. Entra a ese equipo y abre:</p><ul class="url-list"><li><a href="https://localhost:${st.status.https_port}/setup">https://localhost:${st.status.https_port}/setup</a></li></ul><p>También puedes usar el icono de CANE-IT junto al reloj de Windows → «Abrir panel de administración».</p>`;
      return;
    }
    card().innerHTML = `<form id="f"><div class="eyebrow">PASO 1 DE 8</div><h2>Crea la cuenta del administrador</h2><p>Con esta cuenta entrarás al panel. Por seguridad no se permiten usuarios como «admin» o «root» ni contraseñas que aparezcan en listas de contraseñas filtradas. En el siguiente paso activarás la verificación en dos pasos.</p>
      <div class="form-grid"><div class="field"><label>Nombre completo</label><input name="full_name" required minlength="3" maxlength="160" autocomplete="name" placeholder="Ej. Juan Pérez"></div>
      <div class="field"><label>Usuario</label><input name="username" required minlength="3" maxlength="80" pattern="[A-Za-z0-9_.\\-]+" autocomplete="username" placeholder="Ej. jperez"><small class="field-error" id="user-problems"></small></div>
      <div class="field"><label>Contraseña</label><input name="password" id="pw" type="password" required autocomplete="new-password"><ul class="pw-rules" id="pw-rules">${RULES.map(r => `<li data-rule="${r[0]}">${r[1]}</li>`).join('')}<li data-rule="common">No es común ni filtrada</li></ul><small class="field-error" id="pw-problems"></small></div>
      <div class="field"><label>Confirmar contraseña</label><input name="confirm" type="password" required autocomplete="new-password"></div></div>${nav(null, 'Crear administrador')}
      <p class="restore-link">¿Vienes de otro servidor o reinstalas después de una falla? <button type="button" class="link-btn" id="to-restore">Restaurar un respaldo completo</button></p></form>`;
    $('to-restore').addEventListener('click', stepRestore);
    const f = $('f');
    $('pw').addEventListener('input', e => RULES.forEach(r => document.querySelector(`[data-rule=${r[0]}]`).classList.toggle('ok', r[2](e.target.value))));
    let timer = null, problems = {username: [], password: []};
    const check = () => { clearTimeout(timer); timer = setTimeout(async () => {
      try {
        problems = await api('/api/setup/check-credentials', {method: 'POST', body: JSON.stringify({username: f.username.value.trim(), full_name: f.full_name.value.trim(), password: f.password.value})});
        $('user-problems').textContent = problems.username.join(' ');
        $('pw-problems').textContent = problems.password.join(' ');
        document.querySelector('[data-rule=common]').classList.toggle('ok', !!f.password.value && !problems.password.length);
      } catch { /* sin revisión en vivo; el servidor valida al crear */ }
    }, 350); };
    ['username', 'full_name', 'password'].forEach(n => f[n].addEventListener('input', check));
    f.addEventListener('submit', async e => {
      e.preventDefault();
      if (f.password.value !== f.confirm.value) { toast('Las contraseñas no coinciden.', true); return; }
      if (!RULES.every(r => r[2](f.password.value))) { toast('La contraseña no cumple los requisitos.', true); return; }
      await busy(f.querySelector('[type=submit]'), 'Creando…', async () => {
        try {
          const r = await api('/api/setup/admin', {method: 'POST', body: JSON.stringify({full_name: f.full_name.value.trim(), username: f.username.value.trim(), password: f.password.value})});
          st.token = r.access_token; st.pw = f.password.value; sessionStorage.setItem('attendance_token', st.token); st.status.admin_exists = true; go('twofa');
        } catch (err) { toast(err.message, true); }
      });
    });
  }
  function stepLogin() {
    if (st.token) { api('/api/auth/me').then(u => u.role !== 'admin' ? (st.token = null, stepLogin()) : go(u.session_scope === 'enroll' ? 'twofa' : 'company')).catch(() => { st.token = null; sessionStorage.removeItem('attendance_token'); stepLogin(); }); return; }
    card().innerHTML = `<form id="f"><div class="eyebrow">CONTINUAR CONFIGURACIÓN</div><h2>Inicia sesión como administrador</h2><p>El administrador ya existe. Entra para terminar la configuración.</p>
      <div class="form-grid"><div class="field"><label>Usuario</label><input name="username" required autocomplete="username"></div><div class="field"><label>Contraseña</label><input name="password" type="password" required autocomplete="current-password"></div></div>${nav(null, 'Entrar')}</form>`;
    const f = $('f');
    f.addEventListener('submit', async e => { e.preventDefault(); try {
        let r = await api('/api/auth/login', {method: 'POST', body: JSON.stringify({username: f.username.value.trim(), password: f.password.value})});
        if (r.mfa_required) { const code = await askCode(); r = await api('/api/auth/login/mfa', {method: 'POST', body: JSON.stringify({mfa_token: r.mfa_token, code})}); }
        if (r.user.role !== 'admin') throw new Error('Se requiere una cuenta de administrador.');
        st.token = r.access_token; st.pw = f.password.value; sessionStorage.setItem('attendance_token', st.token); go(r.session_scope === 'enroll' ? 'twofa' : 'company');
      } catch (err) { toast(err.message, true); } });
  }
  function askCode() {
    return new Promise((resolve, reject) => {
      card().innerHTML = `<form id="fc"><div class="eyebrow">CONTINUAR CONFIGURACIÓN</div><h2>Código de verificación</h2><p>Escribe el código de 6 dígitos de tu app de verificación o un código de recuperación.</p>
        <div class="form-grid"><div class="field"><label>Código</label><input name="code" inputmode="numeric" autocomplete="one-time-code" required maxlength="9"></div></div>${nav(null, 'Verificar')}</form>`;
      const fc = $('fc'); fc.code.focus();
      fc.addEventListener('submit', e => { e.preventDefault(); resolve(fc.code.value.trim()); });
    });
  }

  // ------------------------------------------------------------ Restaurar en un servidor nuevo (0.7.2)
  function stepRestore() {
    card().innerHTML = `<form id="f"><div class="eyebrow">RESTAURAR</div><h2>Restaurar un respaldo completo</h2>
      <p>Usa el archivo <b>.caneitbk</b> que se genera en «Salud y respaldos» (o el respaldo diario completo) y su contraseña. Se restauran empleados, checadas, usuarios, roles, verificación en dos pasos, conexión con BioStar X, certificado y configuración.</p>
      <div class="form-grid"><div class="field full"><label>Archivo de respaldo</label><input name="file" type="file" accept=".caneitbk" required></div>
      <div class="field"><label>Contraseña del respaldo</label><input name="password" type="password" required autocomplete="off"></div></div>
      <div id="restore-out"></div>
      <div class="setup-nav"><div><button type="button" class="link-btn" id="back-admin">← Crear un administrador nuevo</button></div><div class="right"><button type="submit" class="btn btn-primary">Verificar y restaurar</button></div></div></form>`;
    const f = $('f');
    $('back-admin').addEventListener('click', () => go('admin'));
    f.addEventListener('submit', async e => {
      e.preventDefault();
      await busy(f.querySelector('[type=submit]'), 'Verificando…', async () => {
        try {
          const form = new FormData(); form.append('file', f.file.files[0]); form.append('password', f.password.value);
          const r = await api('/api/setup/restore', {method: 'POST', body: form});
          const b = r.backup;
          $('restore-out').innerHTML = `<div class="result-box ok">Respaldo del ${esc(new Date(b.created_at).toLocaleString('es-MX'))} · servidor ${esc(b.host)} · versión ${esc(b.app_version)} · ${esc(b.files)} archivos verificados.<br>${esc(r.message)}</div>`;
          if (r.started) waitRestored();
        } catch (err) { toast(err.message, true); }
      });
    });
  }
  function waitRestored() {
    let tries = 0;
    const tick = async () => {
      tries++;
      try {
        const s = await fetch('/api/setup/status').then(r => r.ok ? r.json() : null);
        if (s && s.admin_exists) { $('restore-out').insertAdjacentHTML('beforeend', '<div class="result-box ok">Listo. Inicia sesión con tu usuario de siempre.</div>'); setTimeout(() => { location.href = '/'; }, 2000); return; }
        const last = await fetch('/api/setup/restore/status').then(r => r.ok ? r.json() : null).catch(() => null);
        if (last && last.ok === false) { $('restore-out').insertAdjacentHTML('beforeend', `<div class="result-box fail">La restauración falló: ${esc(last.error)}</div>`); return; }
      } catch { /* the service is restarting */ }
      if (tries < 60) setTimeout(tick, 3000);
      else $('restore-out').insertAdjacentHTML('beforeend', '<div class="result-box fail">CANE-IT no respondió. Revisa el Administrador de servicios.</div>');
    };
    setTimeout(tick, 4000);
  }

  // ------------------------------------------------------------ 2. Verificación en dos pasos (0.7.1)
  const APP_HELP = 'Instala en tu teléfono <b>Google Authenticator</b> o <b>Microsoft Authenticator</b> (gratis, en Play Store o App Store).';
  async function stepTwofa() {
    const me = await api('/api/auth/me');
    if (me.totp_enabled) { go('company'); return; }
    if (!st.pw) {
      card().innerHTML = `<form id="f"><div class="eyebrow">PASO 2 DE 8</div><h2>Verificación en dos pasos</h2><p>Confirma tu contraseña para generar el código QR.</p>
        <div class="form-grid"><div class="field"><label>Contraseña</label><input name="password" type="password" required autocomplete="current-password"></div></div>${nav(null, 'Continuar')}</form>`;
      $('f').addEventListener('submit', e => { e.preventDefault(); st.pw = $('f').password.value; stepTwofa(); });
      return;
    }
    let s;
    try { s = await api('/api/account/2fa/setup', {method: 'POST', body: JSON.stringify({current_password: st.pw})}); }
    catch (err) { st.pw = null; toast(err.message, true); return stepTwofa(); }
    card().innerHTML = `<form id="f"><div class="eyebrow">PASO 2 DE 8</div><h2>Activa la verificación en dos pasos</h2>
      <p>Es obligatoria para el administrador: además de la contraseña, al entrar se pedirá un código que cambia cada 30 segundos. ${APP_HELP}</p>
      <div class="twofa-grid"><div class="qr-box">${s.qr_svg}</div>
        <div><ol class="steps-list"><li>Abre la app y elige <b>Agregar cuenta → Escanear código QR</b>.</li><li>Escanea el código.</li><li>Escribe el código de 6 dígitos que aparece.</li></ol>
        <p class="hint">¿No puedes escanear? Escribe esta clave: <code class="secret-key">${esc(s.secret.replace(/(.{4})/g, '$1 ').trim())}</code></p>
        <div class="field"><label>Código de 6 dígitos</label><input name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="7" required placeholder="000000"></div></div></div>
      ${nav(null, 'Activar')}</form>`;
    const f = $('f'); f.code.focus();
    f.addEventListener('submit', async e => {
      e.preventDefault();
      await busy(f.querySelector('[type=submit]'), 'Verificando…', async () => {
        try { const r = await api('/api/account/2fa/enable', {method: 'POST', body: JSON.stringify({code: f.code.value.trim()})}); st.token = r.access_token; sessionStorage.setItem('attendance_token', st.token); st.pw = null; showCodes(r.recovery_codes, me.username); }
        catch (err) { toast(err.message, true); f.code.value = ''; f.code.focus(); }
      });
    });
  }
  function showCodes(codes, username) {
    const text = `CANE-IT Attendance Hub · Códigos de recuperación\nCuenta: ${username}\nGenerados: ${new Date().toLocaleString('es-MX')}\n\nCada código sirve una sola vez.\n\n${codes.join('\n')}\n`;
    card().innerHTML = `<form id="f"><div class="eyebrow">PASO 2 DE 8</div><h2>Guarda tus códigos de recuperación</h2>
      <div class="result-box ok">Verificación en dos pasos activada.</div>
      <p>Si pierdes el teléfono, cada uno de estos códigos te deja entrar o restablecer la contraseña <b>una sola vez</b>. Descárgalos o imprímelos y guárdalos fuera de esta computadora. No se volverán a mostrar.</p>
      <div class="codes-grid">${codes.map(c => `<code>${esc(c)}</code>`).join('')}</div>
      <div class="form-actions start"><button class="btn btn-secondary" type="button" id="dl">Descargar .txt</button><button class="btn btn-secondary" type="button" id="pr">Imprimir</button></div>
      <label class="check-line spaced"><input type="checkbox" id="saved"> Ya guardé mis códigos de recuperación</label>
      ${nav(null, 'Continuar')}</form>`;
    const f = $('f'), submit = f.querySelector('[type=submit]'); submit.disabled = true;
    $('saved').addEventListener('change', e => { submit.disabled = !e.target.checked; });
    $('dl').addEventListener('click', () => { const a = Object.assign(document.createElement('a'), {href: URL.createObjectURL(new Blob([text], {type: 'text/plain'})), download: 'codigos-recuperacion-cane-it.txt'}); document.body.appendChild(a); a.click(); a.remove(); });
    $('pr').addEventListener('click', () => { const w = window.open('', '_blank'); if (w) { w.document.write(`<pre style="font:16px monospace">${esc(text)}</pre>`); w.print(); } });
    f.addEventListener('submit', e => { e.preventDefault(); go('company'); });
  }

  // ------------------------------------------------------------ 2. Empresa
  async function stepCompany() {
    const b = await api('/api/branding');
    card().innerHTML = `<form id="f"><div class="eyebrow">PASO 3 DE 8</div><h2>Datos de la empresa</h2><p>Se muestran en el inicio de sesión, el menú y los reportes. Puedes cambiarlos después.</p>
      <div class="form-grid"><div class="field"><label>Nombre de la empresa</label><input name="company_name" required maxlength="120" value="${esc(b.company_name)}" placeholder="Ej. Industrias del Norte"></div>
      <div class="field"><label>Leyenda</label><input name="tagline" maxlength="120" value="${esc(b.tagline)}"></div>
      <div class="field"><label>Color principal</label><input name="primary_color" type="color" value="${esc(b.primary_color)}"></div>
      <div class="field"><label>Logotipo (PNG o JPG, opcional)</label><input type="file" name="logo" accept="image/png,image/jpeg"></div></div>${nav('admin')}</form>`;
    const f = $('f'); bindNav(f);
    f.querySelector('[data-back]')?.remove();
    f.addEventListener('submit', async e => {
      e.preventDefault();
      await busy(f.querySelector('[type=submit]'), 'Guardando…', async () => {
        try {
          if (f.logo.files[0]) { const fd = new FormData(); fd.append('file', f.logo.files[0]); await api('/api/admin/branding/logo', {method: 'POST', body: fd}); }
          await api('/api/admin/branding', {method: 'PUT', body: JSON.stringify({company_name: f.company_name.value.trim(), tagline: f.tagline.value.trim(), primary_color: f.primary_color.value})});
          go('biostar');
        } catch (err) { toast(err.message, true); }
      });
    });
  }

  // 0.7.3: review BioStar X's own certificate and trust exactly that one (verification stays on).
  async function certReview(baseUrl, box, retest) {
    let c;
    try { c = await api('/api/admin/integrations/biostar/certificate', {method: 'POST', body: JSON.stringify({base_url: baseUrl})}); }
    catch (err) { box.innerHTML = `<div class="result-box fail">${esc(err.message)}</div>`; return; }
    const until = new Date(c.valid_until).toLocaleDateString('es-MX', {day: 'numeric', month: 'long', year: 'numeric'});
    box.innerHTML = `<div class="result-box cert-box"><b>Certificado que presenta BioStar X en ${esc(c.host)}:${esc(c.port)}</b>
      <dl class="cert-dl"><dt>Emitido para</dt><dd>${esc(c.subject)}</dd><dt>Emitido por</dt><dd>${esc(c.issuer)}${c.self_signed ? ' <span class="badge amber">Autofirmado</span>' : ''}</dd>
      <dt>Vigente hasta</dt><dd>${esc(until)}${c.expired ? ' <span class="badge red">Vencido</span>' : ''}</dd>
      <dt>Huella SHA-256</dt><dd><code class="fingerprint">${esc(c.sha256)}</code></dd></dl>
      <p class="hint">Es normal que BioStar X use un certificado propio. Al confiar, CANE-IT acepta <b>solo este certificado</b>: si cambia, la conexión se detiene hasta que alguien lo revise. Para confirmarlo, ábrelo en el navegador desde BioStar X (candado → certificado) y compara la huella.</p>
      ${c.expired ? '<p class="hint"><b>Este certificado está vencido.</b> Puedes confiar en él para no detener la operación, pero conviene renovarlo en BioStar X y volver a aprobarlo.</p>' : ''}<div class="cert-actions"><button type="button" class="btn btn-primary btn-small" id="cert-trust">Confiar en este certificado</button></div></div>`;
    $('cert-trust')?.addEventListener('click', ev => busy(ev.target, 'Guardando…', async () => {
      try { await api('/api/admin/integrations/biostar/certificate/trust', {method: 'POST', body: JSON.stringify({base_url: baseUrl, sha256: c.sha256})}); await retest(); }
      catch (err) { box.innerHTML = `<div class="result-box fail">${esc(err.message)}</div>`; }
    }));
  }

  // ------------------------------------------------------------ 3. BioStar X
  async function stepBiostar() {
    const s = await api('/api/admin/integrations/biostar/status').catch(() => ({}));
    card().innerHTML = `<form id="f"><div class="eyebrow">PASO 4 DE 8</div><h2>Conexión con BioStar X</h2><p>Los empleados se leen de BioStar X: nunca se capturan dos veces. Usa una cuenta de servicio de BioStar X con permiso para consultar usuarios y eventos.</p>
      <div class="form-grid"><div class="field full"><label>Dirección del servidor BioStar X</label><input name="base_url" required placeholder="https://192.168.1.50" value="${esc(s.base_url || '')}"></div>
      <div class="field"><label>Usuario de servicio</label><input name="username" required autocomplete="off" value="${esc(s.username || '')}"></div>
      <div class="field"><label>Contraseña</label><input name="password" type="password" autocomplete="new-password" placeholder="${s.password_configured ? '•••••• (guardada)' : ''}"></div>
      <div class="field"><label>ID del grupo de usuarios a sincronizar</label><input name="user_group_id" value="${esc(s.employee_user_group_id || '1')}"><small class="hint">1 = todos los usuarios.</small></div>
      ${s.tls_pinned ? `<p class="hint full">Certificado de BioStar X aprobado · huella <code>${esc(s.tls_pinned.sha256.slice(0, 23))}…</code></p>` : ''}</div>
      <div id="bs-result"></div>
      <div class="setup-nav"><div><button type="button" class="link-btn" data-back="company">← Atrás</button></div><div class="right"><button type="button" class="btn btn-secondary" data-skip="remote">Omitir por ahora</button><button type="button" class="btn btn-secondary" id="bs-test">Probar conexión</button><button type="submit" class="btn btn-primary">Guardar y continuar</button></div></div></form>`;
    const f = $('f'); bindNav(f);
    const payload = () => ({base_url: f.base_url.value.trim(), username: f.username.value.trim(), password: f.password.value || null, verify_tls: true, user_group_id: f.user_group_id.value.trim() || '1', user_sync_enabled: true, user_sync_interval_minutes: 15, sync_enabled: false});
    const show = (ok, html) => $('bs-result').innerHTML = `<div class="result-box ${ok ? 'ok' : 'fail'}">${html}</div>`;
    const test = async () => {
      try { const r = await api('/api/admin/integrations/biostar/test', {method: 'POST', body: JSON.stringify(payload())}); show(true, `<b>Conexión correcta.</b> ${esc(r.message || '')}`); }
      catch (err) {
        const cert = /certificado/i.test(err.message);
        show(false, `<b>No se pudo conectar.</b> ${esc(err.message)}${cert ? '<div class="cert-actions"><button type="button" class="btn btn-secondary btn-small" id="cert-view">Ver certificado</button></div>' : ''}`);
        if (cert) $('cert-view').addEventListener('click', ev => busy(ev.target, 'Leyendo…', () => certReview(f.base_url.value.trim(), $('bs-result'), test)));
      }
    };
    $('bs-test').addEventListener('click', e => busy(e.target, 'Probando…', test));
    f.addEventListener('submit', async e => {
      e.preventDefault();
      await busy(f.querySelector('[type=submit]'), 'Guardando…', async () => {
        try { await api('/api/admin/integrations/biostar/config', {method: 'PUT', body: JSON.stringify(payload())}); st.biostarSaved = true; go('remote'); }
        catch (err) { show(false, esc(err.message)); }
      });
    });
  }

  // ------------------------------------------------------------ 4. Acceso remoto
  async function stepRemote() {
    const [t, m] = await Promise.all([api('/api/admin/system/tunnel').catch(() => ({})), api('/api/admin/system/mobile-address').catch(() => ({}))]);
    card().innerHTML = `<form id="f"><div class="eyebrow">PASO 5 DE 8</div><h2>¿Cómo llegarán los celulares?</h2>
      <p><b>Dentro de la red de la empresa</b> (Wi-Fi) ya funciona, en:</p><ul class="url-list">${st.status.addresses.filter(a => !a.includes('localhost')).map(a => `<li><a href="${esc(a)}" target="_blank" rel="noopener">${esc(a)}</a></li>`).join('') || '<li>—</li>'}</ul>
      <p><b>Desde cualquier lugar con datos móviles</b>, conecta un Cloudflare Tunnel: no se abren puertos en el router. En Cloudflare entra a <b>Zero Trust → Networks → Tunnels → Create a tunnel</b>, copia el token y pégalo aquí. Después, en «Public Hostname», apunta tu dominio a <code>${esc(t.origin_url || 'http://localhost:8780')}</code>.</p>
      <div class="form-grid"><div class="field full"><label>Token del túnel (opcional) ${t.token_configured ? '<span class="badge green">Configurado</span>' : ''}</label><input name="token" type="password" autocomplete="off" placeholder="eyJhIjoi…"></div>
        <div class="field full"><label>Dirección para la app (va dentro del código QR de cada empleado)</label><input name="public_url" autocomplete="off" value="${esc(m.public_url || '')}" placeholder="https://asistencia.empresa.com"><small class="hint">Con Cloudflare, el dominio que pusiste en «Public Hostname». Sin túnel, la IP o dominio público con su puerto, o la IP del servidor en la red local. Puedes dejarlo para después en Sistema → Red y acceso remoto.</small></div>
        <div class="field full"><label>¿Cómo llegarán?</label><select name="mode"><option value="tunnel" ${m.mode !== 'direct' && m.mode !== 'lan' ? 'selected' : ''}>Cloudflare Tunnel (recomendado)</option><option value="direct" ${m.mode === 'direct' ? 'selected' : ''}>IP pública o DNS dinámico con puerto abierto (no recomendado)</option><option value="lan" ${m.mode === 'lan' ? 'selected' : ''}>Solo red local</option></select></div>
        <label class="check-line full"><input type="checkbox" name="app_only" ${m.app_only || !m.public_url ? 'checked' : ''}> Por internet, responder solo a la app (recomendado: el panel queda solo en la red local)</label></div>
      <div id="cf-result"></div>${nav('biostar', 'Continuar', 'backups')}</form>`;
    const f = $('f'); bindNav(f);
    f.addEventListener('submit', async e => {
      e.preventDefault();
      const token = f.token.value.trim();
      const publicUrl = f.public_url.value.trim();
      await busy(f.querySelector('[type=submit]'), token ? 'Instalando túnel…' : 'Guardando…', async () => {
        try {
          await api('/api/admin/system/settings/mobile', {method: 'PUT', body: JSON.stringify({mobile_public_url: publicUrl, mobile_connection_mode: f.mode.value, mobile_tunnel_app_only: f.app_only.checked})});
          if (token) { const r = await api('/api/admin/system/tunnel', {method: 'PUT', body: JSON.stringify({token})}); st.done.tunnel = true; toast(r.installed ? 'Túnel instalado.' : (r.message || 'Token guardado.')); }
          go('backups');
        }
        catch (err) { $('cf-result').innerHTML = `<div class="result-box fail">${esc(err.message)}</div>`; }
      });
    });
  }

  // ------------------------------------------------------------ 0.9.1 · Respaldos (obligatorio)
  async function stepBackups() {
    const cfg = await api('/api/admin/system/settings').catch(() => ({}));
    const b = cfg.backups || {};
    const pwSet = b.backup_password && b.backup_password.configured;
    card().innerHTML = `<form id="f"><div class="eyebrow">PASO 6 DE 8</div><h2>Respaldos cifrados</h2>
      <p>Cada noche CANE-IT crea un <b>respaldo completo cifrado</b> (base de datos, llaves, certificado y configuración). Sin esa contraseña nadie puede abrirlo, ni siquiera CANE-IT: guárdala en un lugar seguro, fuera de este servidor.</p>
      <div class="form-grid"><div class="field full"><label>Contraseña de los respaldos ${pwSet ? '<span class="badge green">Configurada</span>' : ''}</label><input name="password" type="password" autocomplete="new-password" minlength="12" ${pwSet ? 'placeholder="Déjala vacía para conservar la actual"' : 'required'}><small class="hint">Mínimo 12 caracteres.</small></div>
        <div class="field full"><label>Confirmar contraseña</label><input name="confirm" type="password" autocomplete="new-password" minlength="12" ${pwSet ? '' : 'required'}></div>
        <div class="field full"><label>Carpeta de copia fuera de este disco (recomendado)</label><input name="copy_dir" autocomplete="off" value="${esc(b.backup_copy_dir || '')}" placeholder="\\\\NAS\\CANE-IT o E:\\Respaldos"><small class="hint">Otro disco, una unidad de red o una carpeta sincronizada con la nube. Si el servidor se daña o sufre un ataque, de ahí se recupera todo.</small></div></div>
      <div id="bk-result"></div>${nav('remote', 'Continuar')}</form>`;
    const f = $('f'); bindNav(f);
    f.addEventListener('submit', async e => {
      e.preventDefault();
      const password = f.password.value;
      if (password && password !== f.confirm.value) { $('bk-result').innerHTML = '<div class="result-box fail">Las contraseñas no coinciden.</div>'; return; }
      const body = {backup_copy_dir: f.copy_dir.value.trim()};
      if (password) body.backup_password = password;
      await busy(f.querySelector('[type=submit]'), 'Guardando…', async () => {
        try { await api('/api/admin/system/settings/backups', {method: 'PUT', body: JSON.stringify(body)}); go('license'); }
        catch (err) { $('bk-result').innerHTML = `<div class="result-box fail">${esc(err.message)}</div>`; }
      });
    });
  }

  // ------------------------------------------------------------ 5. Licencia
  async function stepLicense() {
    const lic = await api('/api/admin/license');
    card().innerHTML = `<form id="f"><div class="eyebrow">PASO 7 DE 8</div><h2>Licencia</h2><p>La licencia de CANE-IT es vitalicia y se entrega como archivo, atado a este servidor. Sin licencia funciona en modo demostración con ${esc(lic.seats_allowed)} empleados.</p>
      <label class="mini-label">ID de este equipo (calculado del hardware)</label>
      <div class="copy-row"><code id="inst-id" class="hw-id">${esc(lic.installation_id)}</code><button type="button" class="btn btn-secondary" id="copy-id">Copiar</button></div>
      <div class="lic-choice"><button type="button" class="btn btn-secondary" id="req-new">Generar código para licencia nueva</button><button type="button" class="link-btn" id="req-rec">¿Ya tenías licencia? Recuperarla en este equipo</button></div>
      <div id="rec-box" class="hidden"><div class="form-grid"><div class="field"><label>Archivo de tu licencia anterior (.caneitlic)</label><input type="file" name="old" accept=".caneitlic,.txt"></div><div class="field"><label>O su número de licencia</label><input name="old_id" maxlength="40" placeholder="CIT-2026-…"></div>
        <div class="field full"><label>Código de baja del equipo anterior (opcional)</label><textarea name="release" rows="2" placeholder="CANEIT-BAJA-1…"></textarea></div></div><button type="button" class="btn btn-secondary" id="req-rec-go">Generar código de recuperación</button></div>
      <div id="req-out"></div>
      <div class="form-grid" style="margin-top:14px"><div class="field"><label>Archivo de licencia recibido (.caneitlic)</label><input type="file" name="file" accept=".caneitlic,.txt"></div><div class="field"><label>O pega el texto (CANEIT-LIC-2…)</label><textarea name="license_text" rows="2" placeholder="Opcional: puedes instalarla después en «Licencia y teléfonos»."></textarea></div></div>
      ${nav('backups', 'Continuar', 'done')}</form>`;
    const f = $('f'); bindNav(f);
    const fileText = input => input.files && input.files[0] ? input.files[0].text() : Promise.resolve('');
    $('copy-id').addEventListener('click', async () => { try { await navigator.clipboard.writeText(lic.installation_id); toast('ID copiado.'); } catch { toast('Selecciona y copia el ID.', true); } });
    const show = r => {
      $('req-out').innerHTML = `<div class="result-box"><b>${esc(r.reason_label)}.</b> Envía este código a CANE-IT; te responderán con el archivo de licencia.<textarea readonly rows="3" class="req-code">${esc(r.code)}</textarea>
        <div class="right-actions"><button type="button" class="btn btn-secondary btn-small" id="req-copy">Copiar código</button><button type="button" class="btn btn-secondary btn-small" id="req-save">Descargar .txt</button></div></div>`;
      $('req-copy').addEventListener('click', () => navigator.clipboard.writeText(r.code).then(() => toast('Código copiado.')).catch(() => toast('Selecciona y copia el código.', true)));
      $('req-save').addEventListener('click', () => { const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([r.code + '\r\n'], {type: 'text/plain'})); a.download = r.filename; document.body.appendChild(a); a.click(); a.remove(); });
    };
    const request = async body => { try { show(await api('/api/admin/license/request', {method: 'POST', body: JSON.stringify(body)})); } catch (err) { toast(err.message, true); } };
    $('req-new').addEventListener('click', e => busy(e.target, 'Generando…', () => request({reason: 'alta'})));
    $('req-rec').addEventListener('click', () => $('rec-box').classList.toggle('hidden'));
    $('req-rec-go').addEventListener('click', e => busy(e.target, 'Generando…', async () => request({reason: 'recuperar', previous_license_text: (await fileText(f.old)) || null, previous_license_id: f.old_id.value.trim() || null, release_code: f.release.value.trim() || null})));
    f.addEventListener('submit', async e => {
      e.preventDefault();
      const text = ((await fileText(f.file)) || f.license_text.value).trim();
      if (!text) { go('done'); return; }
      try { const r = await api('/api/admin/license', {method: 'PUT', body: JSON.stringify({license_text: text})}); toast(r.message); go('done'); } catch (err) { toast(err.message, true); }
    });
  }

  // ------------------------------------------------------------ 6. Listo
  async function stepDone() {
    const [lic, bs] = await Promise.all([api('/api/admin/license'), api('/api/admin/integrations/biostar/status').catch(() => ({}))]);
    const configured = !!(bs.base_url && bs.username && bs.password_configured);
    card().innerHTML = `<div class="eyebrow">PASO 8 DE 8</div><h2>Todo listo</h2><p>Revisa el resumen. Todo se puede cambiar después en <b>Servicios y configuración</b>.</p>
      <dl class="summary"><dt>BioStar X</dt><dd>${configured ? esc(bs.base_url) : 'Pendiente de configurar'}</dd><dt>Licencia</dt><dd>${esc(lic.message)}</dd><dt>Panel</dt><dd>${st.status.addresses.map(a => esc(a)).join('<br>')}</dd></dl>
      ${configured ? '<div id="sync-box" class="result-box">Sincronizando empleados desde BioStar X…</div>' : ''}
      <div class="setup-nav"><div><button type="button" class="link-btn" id="back">← Atrás</button></div><div class="right"><button class="btn btn-primary" id="finish">Entrar al panel</button></div></div>`;
    $('back').addEventListener('click', () => go('license'));
    if (configured) {
      api('/api/admin/biostar/sync', {method: 'POST'})
        .then(r => $('sync-box').outerHTML = `<div class="result-box ok"><b>Empleados sincronizados:</b> ${esc(r.total)} leídos de BioStar X (${esc(r.created)} nuevos).</div>`)
        .catch(err => $('sync-box').outerHTML = `<div class="result-box fail">No se pudo sincronizar ahora: ${esc(err.message)}. Se reintentará automáticamente cada 15 minutos.</div>`);
    }
    $('finish').addEventListener('click', async e => busy(e.target, 'Terminando…', async () => {
      try { await api('/api/setup/complete', {method: 'POST'}); location.href = '/'; } catch (err) { toast(err.message, true); }
    }));
  }

  async function start() {
    try {
      st.status = await api('/api/setup/status');
      $('setup-version').textContent = `Versión ${st.status.version}`;
      if (st.status.completed) { location.href = '/'; return; }
      go('admin');
    } catch (err) { card().innerHTML = `<div class="empty">No se pudo cargar el asistente: ${esc(err.message)}</div>`; }
  }
  start();
})();
