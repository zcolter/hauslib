// Scan flow: owned book -> its details; new book -> added, then its details form.
(function () {
  const modalEl = document.getElementById('scanModal');
  if (!modalEl) return;
  const { esc, post } = window.hauslib;
  const modal = bootstrap.Modal.getOrCreateInstance(modalEl);
  const form = document.getElementById('scanForm');
  const input = document.getElementById('scanInput');
  const shelf = document.getElementById('scanShelf');
  const quick = document.getElementById('scanQuickAdd');
  const result = document.getElementById('scanResult');
  const log = document.getElementById('scanLog');
  const ISBN_RE = /^(97[89])?\d{9}[\dXx]$/;
  let seq = 0;

  try { quick.checked = localStorage.getItem('hauslib.quickAdd') === '1'; } catch (e) {}
  quick.addEventListener('change', () => {
    try { localStorage.setItem('hauslib.quickAdd', quick.checked ? '1' : '0'); } catch (e) {}
  });

  // No auto-focus on touch screens: the keyboard would cover the camera
  modalEl.addEventListener('shown.bs.modal', () => {
    if (matchMedia('(pointer: fine)').matches && !result.querySelector('.book-form')) input.focus();
  });
  modalEl.addEventListener('hidden.bs.modal', async () => {
    await window.hauslib.saveDirty(result);
    if (window.hauslib.changed) location.reload();
  });

  const shelfName = () => shelf.options[shelf.selectedIndex].text;
  const logLine = (icon, cls, text) => log.insertAdjacentHTML('afterbegin', `<li class="${cls}"><i class="bi ${icon} me-1"></i>${esc(text)}</li>`);
  const notice = (cls, html) => `<div class="alert alert-${cls} py-2 small mb-3">${html}</div>`;

  async function showPanel(id, banner, addedTo) {
    const r = await fetch(`/api/book/${id}/panel` + (addedTo ? `?added=${addedTo}` : ''));
    if (!r.ok) throw new Error('Could not load the book.');
    result.innerHTML = banner + await r.text();
  }

  async function add(book, forceNew) {
    const data = await post('/api/add', {
      isbn: book.isbn || '', title: book.title, author: book.author, genre: book.genre || '',
      cover_url: book.cover_url || '', shelf_id: shelf.value, added_via: 'scan', force_new: forceNew ? '1' : '',
    });
    if (!data.already) window.hauslib.changed = true;
    return data;
  }

  async function addAndShow(book, forceNew) {
    const data = await add(book, forceNew);
    if (data.already) return showPanel(data.id, notice('warning', `Already on ${esc(shelfName())}.`));
    logLine('bi-check-circle', 'text-success', `${book.title} added to ${shelfName()}`);
    return showPanel(data.id, notice('success', `<i class="bi bi-check-circle me-1"></i>Added to ${esc(shelfName())}. Fill in the details, or just scan the next book.`), shelf.value);
  }

  // A lent book coming back: offer to mark it returned right away
  function ownedBanner(owned) {
    const loan = owned.loan;
    if (!loan) return notice('warning', `<i class="bi bi-bookmark-check me-1"></i>Already in your library${owned.shelves ? ': ' + esc(owned.shelves) : ''}`);
    return `<div class="alert alert-info py-2 small mb-3 loan-banner d-flex flex-wrap align-items-center gap-2">
      <span><i class="bi bi-box-arrow-up-right me-1"></i>Lent to <strong>${esc(loan.borrower)}</strong> · ${esc(loan.age)}</span>
      <button type="button" class="btn btn-sm btn-primary" data-loan-return="${esc(owned.id)}">Mark returned</button>
    </div>`;
  }

  const linkIsbn = (id, isbn) => post(`/api/book/${id}/isbn`, { isbn: isbn || '' });

  function askSame(book, owned) {
    result.innerHTML = notice('info', `
      Is this the same book as <strong>${esc(owned.title)}</strong> by ${esc(owned.author)}?
      <div class="text-muted">Scanned: ${esc(book.title)} · ${esc(book.author)}</div>
      <div class="mt-2 d-flex flex-wrap gap-2">
        <button class="btn btn-sm btn-primary" data-same="yes">Yes, same book</button>
        <button class="btn btn-sm btn-outline-secondary" data-same="no">No, add it as a new book</button>
      </div>`);
    result.querySelector('[data-same="yes"]').onclick = async () => {
      await linkIsbn(owned.id, book.isbn);
      showPanel(owned.id, ownedBanner(owned));
    };
    result.querySelector('[data-same="no"]').onclick = () => addAndShow(book, true).catch(showError);
  }

  function manualForm(isbn) {
    result.innerHTML = notice('warning', `No book found for ISBN ${esc(isbn)}. Type the title and tap Find, or fill it in yourself.`) + `
      <form id="scanManual" class="row g-2" autocomplete="off">
        <div class="col-12 input-group">
          <input class="form-control" name="title" placeholder="Title" required>
          <button class="btn btn-outline-primary" type="button" data-find><i class="bi bi-search me-1"></i>Find</button>
        </div>
        <div class="col-12" id="scanMatches"></div>
        <div class="col-12"><input class="form-control" name="author" placeholder="Author" required></div>
        <div class="col-8"><input class="form-control" name="isbn" value="${esc(isbn)}" placeholder="ISBN"></div>
        <div class="col-4"><button class="btn btn-success w-100" type="submit">Add</button></div>
      </form>`;
    const f = document.getElementById('scanManual');
    const matches = document.getElementById('scanMatches');
    let found = [];
    if (matchMedia('(pointer: fine)').matches) f.title.focus();
    f.querySelector('[data-find]').addEventListener('click', async () => {
      const q = [f.title.value.trim(), f.author.value.trim()].filter(Boolean).join(' ');
      if (!q) return f.title.focus();
      matches.innerHTML = '<div class="small text-muted"><span class="spinner-border spinner-border-sm me-1"></span>Searching…</div>';
      try {
        const junk = /\b(summary|study guide|analysis|workbook|sparknotes|cliffsnotes|review of|companion)\b/i;
        found = ((await post('/search_api', { query: q })).results || []).filter(b => !junk.test(b.title) || junk.test(q)).slice(0, 5);
      } catch (e) { found = []; }
      matches.innerHTML = found.length ? `<div class="list-group">${found.map((b, n) => `
        <button type="button" class="list-group-item list-group-item-action d-flex gap-2 align-items-center" data-pick="${n}">
          <img src="${esc(b.cover_url) || '/static/img/no-cover.svg'}" alt="" style="width: 40px; border-radius: 4px;">
          <span><span class="fw-semibold">${esc(b.title)}</span><br><span class="small text-muted">${esc(b.author)}</span></span>
        </button>`).join('')}</div><div class="small text-muted mt-1">Tap the right one to add it with this ISBN.</div>`
        : '<div class="small text-muted">Nothing found. Fill in the author and tap Add.</div>';
    });
    f.title.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); f.querySelector('[data-find]').click(); }
    });
    matches.addEventListener('click', (e) => {
      const pick = e.target.closest('[data-pick]');
      if (!pick) return;
      const b = found[+pick.dataset.pick];
      // Keep the scanned ISBN: that's the copy in hand
      addAndShow({ ...b, isbn: f.isbn.value.trim() }).catch(showError);
    });
    f.addEventListener('submit', (e) => {
      e.preventDefault();
      addAndShow({ title: f.title.value.trim(), author: f.author.value.trim(), isbn: f.isbn.value.trim() }).catch(showError);
    });
  }

  function showError(e) {
    result.innerHTML = notice('danger', esc(e.message || 'Lookup failed. Check the connection and try again.'));
  }

  async function scan(code) {
    const mine = ++seq;
    if (!modalEl.classList.contains('show')) modal.show();
    await window.hauslib.saveDirty();
    result.innerHTML = `<div class="text-center py-3"><div class="spinner-border spinner-border-sm text-primary"></div> Looking up ${esc(code)}…</div>`;
    try {
      const r = await fetch('/lookup_isbn?isbn=' + encodeURIComponent(code));
      const data = await r.json();
      if (mine !== seq) return;  // a newer scan took over
      if (!r.ok) {
        if (r.status === 404 && !quick.checked) return manualForm(data.isbn || code);
        result.innerHTML = notice('warning', esc(data.error));
        return logLine('bi-question-circle', 'text-warning', data.error);
      }
      const { book, owned, match } = data;
      if (match === 'title') await linkIsbn(owned.id, book.isbn);
      if (quick.checked) {
        result.innerHTML = '';
        if (owned && match !== 'maybe') return logLine('bi-info-circle', 'text-warning', owned.loan
          ? `${owned.title} is lent to ${owned.loan.borrower}: turn off quick add to mark it returned`
          : `${owned.title} is already on ${owned.shelves || 'no list'}`);
        const added = await add(book, false);
        return logLine(added.already ? 'bi-info-circle' : 'bi-check-circle', added.already ? 'text-warning' : 'text-success',
          `${book.title} ${added.already ? 'was already on' : 'added to'} ${shelfName()}`);
      }
      if (match === 'maybe') return askSame(book, owned);
      if (owned) return showPanel(owned.id, ownedBanner(owned));
      return addAndShow(book, false);
    } catch (e) {
      if (mine === seq) showError(e);
    }
  }

  result.addEventListener('click', async (e) => {
    const undo = e.target.closest('[data-undo-add]');
    if (!undo) return;
    const id = undo.closest('.book-details').dataset.book;
    await post(`/api/book/${id}/remove`, { shelf_id: undo.dataset.undoAdd });
    window.hauslib.changed = true;
    result.innerHTML = notice('secondary', 'Removed. Scan the next book.');
    logLine('bi-arrow-counterclockwise', 'text-muted', 'Undid the last add');
  });

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const code = input.value.trim();
    input.value = '';
    if (code) scan(code);
    else window.hauslib.saveDirty(result);
  });

  // USB scanners type fast digits + Enter. Catch them anywhere, even while a details field has focus.
  let buf = '', last = 0, target = null;
  document.addEventListener('keydown', (e) => {
    if (e.target === input) return;
    const t = e.target, field = t.matches && t.matches('input, textarea, select, [contenteditable]');
    const now = performance.now();
    if (now - last > (field ? 40 : 80) || t !== target) buf = '';
    last = now;
    target = t;
    if (/^[0-9Xx]$/.test(e.key)) { buf += e.key; return; }
    if (e.key !== 'Enter' || !ISBN_RE.test(buf)) return;
    e.preventDefault();
    e.stopPropagation();
    const code = buf;
    buf = '';
    if (field && typeof t.value === 'string' && t.value.endsWith(code)) t.value = t.value.slice(0, -code.length);
    scan(code);
  }, true);

  window.hauslib.scan = scan;
})();
