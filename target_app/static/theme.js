// Apply the saved theme before the first paint, so the page never flashes the other one.
// This is a file, not an inline script, because the Content-Security-Policy forbids inline scripts.
try { if (localStorage.getItem('deepbell.theme') === 'light') document.documentElement.dataset.theme = 'light'; } catch (e) { /* storage unavailable */ }
