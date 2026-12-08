/* CANE-IT · Grupos y horarios (1.0.0). Uses window.CaneIT from app.js. */
(() => {
  const C = () => window.CaneIT;
  const esc = (v) => C().esc(v);
  const DAYS = ['Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado', 'Domingo'];
  const OFFICE = {tolerance: 10, days: {0: ['09:00', '18:00'], 1: ['09:00', '18:00'], 2: ['09:00', '18:00'], 3: ['09:00', '18:00'], 4: ['09:00', '18:00']}};

  // The week as seven rows: a day without the box ticked is a day off.
  function weekFields(schedule) {
    const s = schedule || OFFICE;
    return `<div class="field full"><label>Días y horas de trabajo</label><div class="week-grid">${DAYS.map((name, i) => {
      const h = (s.days || {})[i];
      return `<label class="check-line"><input type="checkbox" data-day="${i}" ${h ? 'checked' : ''}> ${name}</label>
        <input type="time" data-start="${i}" value="${h ? h[0] : '09:00'}" aria-label="Entrada del ${name.toLowerCase()}">
        <input type="time" data-end="${i}" value="${h ? h[1] : '18:00'}" aria-label="Salida del ${name.toLowerCase()}">`;
    }).join('')}</div></div>
    <div class="field"><label for="sch-tolerance">Tolerancia de entrada (minutos)</label><input id="sch-tolerance" type="number" min="0" max="120" value="${s.tolerance ?? 10}"></div>`;
  }

  function readWeek(root) {
    const days = {};
    root.querySelectorAll('[data-day]').forEach((box) => {
      const i = box.dataset.day;
      if (box.checked) days[i] = [root.querySelector(`[data-start="${i}"]`).value, root.querySelector(`[data-end="${i}"]`).value];
    });
    return {tolerance: Number(root.querySelector('#sch-tolerance').value || 0), days};
  }

  const summary = (s) => {
    const on = Object.keys(s.days || {}).map(Number).sort();
    if (!on.length) return 'Sin días de trabajo';
    const hours = [...new Set(on.map((d) => s.days[d].join('–')))];
    return `${on.map((d) => DAYS[d].slice(0, 3)).join(', ')}: ${hours.length === 1 ? hours[0] : 'horas distintas por día'}`;
  };

  async function render(view) {
    const year = new Date().getFullYear();
    const [groups, holidays, rules] = await Promise.all([C().api('/api/admin/groups'), C().api(`/api/admin/holidays?year=${year}`), C().api('/api/admin/attendance-rules')]);
    const edit = C().can('employees.edit');
    view.innerHTML = `<div class="page-heading"><div><h3>Grupos y horarios</h3><p>Cada grupo comparte un horario. Asígnalo a cada persona desde el Directorio de empleados; ahí también puedes darle un horario propio.</p></div>${edit ? '<div class="actions"><button id="grp-new" class="btn btn-primary">Nuevo grupo</button></div>' : ''}</div>
      <div id="grp-form-holder"></div>
      <div class="table-card"><div class="table-toolbar"><h4>Grupos (${groups.length})</h4></div><div class="table-scroll"><table><thead><tr><th>Grupo</th><th>Horario</th><th>Tolerancia</th><th>Personas</th>${edit ? '<th>Acciones</th>' : ''}</tr></thead><tbody>${groups.map((g) => `<tr>
        <td><strong>${esc(g.name)}</strong></td><td>${esc(summary(g.schedule))}</td><td>${g.schedule.tolerance} min</td><td>${g.members}</td>
        ${edit ? `<td class="employee-actions"><button class="btn btn-secondary" data-edit="${g.id}">Editar</button><button class="btn btn-danger" data-delete="${g.id}">Eliminar</button></td>` : ''}</tr>`).join('') || `<tr><td colspan="5" class="empty">Todavía no hay grupos. Crea uno para empezar a medir retardos y faltas.</td></tr>`}</tbody></table></div></div>
      ${rulesCard(rules, C().can('attendance.edit'))}
      <div class="table-card"><div class="table-toolbar"><div><h4>Días festivos ${year}</h4><small class="muted">Ese día nadie tiene falta.</small></div>${edit ? `<form id="hol-form" class="employee-toolbar"><input name="day" type="date" required aria-label="Fecha" class="search-input"><input name="name" required minlength="2" maxlength="120" placeholder="Motivo, por ejemplo Navidad" aria-label="Motivo" class="search-input"><button class="btn btn-primary" type="submit">Agregar</button></form>` : ''}</div>
      <div class="table-scroll"><table><thead><tr><th>Fecha</th><th>Motivo</th>${edit ? '<th>Acciones</th>' : ''}</tr></thead><tbody>${holidays.map((h) => `<tr><td>${esc(h.day)}</td><td>${esc(h.name)}</td>${edit ? `<td><button class="btn btn-secondary" data-holiday="${h.id}">Quitar</button></td>` : ''}</tr>`).join('') || '<tr><td colspan="3" class="empty">Sin días festivos registrados este año.</td></tr>'}</tbody></table></div></div>`;
    view.querySelector('#rules-form')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const f = e.currentTarget, body = {};
      f.querySelectorAll('[name]').forEach((i) => { body[i.name] = i.type === 'checkbox' ? i.checked : i.type === 'number' ? Number(i.value) : i.value; });
      try { await C().api('/api/admin/attendance-rules', {method: 'PUT', body: JSON.stringify(body)}); C().toast('Reglas guardadas. El reporte ya las aplica.'); } catch (err) { C().toast(err.message, true); }
    });
    if (!edit) return;
    view.querySelector('#grp-new').addEventListener('click', () => openGroup(view, null));
    view.querySelectorAll('[data-edit]').forEach((b) => b.addEventListener('click', () => openGroup(view, groups.find((g) => g.id === Number(b.dataset.edit)))));
    view.querySelectorAll('[data-delete]').forEach((b) => b.addEventListener('click', async () => {
      const g = groups.find((x) => x.id === Number(b.dataset.delete));
      if (!confirm(`¿Eliminar el grupo ${g.name}? ${g.members} persona(s) se quedarán sin horario de grupo.`)) return;
      try { await C().api(`/api/admin/groups/${g.id}`, {method: 'DELETE'}); C().toast('Grupo eliminado.'); await render(view); } catch (err) { C().toast(err.message, true); }
    }));
    view.querySelector('#hol-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      try { await C().api('/api/admin/holidays', {method: 'POST', body: JSON.stringify(Object.fromEntries(new FormData(e.currentTarget)))}); C().toast('Día festivo agregado.'); await render(view); } catch (err) { C().toast(err.message, true); }
    });
    view.querySelectorAll('[data-holiday]').forEach((b) => b.addEventListener('click', async () => {
      try { await C().api(`/api/admin/holidays/${b.dataset.holiday}`, {method: 'DELETE'}); await render(view); } catch (err) { C().toast(err.message, true); }
    }));
  }

  // Company rules: each one is off until the company switches it on.
  function rulesCard(r, edit) {
    const dis = edit ? '' : 'disabled';
    const num = (name, min, max, label) => `<div class="field rule-num"><label for="rl-${name}">${label}</label><input id="rl-${name}" type="number" name="${name}" min="${min}" max="${max}" value="${r[name]}" ${dis}></div>`;
    const rule = (name, title, help, inputs) => `<div class="rule"><label class="check-line"><input type="checkbox" name="${name}" ${r[name] ? 'checked' : ''} ${dis}> <strong>${title}</strong></label><p class="helper">${help}</p><div class="rule-inputs">${inputs}</div></div>`;
    return `<div class="table-card"><div class="table-toolbar"><div><h4>Reglas de retardo de la empresa</h4><small class="muted">La tolerancia de entrada va en cada horario. Activa las que uses.</small></div></div>
      <form id="rules-form" class="rules-grid">
      ${rule('late_absence_enabled', 'Retardo mayor es falta', 'Si alguien llega más tarde de estos minutos, el día cuenta como falta.', num('late_absence_minutes', 1, 600, 'Minutos'))}
      ${rule('lates_to_absence_enabled', 'Retardos que suman falta', 'Cada cierto número de retardos en el periodo cuenta como una falta.', num('lates_to_absence_count', 2, 20, 'Retardos') + `<div class="field rule-num"><label for="rl-period">Periodo</label><select id="rl-period" name="lates_to_absence_period" ${dis}><option value="month" ${r.lates_to_absence_period === 'month' ? 'selected' : ''}>Mes</option><option value="fortnight" ${r.lates_to_absence_period === 'fortnight' ? 'selected' : ''}>Quincena</option></select></div>`)}
      ${rule('early_leave_enabled', 'Salida anticipada', 'Salir antes de la hora del horario se marca como incidencia.', num('early_leave_tolerance', 0, 120, 'Tolerancia (min)'))}
      ${rule('lunch_enabled', 'Regreso de comida', 'Se marca cuando la comida dura más de lo permitido.', num('lunch_minutes', 10, 240, 'Comida (min)') + num('lunch_tolerance', 0, 120, 'Tolerancia (min)'))}
      <div class="rule"><strong>Horas extra</strong><p class="helper">Las horas extra autorizadas de cada semana se pagan dobles hasta este número; las que pasen, triples. La ley marca 9.</p><div class="rule-inputs">${num('overtime_double_hours_week', 0, 60, 'Horas dobles por semana')}</div></div>
      ${edit ? '<div class="form-actions full"><button class="btn btn-primary" type="submit">Guardar reglas</button></div>' : ''}</form></div>`;
  }

  function openGroup(view, group) {
    const holder = view.querySelector('#grp-form-holder');
    holder.innerHTML = `<div class="sync-card"><h4>${group ? 'Editar grupo' : 'Nuevo grupo'}</h4><form id="grp-form" class="form-grid">
      <div class="field"><label for="grp-name">Nombre del grupo</label><input id="grp-name" name="name" required minlength="2" maxlength="120" value="${esc(group?.name || '')}" placeholder="Por ejemplo Oficina o Turno matutino"></div>
      ${weekFields(group?.schedule)}
      <div class="form-actions full"><button type="button" class="btn btn-secondary" id="grp-cancel">Cancelar</button><button class="btn btn-primary" type="submit">Guardar grupo</button></div></form></div>`;
    const f = holder.querySelector('#grp-form');
    holder.querySelector('#grp-cancel').addEventListener('click', () => { holder.innerHTML = ''; });
    f.name.focus();
    f.addEventListener('submit', async (e) => {
      e.preventDefault();
      const body = JSON.stringify({name: f.name.value, schedule: readWeek(f)});
      try {
        await C().api(group ? `/api/admin/groups/${group.id}` : '/api/admin/groups', {method: group ? 'PUT' : 'POST', body});
        C().toast('Grupo guardado.');
        await render(view);
      } catch (err) { C().toast(err.message, true); }
    });
  }

  // From the directory: the person's group, or a schedule of their own that wins over the group's.
  async function openAssign(holder, employee, done) {
    const groups = await C().api('/api/admin/groups');
    holder.innerHTML = `<div class="modal-backdrop" role="presentation"><section class="access-modal" role="dialog" aria-modal="true" aria-labelledby="asg-title"><div class="modal-header"><div><h3 id="asg-title">Horario de ${esc(employee.name)}</h3><p>Sus retardos y faltas cuentan desde hoy.</p></div><button type="button" class="modal-close" data-close aria-label="Cerrar">×</button></div>
      <form id="asg-form" class="form-grid"><div class="field full"><label for="asg-group">Grupo</label><select id="asg-group"><option value="">Sin grupo</option>${groups.map((g) => `<option value="${g.id}" ${g.id === employee.group_id ? 'selected' : ''}>${esc(g.name)}</option>`).join('')}</select></div>
      <div class="field full"><label class="check-line"><input type="checkbox" id="asg-own" ${employee.schedule ? 'checked' : ''}> Horario propio (en lugar del de su grupo)</label></div>
      <div id="asg-week" class="form-grid full ${employee.schedule ? '' : 'hidden'}">${weekFields(employee.schedule)}</div>
      <div class="form-actions full"><button type="button" class="btn btn-secondary" data-close>Cancelar</button><button class="btn btn-primary" type="submit">Guardar horario</button></div></form></section></div>`;
    const close = () => { holder.innerHTML = ''; };
    holder.querySelectorAll('[data-close]').forEach((b) => b.addEventListener('click', close));
    const own = holder.querySelector('#asg-own');
    own.addEventListener('change', () => holder.querySelector('#asg-week').classList.toggle('hidden', !own.checked));
    holder.querySelector('#asg-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const group = holder.querySelector('#asg-group').value;
      try {
        await C().api(`/api/admin/directory/employees/${encodeURIComponent(employee.biostar_user_id)}/schedule`, {method: 'PUT',
          body: JSON.stringify({group_id: group ? Number(group) : null, schedule: own.checked ? readWeek(holder.querySelector('#asg-week')) : null})});
        C().toast('Horario guardado.');
        close();
        await done();
      } catch (err) { C().toast(err.message, true); }
    });
  }

  const KINDS = {vacaciones: 'Vacaciones', permiso_con_goce: 'Permiso con goce', permiso_sin_goce: 'Permiso sin goce', incapacidad: 'Incapacidad'};

  async function renderLeaves(view) {
    const [leaves, people] = await Promise.all([C().api('/api/admin/leaves'), C().api('/api/admin/biostar/employees')]);
    const edit = C().can('employees.edit');
    view.innerHTML = `<div class="page-heading"><div><h3>Vacaciones y permisos</h3><p>Los días registrados aquí no cuentan como falta ni como retardo, y el reporte los muestra con su motivo.</p></div></div>
      ${edit ? `<div class="sync-card"><h4>Registrar</h4><form id="lv-form" class="form-grid">
        <div class="field"><label for="lv-person">Persona</label><select id="lv-person" name="biostar_user_id" required><option value="">Elige a la persona</option>${people.map((p) => `<option value="${esc(p.biostar_user_id)}">${esc(p.name)}</option>`).join('')}</select></div>
        <div class="field"><label for="lv-kind">Tipo</label><select id="lv-kind" name="kind">${Object.entries(KINDS).map(([k, l]) => `<option value="${k}">${l}</option>`).join('')}</select></div>
        <div class="field"><label for="lv-start">Desde</label><input id="lv-start" name="start" type="date" required></div>
        <div class="field"><label for="lv-end">Hasta</label><input id="lv-end" name="end" type="date" required></div>
        <div class="field full"><label for="lv-note">Nota (opcional)</label><input id="lv-note" name="note" maxlength="300"></div>
        <div class="form-actions full"><button class="btn btn-primary" type="submit">Registrar</button></div></form></div>` : ''}
      <div class="table-card"><div class="table-toolbar"><h4>Este mes y los dos siguientes (${leaves.length})</h4></div><div class="table-scroll"><table><thead><tr><th>Persona</th><th>Tipo</th><th>Desde</th><th>Hasta</th><th>Nota</th>${edit ? '<th>Acciones</th>' : ''}</tr></thead><tbody>${leaves.map((l) => `<tr>
        <td><strong>${esc(l.name)}</strong></td><td>${esc(l.kind_label)}</td><td>${esc(l.start)}</td><td>${esc(l.end)}</td><td>${esc(l.note || '')}</td>
        ${edit ? `<td><button class="btn btn-secondary" data-leave="${l.id}">Cancelar</button></td>` : ''}</tr>`).join('') || '<tr><td colspan="6" class="empty">No hay vacaciones ni permisos registrados en este periodo.</td></tr>'}</tbody></table></div></div>`;
    if (!edit) return;
    const f = view.querySelector('#lv-form');
    f.start.addEventListener('change', () => { if (!f.end.value || f.end.value < f.start.value) f.end.value = f.start.value; });
    f.addEventListener('submit', async (e) => {
      e.preventDefault();
      const body = Object.fromEntries(new FormData(f));
      if (!body.note) delete body.note;
      try { await C().api('/api/admin/leaves', {method: 'POST', body: JSON.stringify(body)}); C().toast('Registrado.'); await renderLeaves(view); } catch (err) { C().toast(err.message, true); }
    });
    view.querySelectorAll('[data-leave]').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('¿Cancelar este registro? Esos días volverán a contar como laborables.')) return;
      try { await C().api(`/api/admin/leaves/${b.dataset.leave}`, {method: 'DELETE'}); C().toast('Cancelado.'); await renderLeaves(view); } catch (err) { C().toast(err.message, true); }
    }));
  }

  const hm = (m) => `${Math.floor(m / 60)}:${String(m % 60).padStart(2, '0')}`;

  async function renderOvertime(view) {
    const [rows, people] = await Promise.all([C().api('/api/admin/overtime'), C().api('/api/admin/biostar/employees')]);
    const edit = C().can('employees.edit');
    view.innerHTML = `<div class="page-heading"><div><h3>Horas extra</h3><p>Solo se pagan las horas extra autorizadas para esa persona y ese día. El reporte separa las dobles de las triples según la regla de tu empresa (Configuración).</p></div></div>
      ${edit ? `<div class="sync-card"><h4>Autorizar</h4><form id="ot-form" class="form-grid">
        <div class="field"><label for="ot-person">Persona</label><select id="ot-person" name="biostar_user_id" required><option value="">Elige a la persona</option>${people.map((p) => `<option value="${esc(p.biostar_user_id)}">${esc(p.name)}</option>`).join('')}</select></div>
        <div class="field"><label for="ot-day">Día</label><input id="ot-day" name="day" type="date" required></div>
        <div class="field"><label for="ot-hours">Horas autorizadas</label><input id="ot-hours" type="number" min="0.25" max="12" step="0.25" value="1" required></div>
        <div class="field"><label for="ot-note">Motivo (opcional)</label><input id="ot-note" name="note" maxlength="300"></div>
        <div class="form-actions full"><button class="btn btn-primary" type="submit">Autorizar</button></div></form></div>` : ''}
      <div class="table-card"><div class="table-toolbar"><h4>Autorizaciones de este mes y los dos siguientes (${rows.length})</h4></div><div class="table-scroll"><table><thead><tr><th>Persona</th><th>Día</th><th>Horas</th><th>Motivo</th>${edit ? '<th>Acciones</th>' : ''}</tr></thead><tbody>${rows.map((r) => `<tr>
        <td><strong>${esc(r.name)}</strong></td><td>${esc(r.day)}</td><td>${hm(r.minutes)}</td><td>${esc(r.note || '')}</td>
        ${edit ? `<td><button class="btn btn-secondary" data-ot="${r.id}">Cancelar</button></td>` : ''}</tr>`).join('') || '<tr><td colspan="5" class="empty">No hay horas extra autorizadas en este periodo.</td></tr>'}</tbody></table></div></div>`;
    if (!edit) return;
    const f = view.querySelector('#ot-form');
    f.addEventListener('submit', async (e) => {
      e.preventDefault();
      const body = {biostar_user_id: f.biostar_user_id.value, day: f.day.value, minutes: Math.round(Number(f.querySelector('#ot-hours').value) * 60)};
      if (f.note.value.trim()) body.note = f.note.value.trim();
      try { await C().api('/api/admin/overtime', {method: 'POST', body: JSON.stringify(body)}); C().toast('Horas extra autorizadas.'); await renderOvertime(view); } catch (err) { C().toast(err.message, true); }
    });
    view.querySelectorAll('[data-ot]').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('¿Cancelar esta autorización? Esas horas dejarán de pagarse como extra.')) return;
      try { await C().api(`/api/admin/overtime/${b.dataset.ot}`, {method: 'DELETE'}); C().toast('Autorización cancelada.'); await renderOvertime(view); } catch (err) { C().toast(err.message, true); }
    }));
  }

  window.CaneITSchedules = {render, openAssign, renderLeaves, renderOvertime, hm};
})();
