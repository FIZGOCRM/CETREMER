// The return URL is navigation only. Display approval after the webhook is processed.
(() => {
  const key = 'payment-return:' + location.pathname;
  try {
    const started = Number(sessionStorage.getItem(key)) || Date.now();
    sessionStorage.setItem(key, String(started));
    if (Date.now() - started < 120000) setTimeout(() => location.reload(), 8000);
  } catch {
    // The manual refresh link remains available when storage is disabled.
  }
})();
