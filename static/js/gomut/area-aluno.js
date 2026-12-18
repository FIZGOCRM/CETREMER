/* Emergensimples — área do aluno (redesign dez/2026)
   Script único, sem dependências. Tudo funciona sem JS (links e formulários reais);
   o script só melhora: paginação das fileiras, menus, modal com link próprio,
   abas, minha lista, conclusão, anotações e toasts.
   CSRF: lê o primeiro [name=csrfmiddlewaretoken] da página (inclua {% csrf_token %} no layout). */
(() => {
  'use strict';
  const root = document.querySelector('.es');
  if (!root) return;
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const csrf = () => ($('[name=csrfmiddlewaretoken]') || {}).value || '';

  async function post(url, body) {
    const res = await fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'X-CSRFToken': csrf(), 'Accept': 'application/json', ...(body instanceof FormData ? {} : { 'Content-Type': 'application/json' }) },
      body: body instanceof FormData ? body : JSON.stringify(body || {})
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw Object.assign(new Error(data.message || 'Falha'), { data });
    return data;
  }

  /* ------------------------------------------------------------ toast */
  let toastTimer;
  function toast(msg) {
    let el = $('.es-toast');
    if (!el) {
      el = document.createElement('div');
      el.className = 'es-toast'; el.setAttribute('role', 'status');
      el.innerHTML = '<svg class="es-ico" aria-hidden="true"><use href="#i-check"></use></svg><span></span>';
      root.appendChild(el);
    }
    el.querySelector('span').textContent = msg;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 2600);
  }
  window.esToast = toast;

  /* --------------------------------------------- cabeçalho sólido ao rolar */
  const hdr = $('.es-hdr');
  if (hdr) {
    const onScroll = () => hdr.classList.toggle('is-solid', scrollY > 10);
    addEventListener('scroll', onScroll, { passive: true }); onScroll();
  }

  /* --------------------------------------------------- menus suspensos
     <button data-es-pop aria-controls="painel-id" aria-expanded="false"> + <div id="painel-id" class="es-panel" hidden> */
  let openPop = null;
  function closePop(focusBack) {
    if (!openPop) return;
    openPop.btn.setAttribute('aria-expanded', 'false');
    openPop.panel.hidden = true;
    if (focusBack) openPop.btn.focus();
    openPop = null;
  }
  $$('[data-es-pop]').forEach((btn) => {
    const panel = document.getElementById(btn.getAttribute('aria-controls'));
    if (!panel) return;
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const wasOpen = openPop && openPop.btn === btn;
      closePop(false);
      if (wasOpen) return;
      btn.setAttribute('aria-expanded', 'true'); panel.hidden = false;
      openPop = { btn, panel };
      const first = panel.querySelector('a, button'); if (first) first.focus({ preventScroll: true });
    });
  });
  document.addEventListener('click', (e) => { if (openPop && !openPop.panel.contains(e.target)) closePop(false); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closePop(true); });
  $$('[data-es-read-all]').forEach((b) => b.addEventListener('click', async () => {
    b.disabled = true;
    try {
      await post(b.dataset.esReadAll);
      $$('.es-notif.is-new').forEach(notice => notice.classList.remove('is-new'));
      $$('.es-count, [data-es-unread-label]').forEach(label => label.remove());
      const trigger = $('[data-es-pop="notif"]');
      trigger.setAttribute('aria-label', 'Notificações');
      trigger.focus();
      b.hidden = true;
      const form = $('[data-es-read-all-form]');
      if (form) form.hidden = true;
      toast('Notificações marcadas como lidas');
    } catch {
      b.disabled = false;
      toast('Não foi possível marcar agora');
    }
  }));

  /* ------------------------------------------------------ fileiras paginadas
     <section class="es-rail" data-es-rail> … .es-rail__track … .es-rail__btn--prev/--next */
  $$('[data-es-rail]').forEach((rail) => {
    const track = $('.es-rail__track', rail);
    const prev = $('.es-rail__btn--prev', rail), next = $('.es-rail__btn--next', rail);
    if (!track || !prev || !next) return;
    let page = 0;
    const perPage = () => parseInt(getComputedStyle(rail).getPropertyValue('--n'), 10) || 5;
    const pages = () => Math.max(1, Math.ceil(track.children.length / perPage()));
    function render() {
      page = Math.min(page, pages() - 1);
      track.style.transform = page ? `translateX(calc(${-page} * (100% + var(--gap))))` : '';
      prev.disabled = page === 0; next.disabled = page >= pages() - 1;
      [...track.children].forEach((card, i) => {
        const visible = Math.floor(i / perPage()) === page;
        card.inert = !visible && innerWidth >= 900;
      });
    }
    prev.addEventListener('click', () => { page -= 1; render(); });
    next.addEventListener('click', () => { page += 1; render(); });
    addEventListener('resize', render);
    render();
  });

  /* -------------------------------------------- modal de detalhes (?detalhe=slug)
     <dialog class="es-sheet" id="detalhe-<slug>"> pré-renderizado por curso.
     Gatilhos: <a href="?detalhe=<slug>" data-es-sheet="<slug>"> (sem JS, a view abre o modal pelo parâmetro). */
  let sheetTrigger = null;
  function selectModule(dialog, value) {
    const select = dialog.querySelector('[data-es-module-select]');
    if (!select || !select.options.length) return;
    const options = [...select.options];
    select.value = options.some(option => option.value === value) ? value : dialog.dataset.defaultModule;
    $$('ol[data-es-module]', dialog).forEach(list => { list.hidden = list.dataset.esModule !== select.value; });
  }
  function syncSheet() {
    const params = new URL(location.href).searchParams;
    const slug = params.get('detalhe');
    const dialog = slug && document.getElementById('detalhe-' + slug);
    $$('dialog.es-sheet[open]').forEach(other => {
      if (other !== dialog) other.close();
    });
    if (!dialog) return;
    selectModule(dialog, params.get('modulo'));
    if (!dialog.open) {
      dialog.showModal();
      dialog.scrollTop = 0;
    }
  }
  function dismissSheet(dialog) {
    dialog.close();
    if (sheetTrigger && sheetTrigger.isConnected) sheetTrigger.focus({preventScroll: true});
    if (history.state?.esSheet) {
      history.back();
    } else {
      const url = new URL(location.href);
      url.searchParams.delete('detalhe');
      url.searchParams.delete('modulo');
      history.replaceState(history.state, '', url);
    }
  }
  $$('[data-es-sheet]').forEach(link => link.addEventListener('click', event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey ||
        !document.getElementById('detalhe-' + link.dataset.esSheet)) return;
    event.preventDefault();
    closePop(false);
    sheetTrigger = link;
    const url = new URL(location.href);
    url.searchParams.set('detalhe', link.dataset.esSheet);
    if (link.hasAttribute('data-es-module')) url.searchParams.set('modulo', link.dataset.esModule);
    else url.searchParams.delete('modulo');
    history.pushState({ ...history.state, esSheet: true }, '', url);
    syncSheet();
  }));
  $$('dialog.es-sheet').forEach(dialog => {
    // Upgrade the server-rendered, nonmodal deep link into a native modal.
    if (dialog.open) dialog.close();
    dialog.addEventListener('cancel', event => { event.preventDefault(); dismissSheet(dialog); });
    dialog.querySelector('[data-es-close]').addEventListener('click', event => {
      event.preventDefault();
      dismissSheet(dialog);
    });
    dialog.addEventListener('click', event => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right ||
          event.clientY < rect.top || event.clientY > rect.bottom) dismissSheet(dialog);
    });
    const select = dialog.querySelector('[data-es-module-select]');
    if (select) select.addEventListener('change', () => {
      selectModule(dialog, select.value);
      const url = new URL(location.href);
      url.searchParams.set('modulo', select.value);
      history.replaceState(history.state, '', url);
    });
  });
  addEventListener('popstate', syncSheet);
  syncSheet();

  document.querySelector('[data-es-live-reminder]')?.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = form.querySelector('button');
    button.disabled = true;
    try {
      const response = await fetch(form.action, {
        method: 'POST', body: new FormData(form), credentials: 'same-origin',
        headers: { 'X-Requested-With': 'XMLHttpRequest' }
      });
      if (!response.ok) throw new Error();
      const {active} = await response.json();
      button.querySelector('span').textContent = active ? 'Lembrete ativo' : 'Me lembrar';
      button.setAttribute('aria-pressed', active);
    } catch { toast('Não foi possível atualizar o lembrete'); }
    finally { button.disabled = false; }
  });

  /* ------------------------------------------------------------- abas
     role=tablist > role=tab[aria-controls]; painéis inativos com inert (não hidden: base.css força display:none !important) */
  $$('[role=tablist][data-es-tabs]').forEach((list) => {
    const tabs = $$('[role=tab]', list);
    function select(tab, focus, updateHash = true) {
      tabs.forEach((t) => {
        const on = t === tab;
        t.setAttribute('aria-selected', on); t.tabIndex = on ? 0 : -1;
        const panel = document.getElementById(t.getAttribute('aria-controls'));
        if (panel) panel.inert = !on;
      });
      if (focus) tab.focus();
      if (updateHash) history.replaceState(history.state, '', '#' + tab.getAttribute('aria-controls'));
    }
    tabs.forEach((t, i) => {
      t.addEventListener('click', () => select(t));
      t.addEventListener('keydown', (e) => {
        const d = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
        if (d) { e.preventDefault(); select(tabs[(i + d + tabs.length) % tabs.length], true); }
      });
    });
    const fromHash = tabs.find((t) => '#' + t.getAttribute('aria-controls') === location.hash);
    select(fromHash || tabs.find((t) => t.getAttribute('aria-selected') === 'true') || tabs[0], false, false);
  });

  /* -------------------------------------------------------- minha lista
     <button class="es-rb es-save" data-es-save="{% url 'lesson_reaction' lesson.id 'saved' %}" aria-pressed="true|false"> */
  document.addEventListener('click', async (e) => {
    const btn = e.target.closest('[data-es-save]');
    if (!btn || btn.disabled) return;
    e.preventDefault(); e.stopPropagation();
    const want = btn.getAttribute('aria-pressed') !== 'true';
    btn.disabled = true;
    btn.setAttribute('aria-pressed', want);
    try {
      const r = await post(btn.dataset.esSave, { active: want });
      $$(`[data-es-save="${btn.dataset.esSave}"]`).forEach((b) => {
        b.setAttribute('aria-pressed', r.active);
        b.setAttribute('aria-label', r.active ? 'Tirar da minha lista' : 'Adicionar à minha lista');
        const label = b.querySelector('[data-es-save-label]'); if (label) label.textContent = r.active ? 'Na minha lista' : 'Minha lista';
      });
      toast(r.active ? 'Adicionada à minha lista' : 'Removida da minha lista');
      const card = btn.closest('[data-es-remove-on-unsave]');
      if (!r.active && card) {
        const adjacent = card.nextElementSibling || card.previousElementSibling;
        card.remove();
        const grid = $('[data-es-saved-grid]');
        const count = grid.children.length;
        grid.hidden = !count;
        const empty = $('[data-es-list-empty]');
        empty.hidden = !!count;
        $('[data-es-list-count]').textContent = count ? count + (count === 1
          ? ' aula guardada para assistir depois.' : ' aulas guardadas para assistir depois.')
          : 'Aulas que você guardar aparecem aqui.';
        (adjacent?.querySelector('a') || empty.querySelector('a'))?.focus();
      }
    } catch { btn.setAttribute('aria-pressed', !want); toast('Não foi possível salvar agora'); }
    finally { btn.disabled = false; }
  });

  /* ------------------------------------------------ busca com resultados ao digitar
     <form data-es-search> GET; o servidor devolve a página toda; trocamos só [data-es-results] */
  $$('form[data-es-search]').forEach((form) => {
    const input = $('input[name=q]', form);
    let timer, controller;
    if (!input) return;
    input.addEventListener('input', () => {
      clearTimeout(timer);
      controller?.abort();
      timer = setTimeout(async () => {
        controller = new AbortController();
        const signal = controller.signal;
        const u = new URL(form.action, location.href);
        const term = input.value.trim();
        if (term) u.searchParams.set('q', term);
        try {
          const response = await fetch(u, { credentials: 'same-origin', signal });
          if (!response.ok) throw new Error();
          const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
          const fresh = doc.querySelector('[data-es-results]');
          if (signal.aborted) return;
          if (!fresh) throw new Error();
          $('[data-es-results]').replaceWith(fresh);
          document.querySelectorAll('[data-es-suggestions] a').forEach((chip) => {
            if (chip.textContent.toLocaleLowerCase() === term.toLocaleLowerCase()) chip.setAttribute('aria-current', 'true');
            else chip.removeAttribute('aria-current');
          });
          history.replaceState({}, '', u);
        } catch (error) {
          if (!signal.aborted) toast('Não foi possível atualizar a busca. Pressione Enter para tentar novamente.');
        }
      }, 350);
    });
  });

})();
