const {test} = require('node:test');
const assert = require('node:assert/strict');
const {InvoiceSelection, blocksNavigation} = require('../static/js/bulk-invoices.js');

test('select all selects only current-page eligible IDs and toggles off', () => {
  const selection = new InvoiceSelection([1, 3]);
  selection.selectPage(true);
  assert.deepEqual([...selection.ids], [1, 3]);
  assert.deepEqual(selection.header, {checked: true, indeterminate: false});
  selection.selectPage(false);
  assert.equal(selection.ids.size, 0);
});

test('individual toggles update the header indeterminate state', () => {
  const selection = new InvoiceSelection([1, 2, 3]);
  selection.selectPage(true);
  selection.toggle(2, false);
  assert.deepEqual(selection.header, {checked: false, indeterminate: true});
  selection.toggle(2, true);
  assert.deepEqual(selection.header, {checked: true, indeterminate: false});
  selection.clear();
  assert.deepEqual(selection.header, {checked: false, indeterminate: false});
});

test('cross-page snapshot supports individual exclusions without losing other pages', () => {
  const selection = new InvoiceSelection([1, 2]);
  selection.selectMatching([1, 2, 3, 4]);
  selection.toggle(2, false);
  assert.deepEqual([...selection.ids], [1, 3, 4]);
  assert.equal(selection.acrossPages, true);
  assert.deepEqual(selection.header, {checked: false, indeterminate: true});
});

test('successful rows leave the selection; failures on any page stay selected', () => {
  const selection = new InvoiceSelection([1, 2]);
  selection.selectMatching([1, 2, 3, 4]);
  selection.complete(1);
  selection.complete(3);
  assert.deepEqual([...selection.ids], [2, 4]);
  assert.deepEqual([...selection.pageIds], [2]);
  assert.deepEqual(selection.header, {checked: true, indeterminate: false});
});

test('clearing a cross-page selection clears its off-page invoices too', () => {
  const selection = new InvoiceSelection([1, 2]);
  selection.selectMatching([1, 2, 3]);
  selection.selectPage(false);
  assert.equal(selection.ids.size, 0);
  assert.equal(selection.acrossPages, false);
});

test('selection survives pagination, including individual cross-page exclusions', () => {
  const first = new InvoiceSelection([1, 2]);
  first.selectMatching([1, 2, 3, 4]);
  first.toggle(2, false);
  const second = new InvoiceSelection([3, 4]);
  second.restore(first.snapshot(), [3, 4]);
  assert.deepEqual([...second.ids], [1, 3, 4]);
  assert.equal(second.header.checked, true);
  second.toggle(3, false);
  first.restore(second.snapshot(), [1, 2]);
  assert.deepEqual([...first.ids], [1, 4]);
  assert.equal(first.header.indeterminate, true);
});

test('restoring selection drops visible invoices that became ineligible', () => {
  const selection = new InvoiceSelection([2]);
  selection.restore({ids: [1, 2, 3], acrossPages: true}, [1, 2]);
  assert.deepEqual([...selection.ids], [2, 3]);
});

test('navigation guard never cancels existing report download anchors', () => {
  const target = (kind, download = false) => ({closest(selector) {
    if (selector === 'a' && kind === 'a') return {hasAttribute: name => name === 'download' && download};
    if (selector === 'button, summary' && kind === 'button') return {};
    return null;
  }});
  assert.equal(blocksNavigation(target('a', true)), false);
  assert.equal(blocksNavigation(target('a')), true);
  assert.equal(blocksNavigation(target('button')), true);
  assert.equal(blocksNavigation(target('div')), false);
});

test('empty page never shows an all-selected checkbox', () => {
  const selection = new InvoiceSelection([]);
  assert.deepEqual(selection.header, {checked: false, indeterminate: false});
});
