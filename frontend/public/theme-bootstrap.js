// Same-origin, blocking pre-paint bootstrap: permitted by script-src 'self'.
// Keep preferences and colors in sync with src/lib/theme.js.
// The old ive-theme key is intentionally ignored; light is the default.
(function () {
  try {
    var t = localStorage.getItem('ive-theme.v2');
    if (t === 'system') {
      t = (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light';
    } else if (t !== 'dark' && t !== 'light') {
      t = 'light';
    }
    var background;
    try {
      var profile = JSON.parse(localStorage.getItem('ive.terminal-colors.v1'));
      if (profile && profile.name !== 'app' && /^#[0-9a-f]{6}$/i.test(profile.background) &&
          (profile.scheme === 'dark' || profile.scheme === 'light')) {
        background = profile.background;
        t = profile.scheme;
        document.documentElement.style.setProperty('--ive-boot-bg', background);
      }
    } catch (e) { /* Older records are resolved when the application mounts. */ }
    document.documentElement.setAttribute('data-theme', t);
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', background || (t === 'light' ? '#FFFFFF' : '#0E1014'));
  } catch (e) { /* :root light tokens remain the default */ }
})();
