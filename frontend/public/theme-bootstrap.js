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
      if (profile && profile.name !== 'app') {
        var table = JSON.parse(document.querySelector('meta[name="ive-terminal-backgrounds"]').content);
        var candidate = profile.name === 'custom' ? profile.custom && profile.custom.background : table[profile.name];
        if (typeof candidate === 'string' && /^#[0-9a-f]{6}$/i.test(candidate)) {
          background = candidate;
          var rgb = background.slice(1).match(/../g).map(function (pair) {
            var n = parseInt(pair, 16) / 255;
            return n <= 0.04045 ? n / 12.92 : Math.pow((n + 0.055) / 1.055, 2.4);
          });
          var luminance = rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722;
          t = luminance < Math.sqrt(0.0525) - 0.05 ? 'dark' : 'light';
          document.documentElement.style.setProperty('--x-bg', background);
        }
      }
    } catch (e) { /* Invalid records fall back to the base theme. */ }
    document.documentElement.setAttribute('data-theme', t);
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', background || (t === 'light' ? '#FFFFFF' : '#0E1014'));
  } catch (e) { /* :root light tokens remain the default */ }
})();
