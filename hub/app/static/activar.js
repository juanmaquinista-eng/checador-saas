(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  var show = function (id) { $(id).classList.remove('hidden'); };
  var params = new URLSearchParams((location.hash || '').replace(/^#/, ''));
  var code = (params.get('c') || '').replace(/[^0-9A-Za-z-]/g, '').toUpperCase();
  var pin = params.get('k') || '';
  var ua = navigator.userAgent || '';
  var isAndroid = /Android/i.test(ua);
  var isIOS = /iPhone|iPad|iPod/i.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  var server = location.host;

  var json = function (r) { return r.ok ? r.json() : {}; };
  var none = function () { return {}; };
  // With a code, the brand of the employee's own company (download-links only knows the platform's).
  var company = code ? fetch('/api/mobile/v1/enroll/preview', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({code: code})}).then(json).catch(none) : Promise.resolve({});
  Promise.all([fetch('/api/mobile/v1/download-links', {headers: {'Accept': 'application/json'}}).then(json).catch(none), company])
    .then(function (both) {
      var own = both[1].company ? {company: both[1].company, has_logo: both[1].has_logo, logo_url: both[1].logo_url,
                                   primary_color: both[1].primary_color} : {};
      render(Object.assign({}, both[0] || {}, own));
    });

  function absolute(url) { return url && url.charAt(0) === '/' ? location.origin + url : url; }

  function render(info) {
    if (/^#[0-9a-f]{6}$/i.test(info.primary_color || '')) document.documentElement.style.setProperty('--accent', info.primary_color);
    if (info.company) { $('company').textContent = info.company; document.title = 'Activar · ' + info.company; }
    if (info.has_logo) {
      var img = new Image(); img.alt = info.company || 'Logotipo'; img.src = info.logo_url || '/branding/logo';
      img.onload = function () { $('logo-box').replaceChildren(img); };
    }
    var scheme = info.scheme || 'caneitasistencia';
    var pkg = info.android_package || 'mx.caneit.asistencia';
    var download = isIOS ? info.ios : (isAndroid ? absolute(info.android) : null);
    ['download', 'download2'].forEach(function (id) {
      if (download) { $(id).href = download; show(id); }
    });
    if (!code) { show('no-code'); return; }
    if (!isAndroid && !isIOS) { show('desktop'); return; }
    show('with-code');
    $('server').textContent = server;
    $('code').textContent = code;
    if (!download) show('no-store');
    var pinPart = pin ? '&k=' + encodeURIComponent(pin) : '';
    var query = 'u=' + encodeURIComponent(location.origin) + '&c=' + encodeURIComponent(code) + pinPart;
    // iPhone: any app can register the same link scheme, so the code never travels in it. The link only opens the
    // app with the address filled in; the employee types the code shown below (or scans the e-mail QR in the app).
    var link = scheme + '://activar?u=' + encodeURIComponent(location.origin) + pinPart;
    if (isIOS) { show('ios-steps'); $('open-app').textContent = 'Abrir la app'; }
    if (isAndroid) {
      // Android: the intent names our package, so only CANE-IT Asistencia can receive the code.
      // Chrome opens the app if it is installed; if not, it goes to the download.
      link = 'intent://activar?' + query + '#Intent;scheme=' + scheme + ';package=' + pkg +
        (download ? ';S.browser_fallback_url=' + encodeURIComponent(download) : '') + ';end';
    }
    $('open-app').href = link;
    if (isIOS && download) {
      $('open-app').addEventListener('click', function () {
        // If the app is not installed nothing opens: after a moment offer the App Store.
        var started = Date.now();
        setTimeout(function () { if (!document.hidden && Date.now() - started < 2500) { $('download').classList.add('btn-primary'); } }, 1800);
      });
    }
  }
})();
