(() => {
  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function readJSON(id) {
    const script = document.getElementById(id);
    return script ? JSON.parse(script.textContent) : null;
  }

  function notifyChange(node) {
    node.dispatchEvent(new Event('change', {bubbles: true}));
  }

  function button(label, className, onClick) {
    const control = element('button', className, label);
    control.type = 'button';
    control.addEventListener('click', onClick);
    return control;
  }

  function sectionOrder(form) {
    const list = form.querySelector('[data-lp-sections]');
    form.querySelector('.gp-savebar').hidden = true;
    const originalRows = [...list.querySelectorAll('[data-lp-row]')];
    const announcement = form.querySelector('[data-lp-announcement]');
    let dragged;

    function refresh() {
      const rows = list.querySelectorAll('[data-lp-row]:not([data-lp-fixed])');
      rows.forEach((row, i) => {
        row.querySelector('[data-lp-sort-controls]').hidden = false;
        row.querySelector('[data-lp-move="up"]').disabled = i === 0;
        row.querySelector('[data-lp-move="down"]').disabled = i === rows.length - 1;
        row.classList.toggle('is-hidden', !row.querySelector('[name="visible"]').checked);
      });
    }

    function moved(row) {
      refresh();
      announcement.textContent = `${row.dataset.lpLabel}: posição ${[...list.children].indexOf(row) + 1}.`;
      notifyChange(list);
    }

    form.addEventListener('gp:reset', () => {
      list.append(...originalRows);
      refresh();
    });
    list.addEventListener('change', refresh);
    list.addEventListener('click', (event) => {
      const control = event.target.closest('[data-lp-move]');
      if (!control) return;
      const row = control.closest('[data-lp-row]');
      if (control.dataset.lpMove === 'up') row.previousElementSibling.before(row);
      else row.nextElementSibling.after(row);
      moved(row);
      (control.disabled ? row.querySelector('[data-lp-move]:not(:disabled)') : control)?.focus();
    });
    list.addEventListener('dragstart', (event) => {
      if (!event.target.closest('[draggable="true"]')) return;
      dragged = event.target.closest('[data-lp-row]');
      event.dataTransfer.setData('text/plain', dragged.dataset.lpLabel);
      event.dataTransfer.effectAllowed = 'move';
    });
    list.addEventListener('dragover', (event) => {
      if (!dragged || !event.target.closest('[data-lp-row]:not([data-lp-fixed])')) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = 'move';
    });
    list.addEventListener('drop', (event) => {
      const row = event.target.closest('[data-lp-row]:not([data-lp-fixed])');
      if (!dragged || !row || dragged === row) return;
      event.preventDefault();
      const rect = row.getBoundingClientRect();
      if (event.clientY < rect.top + rect.height / 2) row.before(dragged);
      else row.after(dragged);
      moved(dragged);
    });
    list.addEventListener('dragend', () => { dragged = null; });
    refresh();
  }

  function editor(form) {
    const initial = readJSON('landing-editor-data');
    const section = form.dataset.section.split(':')[0];
    let fields = window.landingEditorFields[section];
    if (!fields) return;
    if (section === 'family' && new URLSearchParams(location.search).get('grupo') === 'turmas') {
      fields = [...fields.slice(-1), ...fields.slice(0, -1)];
    }
    const courseOptions = readJSON('landing-course-options') || [];
    const materialOptions = readJSON('landing-material-options') || [];
    const mediaOptions = readJSON('landing-media-options') || [];
    const host = form.querySelector('[data-lp-fields]');
    const readOnly = form.dataset.readonly === 'true';
    let draft;

    function option(value, label) {
      const node = element('option', '', label);
      node.value = value;
      return node;
    }

    function select(options, current, placeholder, keepUnknown = true) {
      const control = element('select', 'gp-select');
      if (placeholder !== undefined) control.append(option('', placeholder));
      for (const [value, label] of options) control.append(option(value, label));
      if (current != null && current !== '' && !options.some(([value]) => String(value) === String(current)) && keepUnknown) {
        control.append(option(current, 'Seleção anterior indisponível'));
      }
      if (current != null) control.value = current;
      return control;
    }

    function renderMedia(field, value, write, locked) {
      const wrapper = element('div', 'gp-file lp-ed-media');
      const preview = element('div', 'lp-ed-media__img');
      const body = element('div', 'lp-ed-media__body');
      const caption = element('label', 'gp-label', field.label);
      const library = mediaOptions.filter((item) => !item.kind || item.kind === field.kind);
      const original = value;
      const assetName = typeof original?.url === 'string' && original.url.match(/^\/?static\/landing\/img\/([a-z0-9._-]+)$/i)?.[1];
      const options = library.map(({id, label}) => [id, label]);
      if (assetName) options.unshift(['original', 'Arquivo original da página']);
      const control = select(options, original?.media_id || (assetName ? 'original' : ''), 'Sem mídia selecionada');
      control.disabled = locked;
      caption.append(control);
      body.append(caption);
      const link = element('a', 'gp-link', 'Abrir biblioteca de mídias');
      link.href = form.dataset.mediaUrl;
      if (!locked) body.append(link);

      function refreshPreview() {
        const selected = Number(control.value);
        const url = control.value === 'original' ? `${form.dataset.staticUrl}${assetName}` :
          library.some(({id}) => Number(id) === selected) ? form.dataset.mediaFileUrl.replace('/0/', `/${selected}/`) : '';
        preview.replaceChildren();
        if (url && field.kind === 'image') {
          const photo = element('img');
          photo.src = url;
          photo.alt = '';
          photo.loading = 'lazy';
          preview.append(photo);
          preview.hidden = false;
        } else {
          preview.hidden = true;
        }
      }

      control.addEventListener('change', () => {
        write(control.value === 'original' ? original : control.value ? {media_id: Number(control.value)} : null);
        refreshPreview();
      });
      refreshPreview();
      wrapper.append(preview, body);
      return wrapper;
    }

    function renderList(field, value, write, locked) {
      const wrapper = element('fieldset', 'lp-ed-repeatable');
      if (field.id) wrapper.id = field.id;
      wrapper.append(element('legend', '', field.label));
      const list = element('div', 'gp-stack lp-ed-items');
      const items = Array.isArray(value) ? value : [];
      const expanded = new Set();
      const add = button(`Adicionar ${field.itemLabel}`, 'btn btn--sm', () => {
        items.push(field.item ? (field.item.type === 'media' ? null : '') : {});
        expanded.add(items.length - 1);
        update(items.length - 1);
      });

      function update(index) {
        write(items);
        renderItems();
        notifyChange(wrapper);
        (list.children[index]?.querySelector('summary') || add).focus();
      }

      function renderItems() {
        list.replaceChildren();
        if (!items.length) list.append(element('p', 'gp-help', 'Nenhum item no rascunho.'));
        items.forEach((item, index) => {
          const row = element('details', 'lp-ed-item');
          row.open = expanded.has(index) || locked;
          const label = field.labels?.[index] || item?.name || item?.title || item?.question || item?.code || item?.who || `${field.itemLabel} ${index + 1}`;
          row.append(element('summary', '', label));
          row.addEventListener('toggle', () => {
            if (!list.contains(row)) return;
            if (row.open) expanded.add(index);
            else expanded.delete(index);
          });
          const body = element('div', 'gp-stack lp-ed-item__body');
          const updateItem = (next) => { items[index] = next; write(items); };
          if (field.item) body.append(renderField(field.item, item, updateItem, locked));
          else renderFields(body, field.fields, item || {}, updateItem, locked);
          if (!locked) {
            const actions = element('div', 'gp-actions');
            for (const [delta, direction] of [[-1, 'cima'], [1, 'baixo']]) {
              const to = index + delta;
              const move = button(`Mover para ${direction}`, 'btn btn--sm', () => {
                [items[index], items[to]] = [items[to], items[index]];
                expanded.add(to);
                update(to);
              });
              move.disabled = to < 0 || to >= items.length;
              actions.append(move);
            }
            actions.append(button('Remover', 'btn btn--sm', () => {
              items.splice(index, 1);
              expanded.clear();
              update(Math.min(index, items.length - 1));
            }));
            body.append(actions);
          }
          row.append(body);
          list.append(row);
        });
        add.disabled = Boolean(field.limit && items.length >= field.limit);
      }

      renderItems();
      wrapper.append(list);
      if (!locked) wrapper.append(add);
      return wrapper;
    }

    function renderField(field, value, write, locked, data) {
      if (field.type === 'media') return renderMedia(field, value, write, locked);
      if (field.type === 'list') return renderList(field, value, write, locked);
      if (field.type === 'group') {
        const group = element('fieldset', 'lp-ed-group');
        group.append(element('legend', '', field.label));
        renderFields(group, field.fields, value || {}, write, locked);
        return group;
      }

      const type = field.type || 'text';
      const label = element('label', type === 'checkbox' ? 'gp-check' : 'gp-label', field.label);
      let control;
      if (type === 'select') {
        control = select(field.choices, value);
      } else if (type === 'course') {
        const legacySlug = data.course_slug;
        const options = courseOptions.map(({id, label: name}) => [id, name]);
        if (legacySlug) options.unshift(['legacy', `Vínculo anterior: ${legacySlug}`]);
        control = select(options, value || (legacySlug ? 'legacy' : ''), 'Selecione um curso');
        control.addEventListener('change', () => {
          if (control.value === 'legacy') {
            data.course_slug = legacySlug;
            write(null);
          } else delete data.course_slug;
        });
      } else if (type === 'material') {
        control = select([], null, 'Sem material específico');
        control.dataset.lpMaterial = '';
        const refresh = (current) => {
          const choices = materialOptions.filter((item) => Number(item.course_id) === Number(data.course_id));
          control.replaceChildren(option('', 'Sem material específico'), ...choices.map(({id, kind, label: name}) =>
            option(`${kind}:${id}`, `${name} · ${kind === 'lesson' ? 'Aula' : 'Curso'}`)));
          if (current) {
            if (!choices.some(({id, kind}) => `${kind}:${id}` === current)) control.append(option(current, 'Material anterior indisponível'));
            control.value = current;
          }
        };
        refresh(value ? `${data.material_kind || 'course'}:${value}` : '');
        label.addEventListener('lp:course', () => { refresh(''); delete data.material_kind; write(null); });
      } else if (type === 'textarea') {
        control = element('textarea', 'gp-textarea');
        control.rows = field.max > 300 ? 4 : 2;
        control.value = value ?? '';
      } else {
        control = element('input', type === 'checkbox' ? '' : 'gp-input');
        control.type = type;
        if (type === 'checkbox') control.checked = value ?? field.defaultValue;
        else control.value = value ?? '';
      }

      if (field.max) control.maxLength = field.max;
      control.disabled = locked;
      if (type === 'checkbox') label.prepend(control);
      else label.append(control);
      if (field.max || field.help) {
        const helper = element('span', 'gp-help lp-ed-help', field.help);
        if (field.max) {
          const count = element('span', 'lp-ed-help__count');
          const update = () => { count.textContent = `${control.value.length}/${field.max}`; };
          control.addEventListener('input', update);
          update();
          helper.append(count);
        }
        label.append(helper);
      }

      control.addEventListener('input', () => {
        if (type === 'course' && control.value === 'legacy') return;
        if (type === 'checkbox') write(control.checked);
        else if (type === 'course') write(control.value ? Number(control.value) : null);
        else if (type === 'material') {
          const [kind, id] = control.value.split(':');
          if (kind) data.material_kind = kind;
          else delete data.material_kind;
          write(id ? Number(id) : null);
        }
        else write(control.value);
      });
      if (type === 'course') control.addEventListener('change', () => {
        label.parentElement.querySelector('[data-lp-material]')?.parentElement.dispatchEvent(new Event('lp:course'));
      });
      return label;
    }

    function renderFields(container, descriptors, data, sync, locked) {
      for (const field of descriptors) {
        const write = (value) => { data[field.key] = value; sync(data); };
        const fieldLocked = field.locked && form.dataset.admin !== 'true';
        if (fieldLocked) container.append(element('p', 'lp-ed-locked', `${field.label} · edição só por administrador`));
        container.append(renderField(field, data[field.key], write, locked || fieldLocked, data));
      }
    }

    function render() {
      draft = initial == null ? {} : JSON.parse(JSON.stringify(initial));
      host.replaceChildren();
      if (section === 'nav' && Array.isArray(draft)) {
        host.append(renderList(fields[0], draft, (value) => { draft = value; }, readOnly));
      } else renderFields(host, fields, draft, () => {}, readOnly);
    }

    form.addEventListener('gp:reset', render);
    form.addEventListener('submit', (event) => {
      if (readOnly) event.preventDefault();
      else form.elements.content.value = JSON.stringify(draft);
    });
    render();
    const saveBar = form.querySelector('.gp-savebar');
    if (saveBar) saveBar.hidden = true;
    form.hidden = false;
    const anchor = document.getElementById(location.hash.slice(1));
    if (anchor && host.contains(anchor)) anchor.scrollIntoView();
  }

  function filterLibrary(library) {
    const filters = library.querySelector('[data-lp-library-controls]');
    if (!filters) return;
    const search = library.querySelector('[data-lp-media-search]');
    const kind = library.querySelector('[data-lp-media-kind]');
    const items = [...library.querySelectorAll('[data-lp-tile]')];
    const empty = library.querySelector('[data-lp-media-empty]');
    const normalize = (value) => value.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLowerCase();
    function filter() {
      const query = normalize(search.value.trim());
      for (const item of items) {
        item.hidden = Boolean(kind.value && item.dataset.kind !== kind.value) || !normalize(item.dataset.search).includes(query);
      }
      empty.hidden = items.some((item) => !item.hidden);
    }
    search.addEventListener('input', filter);
    kind.addEventListener('change', filter);
    filters.hidden = false;
  }

  function focalPoint(form) {
    const photo = form.closest('section').querySelector('.lp-ed-media-detail img');
    if (!photo) return;
    function update() {
      const x = form.elements.focal_x.valueAsNumber;
      const y = form.elements.focal_y.valueAsNumber;
      if (Number.isFinite(x) && Number.isFinite(y)) photo.style.objectPosition = `${x}% ${y}%`;
    }
    form.addEventListener('input', update);
    update();
  }

  document.querySelectorAll('[data-lp-order]').forEach(sectionOrder);
  document.querySelectorAll('[data-lp-editor]').forEach(editor);
  document.querySelectorAll('[data-lp-library]').forEach(filterLibrary);
  document.querySelectorAll('[data-lp-media-detail]').forEach(focalPoint);
})();
