/* GoMut: ponte de eventos para GTM. Nao instala GA4 ou Pixel diretamente. */
(() => {
  'use strict';
  if (window.GoMutTracking) return;
  const result = document.getElementById('gomut-tracking-result');
  const config = document.querySelector(result ? 'script[data-funnel-site="status"][data-funnel-program]' :
    'script[data-funnel-site="checkout"][data-funnel-program]');
  const optInField = document.querySelector('input[name="partner_opt_in"]');
  if (!config || !['acls', 'pals'].includes(config.dataset.funnelProgram)) return;
  const course = config.dataset.funnelProgram;
  const classId = config.dataset.funnelClass || '';
  const consentKey = 'gomut-google-meta-consent-v1';
  const funnelKey = 'cetremer-funnel-preference-v1';
  const lifetime = 180 * 86400000;
  let enabled = false, loaded = false, opened = false, formStarted = false;
  const sent = new Set();
  window.dataLayer = window.dataLayer || [];
  function gtag() { window.dataLayer.push(arguments); }
  function read(key) {
    for (const area of ['localStorage', 'sessionStorage']) {
      try { const v = JSON.parse(window[area].getItem(key)); if (v && v.expiresAt > Date.now()) return v.choice; } catch (_) {}
    }
    return null;
  }
  function write(choice) {
    const v = JSON.stringify({choice, expiresAt: Date.now() + lifetime});
    try { localStorage.setItem(consentKey, v); return; } catch (_) {}
    try { sessionStorage.setItem(consentKey, v); } catch (_) {}
  }
  function fields(input = {}) {
    const out = {course_id: course, currency: 'BRL'};
    if (classId) out.class_id = String(classId).slice(0, 64);
    for (const k of ['class_id', 'order_id']) if (input[k] != null && /^[A-Za-z0-9_-]{1,100}$/.test(String(input[k]))) out[k] = String(input[k]);
    if (typeof input.value === 'number' && Number.isFinite(input.value) && input.value >= 0) out.value = input.value;
    if (['PIX', 'BOLETO', 'CREDIT_CARD'].includes(input.payment_type)) out.payment_type = input.payment_type;
    return out;
  }
  function emit(name, input, onceKey) {
    if (!enabled || (onceKey && sent.has(onceKey))) return;
    if (onceKey) sent.add(onceKey);
    window.dataLayer.push(Object.assign({event: name}, fields(input)));
  }
  function revoke(persist = true) {
    enabled = false;
    if (optInField) optInField.value = '';
    delete banner.dataset.partnerConsentPending;
    if (persist) write('declined');
    window['ga-disable-G-FHKL3H3G2R'] = true;
    gtag('consent', 'update', {analytics_storage:'denied', ad_storage:'denied', ad_user_data:'denied', ad_personalization:'denied'});
    if (window.fbq) window.fbq('consent', 'revoke');
    window.dataLayer.push({event:'gomut_consent_revoked'});
  }
  function grant() {
    enabled = true;
    if (optInField) optInField.value = 'yes';
    delete banner.dataset.partnerConsentPending;
    write('accepted');
    window['ga-disable-G-FHKL3H3G2R'] = false;
    if (!loaded) {
      loaded = true;
      gtag('consent', 'default', {analytics_storage:'denied', ad_storage:'denied', ad_user_data:'denied', ad_personalization:'denied'});
      gtag('consent', 'update', {analytics_storage:'granted', ad_storage:'granted', ad_user_data:'denied', ad_personalization:'denied'});
      window.dataLayer.push({'gtm.start':Date.now(), event:'gtm.js'});
      const s = document.createElement('script'); s.async = true;
      s.src = 'https://www.googletagmanager.com/gtm.js?id=GTM-5PLL9ZK2';
      document.head.append(s);
    } else {
      gtag('consent', 'update', {analytics_storage:'granted', ad_storage:'granted', ad_user_data:'denied', ad_personalization:'denied'});
      if (window.fbq) window.fbq('consent', 'grant');
    }
    window.dataLayer.push({event:'gomut_consent_granted', course_id:course});
    if (!result && !opened) {opened = true; emit('gomut_begin_checkout', {});}
    if (result) {
      const data = JSON.parse(result.textContent);
      if (data.details_saved) window.GoMutTracking.detailsSaved(data);
      if (data.payment_created) window.GoMutTracking.paymentCreated(data);
    }
  }
  window.GoMutTracking = Object.freeze({
    formStarted() {if (!formStarted && enabled) {formStarted = true; emit('gomut_form_start', {});}},
    detailsSaved(data) {emit('gomut_details_submitted', data, 'details:' + (data?.order_id || classId));},
    paymentSelected(data) {emit('gomut_payment_info', data);},
    paymentCreated(data) {if (data?.order_id) emit('gomut_payment_created', data, 'payment:' + data.order_id);}
  });
  // Primeira interacao: nunca le o valor dos campos.
  document.addEventListener('input', e => {
    if (e.target.matches('input:not([type="hidden"]):not([type="submit"]),select,textarea') && e.target.closest('form')) window.GoMutTracking.formStarted();
  }, true);
  // Evento ja emitido pelo checkout atual; detail contem apenas o metodo.
  window.addEventListener('cetremer:payment-method-selected', e => {
    if (['PIX', 'BOLETO', 'CREDIT_CARD'].includes(e.detail)) window.GoMutTracking.paymentSelected({payment_type:e.detail});
  });
  const banner = document.querySelector('#cetremer-funnel-choices');
  if (!banner) return; // Falha fechada: nenhum GTM se o aviso nao estiver disponivel.
  const paragraph = banner.querySelector('p');
  if (paragraph) paragraph.textContent = 'Com sua permissao, usamos a medicao de jornada da EmergenSimples, Google Analytics e o Pixel da Meta para medir visitas, origem das campanhas e etapas de inscricao. O conteudo dos campos fica fora desta medicao. A jornada interna fica guardada por 90 dias. Voce pode recusar ou mudar a escolha em Preferencias de medicao.';
  banner.querySelector('[data-allow]')?.addEventListener('click', grant);
  banner.querySelector('[data-decline]')?.addEventListener('click', () => revoke());
  window.addEventListener('storage', e => {
    if ([consentKey, funnelKey].includes(e.key) && (read(consentKey) !== 'accepted' || read(funnelKey) !== 'accepted')) revoke(false);
  });
  if (read(consentKey) === 'accepted' && read(funnelKey) === 'accepted') grant();
  else if (!result && !read(consentKey) && read(funnelKey) !== 'declined') {
    banner.dataset.partnerConsentPending = 'yes';
    // O aceite antigo da jornada interna nao autoriza automaticamente Google/Meta.
    banner.hidden = false;
    document.querySelector('.cetremer-funnel-preferences')?.setAttribute('aria-expanded', 'true');
  }
})();
