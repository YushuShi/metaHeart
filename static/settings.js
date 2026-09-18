/* Exact lookups in the same CSV catalog used by the analysis API. */
(() => {
    'use strict';
    const $ = id => document.getElementById(id);
    const defaults = {baseline_source: 'csv', age: 60, years: 10, sex: 'both', manual_risk_percent: null};
    const storageKey = 'metaheart-incidence-settings-v1';
    let state = {...defaults}, catalog = null, loadError = '', displayMeasure = 'RR';
    const fields = {baseline_source: 'settings-baseline-source', age: 'settings-age',
        years: 'settings-years', sex: 'settings-sex', manual_risk_percent: 'settings-manual-risk'};
    const diseaseInput = () => $('disease') || $('summary-disease');
    const disease = () => diseaseInput()?.value || catalog?.diseases?.[0]?.label;
    const get = () => ({...state});
    function baseline() {
        const label = disease();
        if (state.baseline_source === 'manual') {
            const risk = state.manual_risk_percent;
            return Number.isFinite(risk) && risk > 0 && risk < 100
                ? {available: true, p0: risk / 100, risk_percent: risk, disease: label, source: 'manual'}
                : {available: false, p0: NaN, disease: label, reason: 'Enter a cumulative incidence greater than 0% and less than 100%.'};
        }
        if (!catalog) return {available: false, p0: NaN, disease: label, reason: loadError || 'Loading incidence table…'};
        const mapping = catalog.diseases.find(row => row.label === label);
        const row = catalog.records.find(row => row.source_disease === mapping?.source_disease && row.age === state.age && row.years === state.years);
        const risk = row?.risks[state.sex];
        return Number.isFinite(risk)
            ? {available: true, p0: risk / 100, risk_percent: risk, disease: label, source_disease: mapping.source_disease, source: 'csv'}
            : {available: false, p0: NaN, disease: label, reason: 'No matching cumulative-incidence definition is available for this disease in the supplied table.'};
    }
    function save() {
        try {localStorage.setItem(storageKey, JSON.stringify({...state, displayMeasure}));} catch (_) { /* Storage is optional. */ }
    }
    function sync() {
        for (const [key, id] of Object.entries(fields)) if ($(id)) $(id).value = state[key] ?? '';
        if ($('settings-years') && catalog) for (const option of $('settings-years').options) {
            option.disabled = !catalog.intervals.some(([age, years]) => age === state.age && years === Number(option.value));
        }
        $('settings-manual-field').hidden = state.baseline_source !== 'manual';
        $('settings-effect-measure').value = displayMeasure;
        if ($('display-measure')) $('display-measure').value = displayMeasure;
        const info = baseline();
        $('settings-disease-name').textContent = info.disease || 'Selected disease';
        $('settings-disease-definition').textContent = info.source_disease ? `Table definition: ${info.source_disease}` : '';
        $('settings-risk-value').textContent = info.available ? `${info.risk_percent}%` : 'Unavailable';
        const sex = catalog?.sexes.find(row => row.id === state.sex)?.label || state.sex;
        const context = `${sex}. Starting age ${state.age}; ${state.years} years of observation; through age ${state.age + state.years}.`;
        $('settings-risk-context').textContent = context;
        const note = info.available
            ? (info.p0 > 0 ? 'This reference risk is used to recompute the evidence-tool results.' : 'The table reports 0%; a positive manual reference risk is needed for effect conversion and sample-size calculations.')
            : `${info.reason} Evidence remains visible; enter a manual risk to enable conversion and pooling.`;
        $('settings-baseline-note').textContent = note;
        const notice = $('analysis-baseline-notice');
        if (notice) notice.textContent = info.available ? `Reference cumulative incidence: ${info.risk_percent}%. ${context} ${state.baseline_source === 'manual' ? 'Manual reference risk.' : `Table definition: ${info.source_disease}.`}` : note;
        if ($('pooled-incidence')) {
            $('pooled-incidence').value = info.available ? info.risk_percent : '';
            $('pooled-incidence').readOnly = true;
            $('pooled-incidence').title = 'Change the reference population and period in Settings.';
        }
        if ($('baseline-risk-label')) $('baseline-risk-label').textContent = info.available ? info.risk_percent : 'Unavailable';
    }
    function setField(key, value) {
        state[key] = ['age', 'years', 'manual_risk_percent'].includes(key) ? (value === '' ? null : Number(value)) : value;
        if (catalog && !catalog.intervals.some(([age, years]) => age === state.age && years === state.years)) {
            state.years = Math.max(...catalog.intervals.filter(([age]) => age === state.age).map(([, years]) => years));
        }
        save(); sync();
        window.dispatchEvent(new CustomEvent('analysissettingschange', {detail: get()}));
    }
    async function setup() {
        try {
            const response = await fetch('/api/incidence-catalog');
            if (!response.ok) throw new Error('The incidence table could not be loaded.');
            catalog = await response.json();
            try {
                const saved = JSON.parse(localStorage.getItem(storageKey) || '{}');
                for (const key of Object.keys(defaults)) if (Object.hasOwn(saved, key)) state[key] = saved[key];
                displayMeasure = ['RR', 'HR', 'OR'].includes(saved.displayMeasure) ? saved.displayMeasure : 'RR';
            } catch (_) { /* Ignore invalid saved preferences. */ }
            if (!catalog.ages.includes(state.age)) state.age = defaults.age;
            if (!catalog.years.includes(state.years)) state.years = defaults.years;
            if (!catalog.intervals.some(([age, years]) => age === state.age && years === state.years)) state.years = 5;
            if (!['csv', 'manual'].includes(state.baseline_source)) state.baseline_source = 'csv';
            if (!['both', 'male', 'female'].includes(state.sex)) state.sex = 'both';
            for (const [id, options] of [['settings-age', catalog.ages], ['settings-years', catalog.years]]) {
                $(id).replaceChildren(...options.map(value => {const option = document.createElement('option'); option.value = value; option.textContent = value; return option;}));
                $(id).disabled = false;
            }
        } catch (error) {loadError = error.message;}
        for (const [key, id] of Object.entries(fields)) $(id)?.addEventListener('change', event => setField(key, event.target.value));
        $('settings-effect-measure').addEventListener('change', event => {
            displayMeasure = event.target.value; save(); sync();
            $('display-measure')?.dispatchEvent(new Event('change'));
        });
        $('display-measure')?.addEventListener('change', event => {displayMeasure = event.target.value; save(); sync();});
        diseaseInput()?.addEventListener('change', sync);
        $('open-analysis-settings')?.addEventListener('click', sync);
        sync();
        window.dispatchEvent(new Event('analysissettingsready'));
    }
    window.AnalysisSettings = {get, baseline, p0: () => baseline().p0, sync, measure: () => displayMeasure};
    window.AnalysisSettings.ready = setup();
})();
