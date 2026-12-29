/* The pool policy must survive old URLs and preferences on every analysis page. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const catalog = JSON.parse(fs.readFileSync(0, 'utf8'));
const script = fs.readFileSync('static/settings.js', 'utf8');

async function page(name, search = '', saved = {}, rendered = null) {
    const elements = new Map(), listeners = new Map(), navigations = [];
    function element(id) {
        if (!elements.has(id)) {
            const input = {
            value: '', options: [], dataset: {}, listeners: {}, textContent: '',
            addEventListener(type, callback) { (this.listeners[type] ||= []).push(callback); },
            replaceChildren(...children) { this.options = children; },
            removeAttribute(attribute) { delete this[attribute]; }
            };
            let value = '';
            Object.defineProperty(input, 'value', {get: () => value, set: next => {value = String(next);}});
            elements.set(id, input);
        }
        return elements.get(id);
    }
    const template = fs.readFileSync(`templates/${name === 'evidence' ? 'index' : name === 'summary' ? 'summary' : 'summary_across_cvds'}.html`, 'utf8');
    assert.match(template, /data-cohort-policy>Latest eligible publication per cohort/);
    assert.doesNotMatch(template, /data-cohort-setting|All eligible records/);
    if (name === 'summary') assert.match(template, /name="keep_latest_cohort" value="true"/);
    const special = new Set(['disease', 'summary-disease', 'cvd-summary']);
    if (name === 'evidence') element('disease').value = 'Cardiovascular disease';
    if (name === 'summary') element('summary-disease').value = 'Cardiovascular disease';
    if (rendered) element('summary-disease').dataset.summarySettings = JSON.stringify(rendered);
    if (name === 'cvd') element('cvd-summary').dataset.source = '/api/summary-across-cvds';
    const location = {href: `https://example.test/${name === 'summary' ? 'summary' : ''}${search}`, search,
        assign(url) { navigations.push(url); }, replace(url) { navigations.push(url); }};
    const context = {
        document: {getElementById: id => special.has(id) ? elements.get(id) || null : element(id),
            querySelectorAll: () => [], createElement: () => ({})},
        location, URL, URLSearchParams, fetch: async () => ({ok: true, json: async () => catalog}),
        localStorage: {getItem: () => JSON.stringify(saved), setItem() {}},
        window: {addEventListener(type, callback) { (listeners.get(type) || listeners.set(type, []).get(type)).push(callback); },
            dispatchEvent(event) { for (const callback of listeners.get(event.type) || []) callback(event); }},
        Event: class { constructor(type) { this.type = type; } },
        CustomEvent: class { constructor(type, options) { this.type = type; this.detail = options.detail; } }
    };
    vm.createContext(context);vm.runInContext(script, context);await context.window.AnalysisSettings.ready;
    const settings = context.window.AnalysisSettings;
    function change(input, value) { input.value = value;for (const callback of input.listeners.change || []) callback({target: input}); }
    return {settings, navigations, elements, change};
}

(async () => {
    const dialog = fs.readFileSync('templates/_subexposure_toggle.html','utf8');
    assert.match(dialog, /data-cohort-policy/);
    assert.doesNotMatch(dialog, /settings-latest-cohort|include all eligible publications/);
    for (const name of ['evidence', 'summary', 'cvd']) {
        for (const query of ['', '?keep_latest_cohort=false', '?latest_cohort=no', '?keep_latest_cohort=true']) {
            const pageState = await page(name, query, {keep_latest_cohort:false, sex:'female'});
            assert.equal(pageState.settings.get().keep_latest_cohort, true, name + query);
            assert.equal(pageState.settings.get().sex, 'female', 'retain unrelated preferences');
            assert.equal(pageState.navigations.length, 0, 'no redirect loop with old controls');
        }
    }
    const summary = await page('summary', '?latest_cohort=no', {keep_latest_cohort: false});
    summary.elements.get('summary-disease').value = 'Stroke';
    summary.change(summary.elements.get('settings-include-preprints'), 'true');
    const target = new URL(summary.navigations.at(-1));
    assert.equal(target.searchParams.get('keep_latest_cohort'), 'true');
    assert.equal(target.searchParams.has('latest_cohort'), false);
    assert.equal(target.searchParams.get('include_preprints'), 'true');
    assert.equal(target.searchParams.get('disease'), 'Stroke');
    const live = await page('summary', '', {sex:'female'}, catalog.defaults);
    assert.equal(live.navigations.length, 1);
    const preferred = new URL(live.navigations[0]);
    assert.equal(preferred.searchParams.get('sex'), 'female');
    const refreshed = await page('summary', preferred.search, {sex:'male'}, {...catalog.defaults,sex:'female'});
    assert.equal(refreshed.navigations.length, 0);
    assert.equal(refreshed.settings.get().sex, 'female');
    refreshed.change(refreshed.elements.get('settings-baseline-source'), 'manual');
    assert.equal(refreshed.navigations.length, 0);
    refreshed.change(refreshed.elements.get('settings-manual-risk'), '12.5');
    const manual = new URL(refreshed.navigations.at(-1));
    assert.equal(manual.searchParams.get('manual_risk_percent'), '12.5');
    assert.equal(manual.searchParams.get('sex'), 'female');
    console.log('Latest-publication policy is fixed on each page and survives legacy preferences.');
})().catch(error => { console.error(error);process.exitCode = 1; });
