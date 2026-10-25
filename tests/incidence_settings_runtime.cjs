/* Run the real settings module against every server-side incidence result. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const {catalog, expected} = JSON.parse(fs.readFileSync(0, 'utf8'));
const elements = new Map();
function element(id) {
    if (!elements.has(id)) elements.set(id, {
        value: '', options: [], listeners: {}, textContent: '',
        addEventListener(name, callback) { this.listeners[name] = callback; },
        replaceChildren(...children) { this.options = children; },
        removeAttribute(name) { delete this[name]; },
        dispatchEvent(event) { this.listeners[event.type]?.({target: this}); }
    });
    return elements.get(id);
}
element('disease').value = 'Cardiovascular disease';
const context = {
    document: {getElementById: element, createElement: () => ({}), querySelectorAll: () => []},
    location: {search: ''}, URLSearchParams,
    localStorage: {getItem: () => null, setItem() {}},
    fetch: async () => ({ok: true, json: async () => catalog}),
    window: {dispatchEvent() {}},
    Event: class { constructor(type) { this.type = type; } },
    CustomEvent: class { constructor(type, detail) { this.type = type; this.detail = detail; } }
};
vm.runInNewContext(fs.readFileSync('static/settings.js', 'utf8'), context);

function change(id, value) {
    element(id).value = String(value);
    element(id).listeners.change({target: element(id)});
}

(async () => {
    await context.window.AnalysisSettings.ready;
    const settings = context.window.AnalysisSettings;
    for (const row of expected) {
        change('disease', row.disease);
        change('settings-age', row.age);
        change('settings-years', row.years);
        change('settings-sex', row.sex);
        const actual = settings.baseline();
        const label = `${row.disease}, age ${row.age}, ${row.years} years, ${row.sex}`;
        for (const key of ['available', 'risk_percent', 'rare_event_approximation']) {
            assert.equal(actual[key], row[key], `${label}: ${key}`);
        }
        assert.equal(actual.source_details.filename, row.source_details.filename, label);
        assert.equal(actual.source_details.sha256, row.source_details.sha256, label);
        if (row.available) assert.equal(actual.p0, row.p0, label);
        else assert.ok(Number.isNaN(actual.p0), label);
    }

    change('settings-age', 60);
    change('settings-years', 10);
    change('settings-sex', 'both');
    change('disease', 'Heart failure');
    assert.equal(element('settings-risk-value').textContent, 'Unavailable');
    assert.match(element('settings-baseline-note').textContent, /Available for this interval: Male, Female/);
    change('settings-sex', 'female');
    assert.equal(element('settings-risk-value').textContent, '9.9901%');
    assert.match(element('settings-source-description').textContent, /Kaiser/);
    assert.match(element('settings-source-reference').href, /^https:\/\/doi\.org\//);
    assert.equal(element('settings-source-reference').hidden, false);

    change('disease', 'Hemorrhagic stroke');
    assert.equal(settings.baseline().risk_percent, .357334);
    assert.match(element('settings-baseline-note').textContent, /intracerebral hemorrhage \+ subarachnoid hemorrhage/);

    change('disease', 'Aortic stenosis');
    assert.equal(settings.baseline().available, false);
    assert.match(element('settings-baseline-note').textContent, /HR, RR and OR can be pooled without a baseline/);
    change('settings-age', 65);
    assert.equal(settings.baseline().risk_percent, .9742);
    assert.match(element('settings-baseline-note').textContent, /HR = RR = OR/);

    change('settings-baseline-source', 'manual');
    change('settings-manual-risk', 2.5);
    assert.equal(settings.baseline().p0, .025);
    assert.equal(settings.baseline().rare_event_approximation, true);
    assert.equal(settings.baseline().source, 'manual');
    assert.equal(settings.baseline().source_disease, null);
    assert.equal(element('settings-source-description').textContent, '');
    assert.equal(element('settings-source-reference').hidden, true);
    change('settings-manual-risk', 100);
    assert.equal(settings.baseline().available, false);

    change('settings-age', 30);
    change('settings-years', 30);
    change('settings-age', 80);
    assert.equal(settings.get().years, 10);
    assert.ok(element('settings-years').options.filter(option => Number(option.value) > 10).every(option => option.disabled));
    console.log(`Browser/API incidence parity passed for ${expected.length} selections.`);
})().catch(error => { console.error(error); process.exitCode = 1; });
