/* CANE-IT · Empresas (1.0.0, SaaS). Only the platform administrator sees this view. Uses window.CaneIT from app.js. */
(() => {
  const C = () => window.CaneIT;
  const esc = (v) => C().esc(v);
  const slugify = (v) => v.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60);

  async function render(view) {
    const companies = await C().api('/api/admin/platform/companies');
    const mine = 1;  // the platform's own company (DEFAULT_TENANT_ID)
    view.innerHTML = `<div class="page-heading"><div><h3>Empresas</h3><p>Cada empresa ve solo a su personal, sus geocercas y sus checadas. BioStar X solo aparece en las empresas donde tú lo actives.</p></div><div class="actions"><button id="co-new" class="btn btn-primary">Nueva empresa</button></div></div>
      <div id="co-form-holder"></div>
      <div class="table-card"><div class="table-toolbar"><h4>Empresas (${companies.length})</h4></div><div class="table-scroll"><table><thead><tr><th>Empresa</th><th>Identificador</th><th>Alta</th><th>Servicio</th><th>BioStar X</th><th>Acciones</th></tr></thead><tbody>${companies.map(c => `<tr>
        <td><strong>${esc(c.name)}</strong>${c.id === mine ? '<br><small class="muted">Empresa de la plataforma</small>' : ''}</td>
        <td><code>${esc(c.slug)}</code></td><td>${C().dateFmt(c.created_at)}</td>
        <td>${c.active ? '<span class="badge green">Activo</span>' : '<span class="badge red">Suspendido</span>'}</td>
        <td>${c.biostar_enabled ? '<span class="badge green">Activado</span>' : '<span class="badge gray">Apagado</span>'}</td>
        <td class="employee-actions">${c.id === mine ? '' : `<button class="btn btn-secondary" data-id="${c.id}" data-set="active" data-value="${!c.active}">${c.active ? 'Suspender' : 'Reactivar'}</button>`}${c.biostar_enabled && c.id !== mine ? `<button class="btn btn-secondary" data-configure="${c.id}">Configurar BioStar X</button>` : ''}<button class="btn btn-secondary" data-id="${c.id}" data-set="biostar_enabled" data-value="${!c.biostar_enabled}">${c.biostar_enabled ? 'Apagar BioStar X' : 'Activar BioStar X'}</button></td></tr>`).join('')}</tbody></table></div></div>`;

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
      <div class="field"><label for="co-admin">Nombre de su administrador</label><input id="co-admin" name="admin_name" required minlength="2" maxlength="160"></div>
      <div class="field"><label for="co-email">Correo de su administrador</label><input id="co-email" name="admin_email" type="email" required maxlength="200"><small>Con este correo entra al panel.</small></div>
      <div class="form-actions full"><button type="button" class="btn btn-secondary" id="co-cancel">Cancelar</button><button class="btn btn-primary" type="submit">Crear empresa</button></div></form></div>`;
    const f = holder.querySelector('#co-form');
    let slugTouched = false;
    f.slug.addEventListener('input', () => { slugTouched = true; });
    f.name.addEventListener('input', () => { if (!slugTouched) f.slug.value = slugify(f.name.value); });
    holder.querySelector('#co-cancel').addEventListener('click', () => { holder.innerHTML = ''; });
    f.name.focus();
    f.addEventListener('submit', async (e) => {
      e.preventDefault();
      const btn = f.querySelector('[type=submit]');
      btn.disabled = true;
      try {
        const r = await C().api('/api/admin/platform/companies', {method: 'POST', body: JSON.stringify(Object.fromEntries(new FormData(f)))});
        await render(view);
        showCreated(view, r);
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

  window.CaneITCompanies = { render };
})();
