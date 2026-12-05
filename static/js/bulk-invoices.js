/* No provider logic here: snapshot a selection, then process one invoice per request. */
(function () {
  'use strict';

  class InvoiceSelection {
    constructor(pageIds) {
      this.pageIds = new Set(pageIds);
      this.ids = new Set();
      this.acrossPages = false;
    }
    toggle(id, checked) {
      if (checked) this.ids.add(id);
      else this.ids.delete(id);
    }
    selectPage(checked) {
      this.clear();
      if (checked) this.ids = new Set(this.pageIds);
    }
    selectMatching(ids) {
      this.ids = new Set(ids);
      this.acrossPages = true;
    }
    clear() { this.ids.clear(); this.acrossPages = false; }
    complete(id) { this.ids.delete(id); this.pageIds.delete(id); }
    snapshot() { return {ids: [...this.ids], acrossPages: this.acrossPages}; }
    restore(saved, visibleIds) {
      if (!saved || !Array.isArray(saved.ids) || saved.ids.length > 5000) return;
      this.ids = new Set(saved.ids.filter(id => Number.isSafeInteger(id) && id > 0));
      // A returned page may show invoices that were submitted or edited elsewhere.
      visibleIds.forEach(id => { if (!this.pageIds.has(id)) this.ids.delete(id); });
      this.acrossPages = saved.acrossPages === true;
    }
    get header() {
      const count = [...this.pageIds].filter(id => this.ids.has(id)).length;
      return {checked: count > 0 && count === this.pageIds.size,
        indeterminate: count > 0 && count < this.pageIds.size};
    }
  }
  function blocksNavigation(target) {
    const link = target.closest('a');
    return Boolean((link && !link.hasAttribute('download')) || target.closest('button, summary'));
  }
  if (typeof module !== 'undefined' && module.exports) module.exports = {InvoiceSelection, blocksNavigation};
  if (typeof document === 'undefined') return;
  const root = document.getElementById('bulk-invoices');
  if (!root) return;
  const el = id => document.getElementById(id);
  const config = root.dataset;
  const checks = [...root.querySelectorAll('.bulk-row-check')];
  const selection = new InvoiceSelection(checks.map(input => Number(input.value)));
  const filterKey = new URLSearchParams(window.location.search);
  filterKey.delete('page'); filterKey.sort();
  const storageKey = `invoxa-bulk:${config.selectionOwner}:${window.location.pathname}:${filterKey}:${config.action}`;
  try {
    selection.restore(JSON.parse(sessionStorage.getItem(storageKey)),
      [...root.querySelectorAll('[data-invoice-id]')].map(row => Number(row.dataset.invoiceId)));
  } catch (_) { /* Selection still works when browser storage is unavailable. */ }
  const header = el('bulk-select-page');
  const run = el('bulk-run');
  const clear = el('bulk-clear');
  const matching = el('bulk-select-matching');
  let total = Number(config.total);
  let busy = false;
  let confirming = false;
  let transportBlocked = false;
  let disabledControls = [];
  const results = new Map();
  const submittedIds = new Set();

  function notice(message) {
    el('bulk-notice').textContent = message;
    el('bulk-notice').hidden = !message;
  }
  function appendFbrDetail(target, detail) {
    if (!detail || (!detail.code && !detail.message)) return;
    const disclosure = document.createElement('details');
    const summary = document.createElement('summary');
    summary.textContent = detail.code ? `FBR detail (${detail.code})` : 'FBR detail';
    const raw = document.createElement('p');
    raw.textContent = detail.message || '';
    disclosure.append(summary, raw);
    target.appendChild(disclosure);
  }
  function render() {
    checks.forEach(input => { input.checked = selection.ids.has(Number(input.value)); });
    if (header) {
      Object.assign(header, selection.header);
      header.disabled = busy || selection.pageIds.size === 0;
    }
    el('bulk-count').textContent = `${selection.ids.size} selected`;
    run.hidden = selection.ids.size === 0;
    run.disabled = busy || confirming || transportBlocked;
    run.textContent = `${config.button} (${selection.ids.size})`;
    clear.hidden = selection.ids.size === 0;
    clear.disabled = busy;
    const showBanner = selection.header.checked && total > selection.pageIds.size;
    el('bulk-banner').hidden = !showBanner && !selection.acrossPages;
    el('bulk-banner-text').textContent = selection.acrossPages
      ? `${selection.ids.size} matching ${config.label} invoices selected across pages. Individual rows can be unchecked.`
      : `All ${selection.pageIds.size} on this page selected. Select all ${total} ${config.label} invoices?`;
    matching.hidden = selection.acrossPages;
    matching.disabled = busy;
    try {
      // Only IDs, scoped to this user/list/filter and browser tab, survive pagination.
      if (selection.ids.size) sessionStorage.setItem(storageKey, JSON.stringify(selection.snapshot()));
      else sessionStorage.removeItem(storageKey);
    } catch (_) { /* Private-mode storage limits must not break invoice actions. */ }
  }
  function setBusy(value) {
    busy = value;
    root.setAttribute('aria-busy', String(value));
    if (value) {
      disabledControls = [...document.querySelectorAll('button, input, select, textarea')].filter(control => !control.disabled);
      disabledControls.forEach(control => { control.disabled = true; });
    } else {
      disabledControls.forEach(control => {
        if (control.dataset.bulkCompleted !== 'true') control.disabled = false;
      });
      disabledControls = [];
    }
    render();
  }
  window.addEventListener('beforeunload', event => {
    if (busy) { event.preventDefault(); event.returnValue = ''; }
  });
  document.addEventListener('click', event => {
    if (busy && blocksNavigation(event.target)) {
      event.preventDefault(); event.stopImmediatePropagation();
    }
  }, true);
  document.addEventListener('submit', event => {
    if (busy) { event.preventDefault(); event.stopImmediatePropagation(); }
  }, true);

  function urlWithFilters(url) {
    const params = new URLSearchParams(window.location.search);
    params.delete('page');
    return url + (params.size ? '?' + params.toString() : '');
  }
  async function post(url, body) {
    const response = await fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': root.querySelector('[name=csrfmiddlewaretoken]').value},
      body: JSON.stringify(body),
    });
    if (response.redirected) throw new Error('Your session expired. Sign in again and check invoice statuses before retrying.');
    if (!response.ok) {
      let message = 'The server did not complete the request. Check invoice statuses before retrying.';
      try { message = (await response.json()).detail || message; } catch (_) { /* Non-JSON proxy errors. */ }
      throw new Error(message);
    }
    return response;
  }
  async function download(ids) {
    if (busy || !ids.length) return;
    if (ids.length > 200) { notice('Select at most 200 invoices per ZIP download. Narrow your selection or filters.'); return; }
    setBusy(true);
    notice(`Generating ${ids.length} PDFs. Please keep this page open…`);
    try {
      const response = await post(config.pdfUrl, {ids});
      if (!response.headers.get('Content-Type')?.includes('application/zip')) throw new Error('The server did not return a ZIP file. Please sign in and try again.');
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url; link.download = 'Invoxa-Invoices.zip'; link.dataset.bulkDownload = 'true';
      document.body.appendChild(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      const failed = Number(response.headers.get('X-PDF-Failures') || 0);
      notice(failed ? `${ids.length - failed} PDFs downloaded; ${failed} failed. See errors.txt inside the ZIP for invoice references and reasons.` : `${ids.length} PDFs downloaded.`);
    } catch (error) { notice(error.message); }
    finally { setBusy(false); }
  }
  function renderResults() {
    const all = [...results.values()];
    const failed = all.filter(result => result.status === 'error');
    el('bulk-results').hidden = false;
    el('bulk-summary').textContent = `${all.length - failed.length} succeeded, ${failed.length} failed`;
    const list = el('bulk-failures');
    list.replaceChildren();
    failed.forEach(result => {
      const item = document.createElement('li');
      const link = document.createElement('a');
      link.href = `${config.detailPrefix}${result.id}/`;
      link.textContent = result.invoice_ref + (result.customer_name ? ` — ${result.customer_name}` : '');
      item.append(link, document.createTextNode(`: ${result.message}`));
      appendFbrDetail(item, result.error_detail);
      list.appendChild(item);
    });
    const downloads = el('bulk-result-downloads');
    downloads.replaceChildren();
    const ids = [...submittedIds];
    for (let offset = 0; offset < ids.length; offset += 200) {
      const group = ids.slice(offset, offset + 200);
      const button = document.createElement('button');
      button.type = 'button'; button.className = 'button button-primary'; button.disabled = busy;
      button.textContent = `Download PDFs of these ${group.length} submitted invoices` + (ids.length > 200 ? ` (ZIP ${offset / 200 + 1})` : '');
      button.addEventListener('click', () => download(group));
      downloads.appendChild(button);
    }
  }
  function applyResult(result) {
    results.set(result.id, result);
    const row = root.querySelector(`[data-invoice-id="${result.id}"]`);
    if (result.status === 'success') {
      selection.complete(result.id);
      total = Math.max(0, total - 1);
      if (config.action === 'submit') submittedIds.add(result.id);
      if (row) {
        if (config.scope !== 'history') row.remove();
        else {
          row.querySelector('[data-invoice-status]').textContent = result.status_label;
          const checkbox = row.querySelector('.bulk-row-check');
          if (checkbox) { checkbox.disabled = true; checkbox.dataset.bulkCompleted = 'true'; }
          row.querySelector('.bulk-row-error').hidden = true;
        }
      }
    } else if (row) {
      const error = row.querySelector('.bulk-row-error');
      error.hidden = false;
      error.replaceChildren(document.createTextNode(result.message));
      appendFbrDetail(error, result.error_detail);
      error.title = result.message;
      error.id = `bulk-error-${result.id}`;
      row.querySelector('.bulk-row-check')?.setAttribute('aria-describedby', error.id);
      if (result.status_label) row.querySelector('[data-invoice-status]').textContent = result.status_label;
    }
    render(); renderResults();
  }
  function confirmSubmit(count) {
    const dialog = el('bulk-confirm');
    const message = `Submit ${count} invoices to FBR? This cannot be undone.`;
    if (!dialog.showModal) return Promise.resolve(window.confirm(message));
    el('bulk-confirm-message').textContent = message;
    dialog.returnValue = 'cancel';
    return new Promise(resolve => {
      dialog.addEventListener('close', () => resolve(dialog.returnValue === 'submit'), {once: true});
      dialog.showModal();
    });
  }
  checks.forEach(input => input.addEventListener('change', () => {
    selection.toggle(Number(input.value), input.checked); render();
  }));
  header?.addEventListener('change', () => { selection.selectPage(header.checked); render(); });
  clear.addEventListener('click', () => { selection.clear(); render(); });
  matching.addEventListener('click', async () => {
    if (busy) return;
    setBusy(true); notice('');
    try {
      const response = await post(urlWithFilters(config.selectionUrl), {all_matching: true, action: config.action, scope: config.scope});
      const data = await response.json();
      selection.selectMatching(data.ids); total = data.count;
    } catch (error) { notice(error.message); }
    finally { setBusy(false); }
  });
  run.addEventListener('click', async () => {
    if (busy || confirming || transportBlocked || !selection.ids.size) return;
    const ids = [...selection.ids];
    if (config.action === 'pdf') { await download(ids); return; }
    if (config.action === 'submit') {
      confirming = true; render();
      const confirmed = await confirmSubmit(ids.length);
      confirming = false; render();
      if (!confirmed) return;
    }
    setBusy(true); notice('');
    el('bulk-progress-wrap').hidden = false;
    const progress = el('bulk-progress');
    progress.max = ids.length; progress.value = 0;
    const verb = config.action === 'submit' ? 'Submitting' : 'Validating';
    let completed = 0;
    let attempted = 0;
    try {
      for (const id of ids) {
        el('bulk-progress-text').textContent = `${verb} ${attempted + 1} of ${ids.length}… Keep this page open.`;
        try {
          const response = await post(config.action === 'submit' ? config.submitUrl : config.validateUrl, {ids: [id]});
          const data = await response.json();
          if (!Array.isArray(data.results) || data.results.length !== 1 || data.results[0].id !== id) throw new Error('The server returned an incomplete result.');
          applyResult(data.results[0]);
          completed += 1;
        } catch (error) {
          // A lost HTTP response may hide a successful submission. Never auto-retry.
          transportBlocked = true;
          const row = root.querySelector(`[data-invoice-id="${id}"]`);
          applyResult({id, status: 'error', invoice_ref: row?.querySelector('strong')?.textContent || `Invoice ${id}`,
            message: `${error.message} Result uncertain. Refresh and check this invoice before retrying.`});
          notice('Some responses could not be confirmed. Other invoices will still be processed. Refresh and check uncertain invoices before retrying.');
        }
        attempted += 1; progress.value = attempted;
      }
    } finally {
      el('bulk-progress-text').textContent = `${completed} of ${ids.length} results confirmed.`;
      setBusy(false); renderResults(); el('bulk-summary').focus();
    }
  });
  render();
})();
