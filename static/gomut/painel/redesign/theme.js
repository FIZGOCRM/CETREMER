/* GoMut · Painel · alternância de tema (claro/escuro).
   Só visual: guarda a escolha em localStorage ("gp-theme"); não chama back. */
(function () {
  var KEY = "gp-theme";
  var root = document.documentElement;
  function apply(theme) {
    root.classList.add("gp-theme-switching");
    root.setAttribute("data-theme", theme);
    try { localStorage.setItem(KEY, theme); } catch (e) {}
    document.querySelectorAll("[data-gp-theme-toggle]").forEach(function (b) {
      b.setAttribute("aria-pressed", theme === "light" ? "true" : "false");
      b.setAttribute("aria-label", theme === "light" ? "Usar tema escuro" : "Usar tema claro");
      b.setAttribute("title", theme === "light" ? "Usar tema escuro" : "Usar tema claro");
    });
    window.setTimeout(function () { root.classList.remove("gp-theme-switching"); }, 400);
  }
  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest("[data-gp-theme-toggle]");
    if (!btn) return;
    apply(root.getAttribute("data-theme") === "light" ? "dark" : "light");
  });
  document.addEventListener("DOMContentLoaded", function () {
    apply(root.getAttribute("data-theme") || "dark");
    root.classList.remove("gp-theme-switching");
  });
})();
