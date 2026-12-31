// Book details form: save, tags, lists, lending. Event delegation, so it also works inside the scan modal.
(function () {
  const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

  async function post(url, data) {
    const fd = data instanceof FormData ? data : new FormData();
    if (!(data instanceof FormData)) for (const [k, v] of Object.entries(data || {})) fd.append(k, v);
    const r = await fetch(url, { method: 'POST', body: fd, headers: { Accept: 'application/json' } });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(body.error || 'Something went wrong.');
    return body;
  }

  const bookId = (el) => el.closest('.book-details').dataset.book;
  const setState = (form, text, cls = 'text-muted') => {
    const s = form.querySelector('.save-state');
    if (s) { s.className = `small save-state ${cls}`; s.textContent = text; }
  };

  async function save(form) {
    setState(form, 'Saving…');
    try {
      await post(form.action, new FormData(form));
      form.dataset.dirty = '';
      setState(form, 'Saved', 'text-success');
      window.hauslib.changed = true;
    } catch (e) {
      setState(form, e.message, 'text-danger');
      throw e;
    }
  }

  function renderTags(details, tags) {
    details.querySelector('.tag-list').innerHTML = tags.map(t => `
      <span class="badge tag-${esc(t.color)} d-inline-flex align-items-center">${esc(t.name)}
        <button type="button" class="btn-close btn-close-white ms-1" style="font-size: 0.5rem;" data-tag-remove="${esc(t.name)}" aria-label="Remove tag"></button>
      </span>`).join('');
  }

  async function addTag(wrap) {
    const input = wrap.querySelector('[data-tag-input]');
    const name = input.value.trim();
    if (!name) return;
    const details = wrap.closest('.book-details');
    const data = await post(`/api/book/${details.dataset.book}/tags`, { tag_name: name, color: wrap.querySelector('[data-tag-color]').value });
    input.value = '';
    renderTags(details, data.tags);
    window.hauslib.changed = true;
  }

  document.addEventListener('input', (e) => {
    const form = e.target.closest('.book-form');
    if (!form) return;
    form.dataset.dirty = '1';
    setState(form, 'Unsaved changes');
  });

  document.addEventListener('change', async (e) => {
    const t = e.target;
    if (t.matches('.book-form [name="status"]')) {
      const fin = t.form.querySelector('[name="finished_date"]');
      if (t.value === 'read' && !fin.value) fin.value = new Date().toLocaleDateString('en-CA');
      if (t.value !== 'read') fin.value = '';
    }
    if (t.matches('[data-shelf-toggle]')) {
      try {
        await post(`/api/book/${bookId(t)}/shelf`, { shelf_id: t.dataset.shelfToggle, on: t.checked ? '1' : '0' });
        window.hauslib.changed = true;
      } catch (err) { t.checked = !t.checked; alert(err.message); }
    }
  });

  function renderLoan(id, html) {
    document.querySelectorAll(`.loan-section[data-loan-book="${id}"]`).forEach(el => { el.outerHTML = html; });
    window.hauslib.changed = true;
  }

  async function returnBook(id) {
    const data = await post(`/api/book/${id}/return`, {});
    renderLoan(id, data.html);
    document.querySelectorAll(`.loan-banner [data-loan-return="${id}"]`).forEach(b => {
      b.closest('.loan-banner').outerHTML = `<div class="alert alert-success py-2 small mb-3"><i class="bi bi-box-arrow-in-down-left me-1"></i>Returned from ${esc(data.borrower)}.</div>`;
    });
  }

  document.addEventListener('submit', async (e) => {
    const lend = e.target.closest('.loan-form');
    if (lend) {
      e.preventDefault();
      const id = lend.closest('.loan-section').dataset.loanBook;
      try {
        renderLoan(id, (await post(`/api/book/${id}/lend`, new FormData(lend))).html);
      } catch (err) { lend.querySelector('.loan-error').textContent = err.message; }
    }
  });

  document.addEventListener('submit', (e) => {
    const form = e.target.closest('.book-form');
    if (!form) return;
    e.preventDefault();
    save(form).catch(() => {});
  });

  document.addEventListener('click', async (e) => {
    const rm = e.target.closest('[data-tag-remove]');
    if (rm) {
      const details = rm.closest('.book-details');
      const data = await post(`/api/book/${details.dataset.book}/tags`, { action: 'remove', tag_name: rm.dataset.tagRemove });
      renderTags(details, data.tags);
      window.hauslib.changed = true;
    }
    const add = e.target.closest('[data-tag-add]');
    if (add) addTag(add.closest('.tag-add')).catch(err => alert(err.message));
    const ret = e.target.closest('[data-loan-return]');
    if (ret) {
      returnBook(ret.dataset.loanReturn).catch(err => alert(err.message));
    }
    const del = e.target.closest('[data-loan-delete]');
    if (del && confirm('Delete this lending entry?')) {
      try {
        const id = del.closest('.loan-section').dataset.loanBook;
        renderLoan(id, (await post(`/api/loan/${del.dataset.loanDelete}/delete`, {})).html);
      } catch (err) { alert(err.message); }
    }
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && e.target.matches('[data-tag-input]')) {
      e.preventDefault();
      addTag(e.target.closest('.tag-add')).catch(err => alert(err.message));
    }
  });

  window.hauslib = Object.assign(window.hauslib || {}, {
    esc,
    post,
    changed: false,
    // Called before each new scan, so whatever is on screen is kept
    saveDirty(root = document) {
      return Promise.all([...root.querySelectorAll('.book-form[data-dirty="1"]')].map(f => save(f).catch(() => {})));
    },
  });
})();
