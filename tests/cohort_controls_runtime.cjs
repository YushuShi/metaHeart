/* Run the real settings module and reanalysis listener against each page's real control. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const catalog = JSON.parse(fs.readFileSync(0, 'utf8'));
const script = fs.readFileSync('static/settings.js', 'utf8');

async function page(name, search = '', saved = {}) {
    const elements = new Map(), listeners = new Map(), navigations = [], analyses = [];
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
    const ids = [...template.matchAll(/<select\b[^>]*id="([^"]+)"[^>]*data-cohort-setting[^>]*>/g)].map(match => match[1]);
    assert.equal(ids.length, 1, `${name}: one inline control`);
    const inline = element(ids[0]);
    const special = new Set(['disease', 'summary-disease', 'cvd-summary']);
    if (name === 'evidence') element('disease').value = 'Cardiovascular disease';
    if (name === 'summary') element('summary-disease').value = 'Cardiovascular disease';
    if (name === 'cvd') element('cvd-summary').dataset.source = '/api/summary-across-cvds';
    const location = {href: `https://example.test/${name === 'summary' ? 'summary' : ''}${search}`, search,
        assign(url) { navigations.push(url); }, replace(url) { navigations.push(url); }};
    const context = {
        document: {getElementById: id => special.has(id) ? elements.get(id) || null : element(id),
            querySelectorAll: selector => selector === '[data-cohort-setting]' ? [inline] : [], createElement: () => ({})},
        location, URL, URLSearchParams, fetch: async () => ({ok: true, json: async () => catalog}),
        localStorage: {getItem: () => JSON.stringify(saved), setItem() {}},
        window: {addEventListener(type, callback) { (listeners.get(type) || listeners.set(type, []).get(type)).push(callback); },
            dispatchEvent(event) { for (const callback of listeners.get(event.type) || []) callback(event); }},
        Event: class { constructor(type) { this.type = type; } },
        CustomEvent: class { constructor(type, options) { this.type = type; this.detail = options.detail; } }
    };
    vm.createContext(context);vm.runInContext(script, context);await context.window.AnalysisSettings.ready;
    const settings = context.window.AnalysisSettings;
    if (name === 'evidence') {
        // Run the real listener used by the evidence table when Settings changes.
        const source = fs.readFileSync('static/script.js', 'utf8');
        const start = source.indexOf('    let lastKeepLatestCohort =');
        const end = source.indexOf('    if (elements.disease)', start);
        assert.ok(start >= 0 && end > start);
        Object.assign(context, {allStudies: [{id: 'older'}, {id: 'latest'}], currentStudies: [], subexposureRequestSequence: 0,
            elements: {loading: {classList: {contains: () => true}}, updateBtn: {click() {}}},
            updateBaselineIncidence() {}, refreshCaseSelection() {},
            runAnalysis() { analyses.push(settings.get().keep_latest_cohort); }});
        vm.runInContext(source.slice(start, end), context);
    }
    function change(input, value) { input.value = value;for (const callback of input.listeners.change || []) callback({target: input}); }
    return {inline, dialog: element('settings-latest-cohort'), settings, navigations, analyses, elements, change};
}

(async () => {
    const evidence = await page('evidence');
    assert.equal(evidence.inline.value, 'true');
    evidence.change(evidence.inline, 'false');
    evidence.change(evidence.inline, 'true');
    assert.equal(evidence.dialog.value, 'true');
    assert.equal(evidence.settings.get().keep_latest_cohort, true);
    evidence.change(evidence.dialog, 'false');
    assert.equal(evidence.inline.value, 'false');
    assert.deepEqual(evidence.analyses, [false, true, false], 'both controls trigger actual full reanalysis/restoration');
    const fromUrl = await page('evidence', '?keep_latest_cohort=true');
    assert.equal(fromUrl.inline.value, 'true');
    assert.equal(fromUrl.dialog.value, 'true');
    const summary = await page('summary', '', {keep_latest_cohort: false});
    assert.equal(summary.inline.value, 'false');
    assert.equal(new URL(summary.navigations[0]).searchParams.get('keep_latest_cohort'), 'false', 'saved preference selects matching saved plots');
    summary.elements.get('summary-disease').value = 'Stroke';
    summary.change(summary.inline, 'true');
    const target = new URL(summary.navigations.at(-1));
    assert.equal(target.searchParams.get('keep_latest_cohort'), 'true');
    assert.equal(target.searchParams.get('disease'), 'Stroke');
    const explicit = await page('summary', '?keep_latest_cohort=false', {keep_latest_cohort: true});
    assert.equal(explicit.inline.value, 'false');assert.equal(explicit.navigations.length, 0);
    const alias = await page('summary', '?latest_cohort=yes');
    assert.equal(alias.inline.value, 'true');assert.equal(alias.navigations.length, 0);
    const cvd = await page('cvd', '?keep_latest_cohort=true');
    assert.equal(cvd.inline.value, 'true');
    cvd.change(cvd.dialog, 'false');assert.equal(cvd.inline.value, 'false');
    console.log('Inline cohort controls, Settings, reanalysis, and summary initialization agree.');
})().catch(error => { console.error(error);process.exitCode = 1; });
