// A small DOM substitute for deterministic state tests, not browser automation.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
function harness(fetcher) {
  const nodes = [], ids = new Map();
  let statCalls = 0;
  class Element {
    constructor(tag = 'div', text = '') { this.tag = tag; this.textContent = text; this.children = []; this.events = {}; this.attrs = {}; this._value = ''; this.disabled = false; nodes.push(this); }
    get lastChild() { return this.children[this.children.length-1]; }
    remove() {}
    get value() { return this._value; }
    set value(value) { this._value = String(value); }
    get selectedIndex() { return this.children.length ? this.children.findIndex(c => c.value === this.value) : -1; }
    append(...items) { this.children.push(...items); if (this.tag === 'select' && this.value === '' && this.children.length) this.value = this.children[0].value; }
    replaceChildren(...items) { this.children = []; this._value = ''; this.append(...items); }
    addEventListener(type, handler) { this.events[type] = handler; }
    setAttribute(key, value) { this.attrs[key] = value; }
    emit(type) { return this.events[type]({ target: this, preventDefault() {} }); }
  }
  const $ = id => { if (!ids.has(id)) ids.set(id, new Element()); return ids.get(id); };
  const el = (tag, text) => new Element(tag, text);
  const context = vm.createContext({ $, el, fetch: fetcher, asList: value => Array.isArray(value) ? value : [],
    details: (title, value) => { const result = el('details', title); result.append(el('summary', title),el('pre')); return result; },
    btoa: value => Buffer.from(value,'binary').toString('base64'),
    section: (parent, title) => { const result = el('section', title); parent.append(result); return result; },
    stats: (parent) => { statCalls++; parent.append(el('stats')); },
    table: () => el('table'), label: String, price: String, formatDate: String,
    Option: class extends Element { constructor(text, value) { super('option', text); this.value = value; } }
  });
  vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), context, { timeout: 1000 });
  return { $, nodes, statCalls: () => statCalls };
}
const response = data => ({ ok: true, json: async () => data });
async function main() {
  const scenario = process.argv[3];
  if (scenario === 'clear' || scenario === 'clear-error') {
    let resolve, reject, calculateCalls = 0;
    const h = harness(url => {
      if (url === '/analysis/calculate') calculateCalls++;
      return new Promise((ok, fail) => { resolve = ok; reject = fail; });
    });
    const loading = h.$('analysis-history').emit('click');
    h.$('analysis-clear').emit('click');
    if (scenario === 'clear-error') reject(new Error('late error'));
    else resolve(response({ records: [{}], issues: [], rejected: [] }));
    // Do not wait on a stale calculate in the old, faulty implementation.
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(calculateCalls, 0, 'Clearing must prevent stale data from being added');
    await loading;
    assert.match(h.$('analysis-status').textContent, /^Análisis vacío/);
    assert.equal(h.$('analysis-results').children.length, 0);
  } else if (scenario === 'clear-upload') {
    let release;
    const h = harness(() => new Promise(resolve => { release = resolve; }));
    h.$('analysis-upload').files = [{ name: 'test.csv', size: 1, arrayBuffer: async () => Uint8Array.from([65]).buffer }];
    const loading = h.$('analysis-upload').emit('change');
    await new Promise(resolve => setImmediate(resolve));
    h.$('analysis-clear').emit('click');
    release(response({ tables: [{ name: 'test', rows: [{ amount: '20' }] }] }));
    await loading;
    assert.match(h.$('analysis-status').textContent, /^Análisis vacío/);
    assert.equal(h.$('analysis-import').children.length, 0);
  } else if (scenario === 'filter') {
    const group = { origin: 'BCN', destination: 'MAD', departure: '2027-01-15', currency: 'EUR', seller: 'Example',
      transport_mode: 'flight', scope: 'user_reference', direct: 'true', count: 1, first: '20', latest: '20', minimum: '20', maximum: '20',
      median: '20', mean: '20', points: [{ amount: '20', sources: ['test'] }] };
    const h = harness(async url => response(url === '/analysis/history' ? { records: [{}], rejected: [], issues: [] } :
      { observations: 1, duplicates: 0, notice: '', groups: [group] }));
    await h.$('analysis-history').emit('click');
    const count = h.statCalls();
    const filter = h.nodes.find(node => node.attrs['aria-label'] === 'Filtrar series');
    filter.value = 'no-matching-series'; filter.emit('input');
    assert.equal(h.statCalls(), count, 'An empty filter must not display the first series');
    assert(h.nodes.some(node => node.textContent === 'Sin series para este filtro.'));
  } else throw Error('Unknown scenario');
  process.stdout.write(JSON.stringify({ scenario, ok: true }) + '\n');
}
main().catch(error => { process.stderr.write(error.stack + '\n'); process.exitCode = 1; });
