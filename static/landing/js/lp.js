/* LP Cursos ACLS e PALS · JS vanilla mínimo e opcional.
   A página funciona sem este arquivo: navegação por âncora, <details> nativo e
   <video> nativo. Aqui só ficam o menu do celular e o gancho de medição. */
(function () {
  "use strict";

  // Menu do celular
  var toggle = document.querySelector("[data-lp-nav-toggle]");
  var nav = document.getElementById("lp-nav");
  if (toggle && nav) {
    document.documentElement.classList.add("js");
    var close = function () {
      nav.classList.remove("is-open");
      toggle.setAttribute("aria-expanded", "false");
    };
    toggle.addEventListener("click", function () {
      var open = nav.classList.toggle("is-open");
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    });
    nav.addEventListener("click", function (event) {
      if (event.target.closest("a")) close();
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") close();
    });
  }

  // Gancho de medição: só dispara se a página tiver dataLayer (GA4/GTM) ou fbq (Meta).
  // Nenhum script de terceiros é carregado aqui; a decisão de medição é pendente.
  document.addEventListener("click", function (event) {
    var link = event.target.closest("[data-lp-event]");
    if (!link) return;
    var detail = {
      event: link.getAttribute("data-lp-event"),
      lp_item: link.getAttribute("data-lp-item") || "",
      lp_state: link.getAttribute("data-lp-state") || ""
    };
    if (Array.isArray(window.dataLayer)) window.dataLayer.push(detail);
    if (typeof window.fbq === "function" && detail.event === "lp_checkout_click") {
      window.fbq("track", "InitiateCheckout", { content_name: detail.lp_item });
    }
  });
})();
