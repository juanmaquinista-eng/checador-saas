/* CANE-IT · Empresas (1.0.0, SaaS). Only the platform administrator sees this view. Uses window.CaneIT from app.js. */
(() => {
  const C = () => window.CaneIT;
  const esc = (v) => C().esc(v);
  const slugify = (v) => v.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60);

  async function render(view) {
    const companies = await C().api('/api/admin/platform/companies');
    const mine = 1;  // the platform's own company (DEFAULT_TENANT_ID)
    view.innerHTML = `<div class="page-heading"><div><h3>Empresas</h3><p>Cada empresa ve solo a su personal, sus geocercas y sus checadas. Al darla de alta le envías un enlace para que cree su cuenta y complete sus datos. BioStar X solo aparece en las empresas donde tú lo actives.</p></div><div class="actions"><button id="co-new" class="btn btn-primary">Nueva empresa</button></div></div>
      <div id="co-form-holder"></div>
      <div class="table-card"><div class="table-toolbar"><h4>Empresas (${companies.length})</h4></div><div class="table-scroll"><table><thead><tr><th>Empresa</th><th>Identificador</th><th>Alta</th><th>Servicio</th><th>BioStar X</th><th>Acciones</th></tr></thead><tbody>${companies.map(c => `<tr>
        <td><strong>${esc(c.name)}</strong>${c.id === mine ? '<br><small class="muted">Empresa de la plataforma</small>' : ''}</td>
        <td><code>${esc(c.slug)}</code></td><td>${C().dateFmt(c.created_at)}</td>
        <td>${c.active ? (c.has_admin || c.id === mine ? '<span class="badge green">Activo</span>' : inviteBadge(c.invite)) : '<span class="badge red">Suspendido</span>'}</td>
        <td>${c.biostar_enabled ? '<span class="badge green">Activado</span>' : '<span class="badge gray">Apagado</span>'}</td>
        <td class="employee-actions">${c.id === mine ? '' : `<button class="btn btn-secondary" data-profile="${c.id}">Responsable y facturación</button>`}${c.id === mine || c.has_admin ? '' : `<button class="btn btn-secondary" data-invite="${c.id}">Reenviar enlace</button>`}${c.id === mine ? '' : `<button class="btn btn-secondary" data-id="${c.id}" data-set="active" data-value="${!c.active}">${c.active ? 'Suspender' : 'Reactivar'}</button>`}${c.biostar_enabled && c.id !== mine ? `<button class="btn btn-secondary" data-configure="${c.id}">Configurar BioStar X</button>` : ''}<button class="btn btn-secondary" data-id="${c.id}" data-set="biostar_enabled" data-value="${!c.biostar_enabled}">${c.biostar_enabled ? 'Apagar BioStar X' : 'Activar BioStar X'}</button></td></tr>`).join('')}</tbody></table></div></div>`;

    view.querySelectorAll('[data-set]').forEach((b) => b.addEventListener('click', async () => {
      const c = companies.find((x) => x.id === Number(b.dataset.id));
      const on = b.dataset.value === 'true';
      const ask = b.dataset.set === 'active'
        ? (on ? null : `¿Suspender ${c.name}? Su personal deja de poder entrar al panel y de checar hasta que la reactives.`)
        : (on ? null : `¿Apagar BioStar X en ${c.name}? La sección desaparece de su panel. Sus empleados y checadas se conservan.`);
      if (ask && !confirm(ask)) return;
      b.disabled = true;
      try {
        await C().api(`/api/admin/platform/companies/${c.id}`, {method: 'PATCH', body: JSON.stringify({[b.dataset.set]: on})});
        C().toast('Empresa actualizada.');
        await render(view);
      } catch (err) { C().toast(err.message, true); b.disabled = false; }
    }));
    view.querySelector('#co-new').addEventListener('click', () => openForm(view));
    view.querySelectorAll('[data-invite]').forEach((b) => b.addEventListener('click', async () => {
      const c = companies.find((x) => x.id === Number(b.dataset.invite));
      const email = prompt(`Correo del administrador de ${c.name}. El enlace anterior deja de funcionar.`, c.invite?.email || '');
      if (!email) return;
      b.disabled = true;
      try {
        const r = await C().api(`/api/admin/platform/companies/${c.id}/invite`, {method: 'POST', body: JSON.stringify({admin_email: email.trim()})});
        await render(view);
        showInvite(view, r);
      } catch (err) { C().toast(err.message, true); b.disabled = false; }
    }));
    view.querySelectorAll('[data-profile]').forEach((b) => b.addEventListener('click', () =>
      openProfile(view, companies.find((x) => x.id === Number(b.dataset.profile))).catch((err) => C().toast(err.message, true))));
    view.querySelectorAll('[data-configure]').forEach((b) => b.addEventListener('click', () => {
      const c = companies.find((x) => x.id === Number(b.dataset.configure));
      C().state.acting = {id: c.id, name: c.name};  // the BioStar X screen now reads and saves this company's connection
      C().go('integration');
    }));
  }

  function openForm(view) {
    const holder = view.querySelector('#co-form-holder');
    holder.innerHTML = `<div class="sync-card"><h4>Nueva empresa</h4><form id="co-form" class="form-grid">
      <div class="field"><label for="co-name">Nombre de la empresa</label><input id="co-name" name="name" required minlength="2" maxlength="160"></div>
      <div class="field"><label for="co-slug">Identificador</label><input id="co-slug" name="slug" required minlength="3" maxlength="60" pattern="[a-z0-9]+(-[a-z0-9]+)*"><small>Minúsculas y guiones. No se puede cambiar después.</small></div>
      <div class="field full"><label for="co-email">Correo de su administrador</label><input id="co-email" name="admin_email" type="email" required maxlength="200"><small>Con este correo entra al panel.</small></div>
      <div class="field full"><label class="check-line"><input type="radio" name="how" value="invite" checked><span>Enviarle un enlace de registro: crea su contraseña, acepta los términos y llena sus datos, logo y facturación</span></label>
        <label class="check-line"><input type="radio" name="how" value="password"><span>Crear su cuenta ya, con contraseña temporal</span></label></div>
      <div class="field hidden" id="co-admin-field"><label for="co-admin">Nombre de su administrador</label><input id="co-admin" name="admin_name" minlength="2" maxlength="160"></div>
      <div class="form-actions full"><button type="button" class="btn btn-secondary" id="co-cancel">Cancelar</button><button class="btn btn-primary" type="submit">Crear empresa</button></div></form></div>`;
    const f = holder.querySelector('#co-form');
    let slugTouched = false;
    f.slug.addEventListener('input', () => { slugTouched = true; });
    f.name.addEventListener('input', () => { if (!slugTouched) f.slug.value = slugify(f.name.value); });
    f.querySelectorAll('[name=how]').forEach((r) => r.addEventListener('change', () => {
      const direct = f.how.value === 'password';
      holder.querySelector('#co-admin-field').classList.toggle('hidden', !direct);
      f.admin_name.required = direct;
    }));
    holder.querySelector('#co-cancel').addEventListener('click', () => { holder.innerHTML = ''; });
    f.name.focus();
    f.addEventListener('submit', async (e) => {
      e.preventDefault();
      const btn = f.querySelector('[type=submit]');
      btn.disabled = true;
      try {
        const {how, admin_name, ...rest} = Object.fromEntries(new FormData(f));
        const direct = how === 'password';
        const r = await C().api(`/api/admin/platform/companies${direct ? '' : '/invite'}`, {method: 'POST', body: JSON.stringify(direct ? {...rest, admin_name} : rest)});
        await render(view);
        (direct ? showCreated : showInvite)(view, r);
      } catch (err) { C().toast(err.message, true); btn.disabled = false; }
    });
  }

  function showCreated(view, r) {
    // the temporary password is shown once; the server keeps only its hash
    view.querySelector('#co-form-holder').innerHTML = `<div class="sync-card"><h4>${esc(r.name)} quedó creada</h4>
      <p>Envía estos datos a su administrador. Al entrar, el panel le pedirá cambiar la contraseña.</p>
      <div class="sync-row"><span>Correo</span><strong>${esc(r.admin_email)}</strong></div>
      <div class="sync-row"><span>Contraseña temporal</span><strong><code>${esc(r.temporary_password)}</code></strong></div>
      <p class="helper">Esta contraseña no se vuelve a mostrar.</p>
      <div class="form-actions"><button class="btn btn-secondary" id="co-copy">Copiar datos</button><button class="btn btn-primary" id="co-done">Listo</button></div></div>`;
    view.querySelector('#co-copy').addEventListener('click', () => navigator.clipboard.writeText(`Panel: ${location.origin}\nCorreo: ${r.admin_email}\nContraseña temporal: ${r.temporary_password}`)
      .then(() => C().toast('Datos copiados.')).catch(() => C().toast('Selecciona y copia los datos.', true)));
    view.querySelector('#co-done').addEventListener('click', () => { view.querySelector('#co-form-holder').innerHTML = ''; });
  }

  function inviteBadge(inv) {
    if (!inv) return '<span class="badge gray">Sin administrador</span>';
    const label = {pending: 'Enlace enviado', expired: 'Enlace vencido', revoked: 'Enlace reemplazado', used: 'Registrada'}[inv.status];
    return `<span class="badge ${inv.status === 'pending' ? 'amber' : 'gray'}" title="${esc(inv.email)}">${label}</span>${inv.status === 'pending' ? `<br><small class="muted">Vence ${C().dateFmt(inv.expires_at)}</small>` : ''}`;
  }

  function showInvite(view, r) {
    const mailed = r.email_status === 'sent';
    view.querySelector('#co-form-holder').innerHTML = `<div class="sync-card"><h4>Enlace de registro de ${esc(r.name)}</h4>
      <p>${mailed ? `Lo enviamos a <b>${esc(r.email)}</b> desde el correo de la plataforma.` : `No se envió por correo: ${esc(r.email_error || 'revisa el correo de la plataforma')}. Cópialo y envíaselo a <b>${esc(r.email)}</b>.`}</p>
      <div class="sync-row"><span>Enlace</span><strong><code>${esc(r.link)}</code></strong></div>
      <p class="helper">Solo funciona una vez y vence el ${C().dateFmt(r.expires_at)}. No se vuelve a mostrar: si se pierde, usa «Reenviar enlace».</p>
      <div class="form-actions"><button class="btn btn-secondary" id="co-copy">Copiar enlace</button><button class="btn btn-primary" id="co-done">Listo</button></div></div>`;
    view.querySelector('#co-copy').addEventListener('click', () => navigator.clipboard.writeText(r.link)
      .then(() => C().toast('Enlace copiado.')).catch(() => C().toast('Selecciona y copia el enlace.', true)));
    view.querySelector('#co-done').addEventListener('click', () => { view.querySelector('#co-form-holder').innerHTML = ''; });
  }

  // Responsible person and billing data (SAT catalogs, CFDI 4.0). The platform edits any company's from Empresas;
  // each client company edits its own from Configuración.
  async function profileForm(url, title, intro, onDone) {
    const {profile: p, tax_regimes, cfdi_uses} = await C().api(url);
    const opts = (list, value) => list.map((o) => `<option value="${o.code}"${o.code === value ? ' selected' : ''}>${o.code} · ${esc(o.name)}</option>`).join('');
    const input = (name, label, attrs = '', full = false) => `<div class="field${full ? ' full' : ''}"><label for="pf-${name}">${label}</label><input id="pf-${name}" name="${name}" value="${esc(p[name] || '')}" ${attrs}></div>`;
    const card = document.createElement('div');
    card.className = 'form-card';
    card.innerHTML = `<h4>${esc(title)}</h4><p class="helper">${intro}</p>
      <form class="form-grid">
      ${input('contact_name', 'Nombre del responsable', 'maxlength="160"', true)}${input('contact_email', 'Correo del responsable', 'type="email" maxlength="200"')}${input('contact_phone', 'Teléfono del responsable', 'type="tel" maxlength="30"')}
      ${input('rfc', 'RFC', 'maxlength="13" autocapitalize="characters" spellcheck="false"')}${input('tax_zip', 'Código postal fiscal', 'inputmode="numeric" pattern="\\d{5}" maxlength="5"')}
      ${input('tax_name', 'Razón social fiscal (sin régimen societario)', 'maxlength="254"', true)}
      <div class="field full"><label for="pf-regime">Régimen fiscal</label><select id="pf-regime" name="tax_regime"><option value="">Sin definir</option>${opts(tax_regimes, p.tax_regime)}</select></div>
      <div class="field"><label for="pf-use">Uso del CFDI</label><select id="pf-use" name="cfdi_use">${opts(cfdi_uses, p.cfdi_use)}</select></div>
      ${input('billing_email', 'Correo para facturas', 'type="email" maxlength="200"')}
      <div class="form-actions full">${onDone ? '<button type="button" class="btn btn-secondary" data-cancel>Cancelar</button>' : ''}<button class="btn btn-primary" type="submit">Guardar</button></div></form>`;
    card.querySelector('[data-cancel]')?.addEventListener('click', () => onDone());
    card.querySelector('form').addEventListener('submit', async (e) => {
      e.preventDefault();
      try {
        await C().api(url, {method: 'PUT', body: JSON.stringify(Object.fromEntries(new FormData(e.target)))});
        C().toast('Datos guardados.');
        if (onDone) onDone();
      } catch (err) { C().toast(err.message, true); }
    });
    return card;
  }

  async function openProfile(view, c) {
    const holder = view.querySelector('#co-form-holder');
    const close = () => { holder.innerHTML = ''; };
    holder.replaceChildren(await profileForm(`/api/admin/platform/companies/${c.id}/profile`, `${c.name}: responsable y facturación`,
      'El cliente también puede llenarlos o corregirlos: en su enlace de registro y después en su Configuración. Se guardan con los catálogos del SAT (CFDI 4.0) para facturar después.', close));
  }

  window.CaneITCompanies = { render, profileForm };
})();
