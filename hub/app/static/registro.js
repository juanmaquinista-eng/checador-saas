/* Company sign-up page (/registro#t=...). The token stays in the fragment: it never reaches server or proxy logs. */
(() => {
  const $ = (id) => document.getElementById(id);
  const token = new URLSearchParams(location.hash.slice(1)).get('t') || '';
  const form = $('signup');
  const fail = (msg) => { $('state').innerHTML = ''; const p = document.createElement('p'); p.className = 'error-text'; p.textContent = msg; $('state').append(p); };
  const option = (value, text) => { const o = document.createElement('option'); o.value = value; o.textContent = text; return o; };
  const post = (url, body, json = true) => fetch(url, {method: 'POST', body: json ? JSON.stringify(body) : body,
    headers: json ? {'Content-Type': 'application/json'} : {}}).then(async (r) => {
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(Array.isArray(data.detail) ? data.detail.map((x) => String(x.msg || x).replace(/^Value error, /, '')).join(' ') : (data.detail || 'No se pudo completar. Inténtalo de nuevo.'));
      return data;
    });

  if (!token) { fail('Abre el enlace completo que recibiste por correo.'); return; }
  post('/api/signup/preview', {token}).then((info) => {
    $('company').textContent = info.company;
    $('mark').textContent = (info.company.match(/\b\w/g) || ['C']).slice(0, 2).join('').toUpperCase();
    document.title = `Registro · ${info.company}`;
    $('email').value = info.email;
    $('tax_regime').append(option('', 'Elige tu régimen'), ...info.tax_regimes.map((r) => option(r.code, `${r.code} · ${r.name}`)));
    $('cfdi_use').append(...info.cfdi_uses.map((u) => option(u.code, `${u.code} · ${u.name}`)));
    const prefill = {...info.legal, ...info.profile};
    Object.entries(prefill).forEach(([k, v]) => { if (v && form.elements[k]) form.elements[k].value = v; });
    if (!form.billing_email.value) form.billing_email.placeholder = info.email;
    $('state').innerHTML = '';
    form.classList.remove('hidden');
    form.full_name.focus();
  }).catch((err) => fail(err.message));

  form.rfc.addEventListener('input', () => { form.rfc.value = form.rfc.value.toUpperCase().replace(/\s/g, ''); });
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    $('error').textContent = '';
    if (!form.checkValidity()) { form.reportValidity(); return; }
    if (form.password.value !== $('password2').value) { $('error').textContent = 'Las contraseñas no coinciden.'; $('password2').focus(); return; }
    const btn = form.querySelector('[type=submit]');
    btn.disabled = true;
    const data = new FormData(form);
    data.append('token', token);
    if (!form.logo.files[0]) data.delete('logo');
    try {
      const r = await post('/api/signup', data, false);
      history.replaceState(null, '', location.pathname);  // the used link leaves the address bar
      $('state').innerHTML = `<h1>Listo</h1><p>Tu empresa quedó registrada. Entra al panel con <b></b> y la contraseña que elegiste.</p><a class="btn btn-primary btn-block" href="/">Entrar al panel</a>`;
      $('state').querySelector('b').textContent = r.email;
      form.remove();
    } catch (err) { $('error').textContent = err.message; btn.disabled = false; }
  });
})();
