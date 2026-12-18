(() => {
  'use strict';
  const toggle = document.querySelector('[data-es-complete]');
  if (!toggle) return;

  const preview = document.body.dataset.memberPreview === 'true';
  const list = document.querySelector('[data-es-notes-list]');
  const form = document.querySelector('[data-es-notes]');
  const toast = window.esToast;
  const csrf = form.querySelector('[name=csrfmiddlewaretoken]').value;

  async function post(url, body) {
    const response = await fetch(url, {
      method: 'POST', credentials: 'same-origin', body,
      headers: {'X-CSRFToken': csrf, 'Accept': 'application/json'},
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.message || 'Não foi possível atualizar');
    return data;
  }

  document.addEventListener('lesson-progress-changed', ({detail}) => {
    const done = !!detail.is_completed;
    toggle.setAttribute('aria-pressed', String(done));
    toggle.classList.toggle('es-btn--outline', done);
    toggle.classList.toggle('es-btn--red', !done);
    toggle.querySelector('[data-es-complete-label]').textContent = done ? 'Concluída' : 'Marcar como concluída';
    const current = document.querySelector('.es-side__item[aria-current="true"] .es-dot');
    if (!current) return;
    current.classList.toggle('is-done', done);
    if (done) {
      current.innerHTML = '<svg class="es-ico" role="img" aria-label="Concluída" width="14" height="14"><use href="#i-check"></use></svg>';
    } else {
      current.textContent = current.dataset.number;
    }
    const dots = document.querySelectorAll('.es-side__item .es-dot');
    const count = Array.from(dots).filter(dot => dot.classList.contains('is-done')).length;
    document.querySelector('[data-module-count-label]').textContent = count + ' de ' + dots.length + ' aulas concluídas';
    document.querySelector('[data-module-bar]').style.width = (100 * count / dots.length) + '%';
  });

  document.addEventListener('lesson-tracked', ({detail}) => {
    document.querySelectorAll('[data-watch-pct]').forEach(node => { node.textContent = detail.watched_pct; });
  });
  if (preview) return;

  toggle.addEventListener('click', async () => {
    toggle.disabled = true;
    try {
      const detail = await post(toggle.dataset.esComplete);
      document.dispatchEvent(new CustomEvent('lesson-progress-changed', {detail}));
      toast(detail.is_completed ? 'Aula concluída' : 'Aula marcada como não concluída');
    } catch { toast('Não foi possível atualizar'); }
    finally { toggle.disabled = false; }
  });

  function updateCount() {
    document.querySelector('[data-note-count]').textContent = '(' + list.children.length + ')';
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const submit = form.querySelector('button');
    if (submit.disabled) return;
    const data = new FormData(form);
    const seconds = Math.floor(window.esPlayerTime());
    data.set('position_seconds', seconds);
    submit.disabled = true;
    try {
      const note = await post(form.action, data);
      const item = document.getElementById('es-note-tpl').content.firstElementChild.cloneNode(true);
      item.dataset.editUrl = note.edit_url;
      item.dataset.deleteUrl = note.delete_url;
      item.querySelector('.es-note__text').textContent = note.text;
      item.querySelector('.es-note__at').textContent = Math.floor(note.position_seconds / 60)
        + ':' + String(note.position_seconds % 60).padStart(2, '0');
      list.prepend(item);
      updateCount();
      form.reset();
      toast('Anotação salva');
    } catch { toast('Não foi possível salvar a anotação'); }
    finally { submit.disabled = false; }
  });

  function edit(item) {
    const editButton = item.querySelector('[data-note-edit]');
    const actions = item.querySelector('.es-note__actions');
    const content = item.querySelector('.es-note__text');
    const editor = document.createElement('form');
    editor.className = 'es-note__editor';
    editor.innerHTML = '<textarea class="es-input" name="text" aria-label="Editar anotação" required></textarea>'
      + '<button type="submit" class="es-btn es-btn--red es-btn--sm">Salvar</button> '
      + '<button type="button" class="es-btn es-btn--outline es-btn--sm">Cancelar</button>';
    const textarea = editor.elements.text;
    textarea.value = content.textContent;
    content.hidden = actions.hidden = true;
    item.append(editor);
    textarea.focus();

    function close() {
      editor.remove();
      content.hidden = actions.hidden = false;
      editButton.focus();
    }
    editor.querySelector('[type=button]').addEventListener('click', close);
    editor.addEventListener('submit', async event => {
      event.preventDefault();
      const data = new FormData(editor);
      if (editor.querySelector('[type=submit]').disabled) return;
      Array.from(editor.elements).forEach(el => { el.disabled = true; });
      try {
        const note = await post(item.dataset.editUrl, data);
        content.textContent = note.text;
        close();
        toast('Anotação salva');
      } catch {
        Array.from(editor.elements).forEach(el => { el.disabled = false; });
        textarea.focus();
        toast('Não foi possível salvar a anotação');
      }
    });
  }

  list.addEventListener('click', async event => {
    const button = event.target.closest('button');
    const item = event.target.closest('.es-note');
    if (!button || !item) return;
    if (button.hasAttribute('data-note-edit')) { edit(item); return; }
    if (!button.hasAttribute('data-note-delete')) return;
    if (!button.hasAttribute('data-confirm')) {
      button.dataset.confirm = 'true';
      button.textContent = 'Confirmar exclusão';
      button.addEventListener('blur', () => {
        delete button.dataset.confirm;
        button.textContent = 'Excluir';
      }, {once: true});
      return;
    }
    button.disabled = true;
    item.querySelector('[data-note-edit]').disabled = true;
    try {
      await post(item.dataset.deleteUrl);
      const next = item.nextElementSibling || item.previousElementSibling;
      item.remove();
      updateCount();
      (next ? next.querySelector('[data-note-edit]') : form.elements.text).focus();
      toast('Anotação excluída');
    } catch {
      button.disabled = false;
      item.querySelector('[data-note-edit]').disabled = false;
      toast('Não foi possível excluir a anotação');
    }
  });
})();
