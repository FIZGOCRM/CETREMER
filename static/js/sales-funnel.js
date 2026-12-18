(() => {
  "use strict";

  const script = document.currentScript;
  const site = script?.dataset.funnelSite;
  if (!["landing", "checkout", "status"].includes(site) || !script.dataset.funnelEndpoint) return;

  const endpoint = new URL(script.dataset.funnelEndpoint, location.href);
  const programs = new Set(["acls", "pals", "psgt"]);
  const positions = new Set(["curso", "turmas", "final"]);
  const methods = new Set(["PIX", "BOLETO", "CREDIT_CARD"]);
  const program = script.dataset.funnelProgram || "";
  const classNumber = Number(script.dataset.funnelClass || 0);
  if (site !== "landing" && (!programs.has(program) || endpoint.origin !== location.origin)) return;

  const preferenceKey = "cetremer-funnel-preference-v1";
  const journeyKey = program === "psgt" ? "cetremer-plantao-journey-v1" : "cetremer-funnel-journey-v1";
  const preferenceAge = 180 * 24 * 60 * 60 * 1000;
  const journeyAge = 2 * 60 * 60 * 1000;
  const pageURL = new URL(location.href);
  let handoff = site === "checkout" ? pageURL.searchParams.get("jornada") : null;

  if (handoff !== null) {
    pageURL.searchParams.delete("jornada");
    try {
      history.replaceState(history.state, "", pageURL);
    } catch {
      handoff = null;
    }
  }

  function read(area, key) {
    try {
      const value = JSON.parse(window[area].getItem(key));
      return value?.expiresAt > Date.now() ? value : null;
    } catch {
      return null;
    }
  }

  function save(area, key, value) {
    try {
      if (value) window[area].setItem(key, JSON.stringify(value));
      else window[area].removeItem(key);
      return true;
    } catch {
      return false;
    }
  }

  function storedPreference() {
    return (read("localStorage", preferenceKey) || read("sessionStorage", preferenceKey))?.choice || null;
  }

  function validToken(token) {
    return typeof token === "string" && /^[\w.:-]{1,256}$/.test(token);
  }

  function utm(name) {
    const value = (pageURL.searchParams.get(`utm_${name}`) || "").trim().replace(/\s+/g, "_");
    const looksLikeDocument = /(?:[0-9][.-]?){10,}[0-9]/.test(value);
    return /^[A-Za-z0-9][A-Za-z0-9_.+~-]{0,79}$/.test(value) && !looksLikeDocument ? value : "";
  }

  function referrerHost() {
    try {
      const url = new URL(document.referrer);
      return /^https?:$/.test(url.protocol) && url.hostname !== location.hostname ? url.hostname : "";
    } catch {
      return "";
    }
  }

  async function send(payload) {
    try {
      return await fetch(endpoint, {
        method: "POST",
        credentials: "omit",
        redirect: "error",
        referrerPolicy: "no-referrer",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        keepalive: true,
        signal: window.AbortSignal?.timeout?.(3000),
      });
    } catch {
      return null;
    }
  }

  async function responseToken(response) {
    try {
      return response?.status === 201 ? (await response.json()).token : null;
    } catch {
      return null;
    }
  }

  function event(token, stage, eventProgram, eventClass, detail = "") {
    return send({
      action: "event", token, stage, program: eventProgram, class_number: eventClass, detail,
    });
  }

  const style = document.createElement("link");
  style.rel = "stylesheet";
  style.href = new URL("../css/sales-funnel.css", script.src);
  if (program !== "psgt") style.crossOrigin = "anonymous";
  style.referrerPolicy = "no-referrer";
  document.head.append(style);

  const choices = document.createElement("section");
  choices.className = "cetremer-funnel-choices";
  choices.hidden = true;
  choices.setAttribute("aria-labelledby", "cetremer-funnel-title");
  choices.innerHTML = '<div class="cetremer-funnel-choices__body">' +
    '<h2 id="cetremer-funnel-title" tabindex="-1">Medição de visitas e inscrições</h2>' +
    '<p>Com sua permissão, registramos a origem da campanha, cliques e etapas para entender como as pessoas encontram os cursos e concluem a inscrição. ' +
    'A medição fica guardada por 90 dias e o conteúdo dos campos fica fora dela. ' +
    'Você pode mudar a escolha em Preferências de medição.</p>' +
    '</div><div class="cetremer-funnel-choices__actions">' +
    '<button type="button" data-allow>Aceitar medição</button>' +
    '<button type="button" data-decline>Recusar</button></div>';
  const header = document.querySelector("header");
  if (header) header.after(choices);
  else document.body.prepend(choices);

  const preferences = document.createElement("button");
  preferences.type = "button";
  preferences.className = "cetremer-funnel-preferences";
  preferences.textContent = "Preferências de medição";
  preferences.setAttribute("aria-expanded", "false");
  const preferencesContainer = document.createElement("div");
  preferencesContainer.className = "cetremer-funnel-preferences-wrap";
  preferencesContainer.append(preferences);
  (document.querySelector("footer") || document.body).append(preferencesContainer);

  choices.id = "cetremer-funnel-choices";
  preferences.setAttribute("aria-controls", choices.id);

  const formToken = site === "checkout" ? document.querySelector("input[name=funnel_token]") : null;
  const links = new Map();
  if (site === "landing") {
    for (const link of document.querySelectorAll(program === "psgt" ? "a.checkout[data-cta]" : "a[data-funnel-program][data-funnel-position]")) {
      const funnelProgram = link.dataset.funnelProgram || program;
      const funnelPosition = link.dataset.funnelPosition || link.dataset.cta;
      const href = link.getAttribute("href");
      const url = new URL(link.href, location.href);
      if (
        url.origin === endpoint.origin && (program === "psgt"
          ? ["vsl", "fixo-celular"].includes(funnelPosition) && url.pathname === "/mentoria/plantao-sem-gpt/"
          : programs.has(funnelProgram) && positions.has(funnelPosition) && url.pathname === `/inscricoes/${funnelProgram}/`)
      ) links.set(link, { href, url, funnelProgram, funnelPosition });
    }
  }

  function showChoices(open, focus = false) {
    choices.hidden = !open;
    preferences.setAttribute("aria-expanded", String(open));
    if (focus) (open ? choices.querySelector("h2") : preferences).focus();
  }

  let preference = storedPreference();
  let journey = read("sessionStorage", journeyKey);
  if (!validToken(journey?.token) || preference === "declined" || (!preference && !journey.inherited)) {
    journey = null;
  }
  let pendingToken = null;
  let requestVersion = 0;
  let preferenceOpened = false;

  function choose(value) {
    preference = value;
    const entry = value ? { choice: value, expiresAt: Date.now() + preferenceAge } : null;
    if (save("localStorage", preferenceKey, entry)) save("sessionStorage", preferenceKey, null);
    else save("sessionStorage", preferenceKey, entry);
    showChoices(!value, preferenceOpened);
    preferenceOpened = false;
  }

  function activeToken() {
    const allowed = preference === "accepted" || (!preference && journey?.inherited);
    return allowed && journey?.expiresAt > Date.now() ? journey.token : "";
  }

  function syncLinksAndForm() {
    const token = activeToken();
    if (formToken) formToken.value = token;
    for (const [link, { href, url }] of links) {
      if (!token) link.setAttribute("href", href);
      else {
        const target = new URL(url);
        target.searchParams.set("jornada", token);
        link.href = target.href;
      }
    }
  }

  function syncVideo() {
    if (site !== "landing" || program !== "psgt" || !activeToken()) return;
    const video = document.querySelector("video");
    if (video && !video.paused && !video.muted) track("video_play");
    const offer = document.querySelector('a.checkout[data-cta="vsl"]');
    if (offer && offer.getClientRects().length && getComputedStyle(offer).visibility === "visible") track("offer_view");
  }

  if (site === "landing" && program === "psgt") {
    const video = document.querySelector("video");
    const milestones = new Set();
    video?.addEventListener("timeupdate", () => {
      if (!activeToken() || video.muted || video.paused || !video.duration) return;
      const percent = 100 * video.currentTime / video.duration;
      for (const mark of [25, 50, 75, 100]) {
        if (percent >= mark - 0.5 && !milestones.has(mark)) {
          milestones.add(mark);
          track("video_progress", program, 0, String(mark));
        }
      }
    });
    video?.addEventListener("playing", syncVideo);
    video?.addEventListener("volumechange", syncVideo);
    new MutationObserver(syncVideo).observe(document.body, {attributes: true, attributeFilter: ["class"]});
  }

  function setJourney(value) {
    journey = value;
    save("sessionStorage", journeyKey, value);
    syncLinksAndForm();
  }

  function refreshOnInteraction() {
    syncLinksAndForm();
    if (journey && !activeToken() && site !== "status") {
      setJourney(null);
      if (preference === "accepted") void initialize();
      else showChoices(true);
    }
  }

  function track(stage, eventProgram = program, eventClass = classNumber, detail = "") {
    const token = activeToken();
    if (!token) return;
    void event(token, stage, eventProgram, eventClass, detail).then((response) => {
      if (response?.status === 404 && token === activeToken()) {
        choose(null);
        setJourney(null);
      }
    });
  }

  async function initialize(incoming = null) {
    const version = ++requestVersion;
    const carried = validToken(incoming) ? incoming : null;
    const cached = activeToken();
    let token = carried || cached;
    if (site === "status") return;

    if (token && site === "checkout") {
      pendingToken = token;
      const response = await event(token, "checkout_view", program, classNumber);
      if (version !== requestVersion) return;
      pendingToken = null;
      if (response?.status !== 204) {
        if (response?.status === 404 && cached) {
          if (carried && carried !== cached) {
            void initialize();
            return;
          }
          choose(null);
          setJourney(null);
          return;
        }
        token = null;
        if (cached || response?.status !== 404) {
          if (!preference) showChoices(true);
          return;
        }
      }
    }

    if (!token) {
      if (preference !== "accepted") {
        showChoices(!preference);
        return;
      }
      const response = await send({
        action: "start", program,
        ...(program === "psgt" ? {} : {source: utm("source"), medium: utm("medium"),
          campaign: utm("campaign"), content: utm("content"), referrer: referrerHost()}),
      });
      token = await responseToken(response);
      if (version !== requestVersion) {
        if (validToken(token)) void send({ action: "revoke", token });
        return;
      }
      if (!validToken(token)) return;
    }

    const expiresAt = token === cached ? journey.expiresAt : Date.now() + journeyAge;
    setJourney({ token, expiresAt, inherited: !preference });
    syncVideo();
    if (!preference && !preferenceOpened && !choices.dataset.partnerConsentPending) showChoices(false);
    if (site === "checkout" && classNumber > 0) track("class_selected");
  }

  preferences.addEventListener("click", () => {
    preferenceOpened = choices.hidden;
    showChoices(preferenceOpened, preferenceOpened);
  });

  choices.querySelector("[data-allow]").addEventListener("click", () => {
    choose("accepted");
    void initialize();
  });

  choices.querySelector("[data-decline]").addEventListener("click", () => {
    const tokens = new Set([activeToken(), pendingToken].filter(Boolean));
    ++requestVersion;
    pendingToken = null;
    choose("declined");
    setJourney(null);
    for (const token of tokens) void send({ action: "revoke", token });
  });

  window.addEventListener("storage", (change) => {
    if (change.key !== preferenceKey) return;
    const choice = storedPreference();
    if (choice === "accepted") return;
    const tokens = new Set([activeToken(), pendingToken].filter(Boolean));
    ++requestVersion;
    pendingToken = null;
    preference = choice;
    setJourney(null);
    showChoices(!preference);
    if (choice === "declined") {
      for (const token of tokens) void send({ action: "revoke", token });
    }
  });

  for (const [link, { funnelProgram, funnelPosition }] of links) {
    function countClick() {
      refreshOnInteraction();
      track("enroll_click", funnelProgram, 0, funnelPosition);
    }
    link.addEventListener("pointerdown", refreshOnInteraction);
    link.addEventListener("focus", refreshOnInteraction);
    link.addEventListener("click", countClick);
    link.addEventListener("auxclick", (click) => {
      if (click.button === 1) countClick();
    });
  }

  if (site === "checkout") {
    formToken?.form?.addEventListener("submit", syncLinksAndForm);
    if (formToken?.form) {
      let submitted = false;
      formToken.form.addEventListener("change", ({target}) => {
        if (program === "psgt" && target.name === "method" && methods.has(target.value)) track("payment_selected", program, 0, target.value);
      });
      formToken.form.addEventListener("submit", (e) => {
        submitted = !e.defaultPrevented;
      });
      window.addEventListener("pageshow", () => { submitted = false; });
      window.addEventListener("pagehide", () => {
        if (!submitted) track("checkout_exit");
      });
    }
    window.addEventListener("cetremer:payment-method-selected", (change) => {
      if (classNumber > 0 && methods.has(change.detail)) {
        refreshOnInteraction();
        track("payment_selected", program, classNumber, change.detail);
      }
    });
  } else if (site === "status" && classNumber > 0) {
    for (const link of document.querySelectorAll("[data-funnel-gateway]")) {
      link.addEventListener("click", () => track("gateway_open"));
      link.addEventListener("auxclick", (click) => {
        if (click.button === 1) track("gateway_open");
      });
    }
  }

  showChoices(!preference && !activeToken() && !validToken(handoff) && site !== "status");
  if (preference !== "declined") void initialize(handoff);
})();
