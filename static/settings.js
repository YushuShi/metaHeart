/* Lookups in the same source and derived incidence catalog used by the API. */
(() => {
    'use strict';
    const $ = id => document.getElementById(id);
    const defaults = {baseline_source: 'csv', age: 60, years: 10, sex: 'both', manual_risk_percent: null, keep_latest_cohort: true, include_preprints: false};
    const storageKey = 'metaheart-incidence-settings-v1';
    let state = {...defaults}, catalog = null, loadError = '', displayMeasure = 'RR';
    const fields = {include_preprints: 'settings-include-preprints', keep_latest_cohort: 'settings-latest-cohort', baseline_source: 'settings-baseline-source', age: 'settings-age',
        years: 'settings-years', sex: 'settings-sex', manual_risk_percent: 'settings-manual-risk'};
    const acrossCvds = Boolean($('cvd-summary')?.dataset?.source);
    const diseaseInput = () => $('disease') || $('summary-disease');
    const disease = () => diseaseInput()?.value || catalog?.diseases?.[0]?.label;
    const get = () => ({...state});
    function baseline() {
        const label = disease();
        const mapping = catalog?.diseases.find(row => row.label === label);
        const context = {disease: label, age: state.age, years: state.years, sex: state.sex,
            end_age: state.age + state.years, rare_event_approximation: mapping?.rare_event_approximation === true};
        if (state.baseline_source === 'manual') {
            const risk = state.manual_risk_percent;
            return Number.isFinite(risk) && risk > 0 && risk < 100
                ? {...context, available: true, p0: risk / 100, risk_percent: risk, source: 'manual', source_disease: null}
                : {...context, available: false, p0: NaN, risk_percent: null, reason: 'Enter a cumulative incidence greater than 0% and less than 100%.'};
        }
        if (!catalog) return {...context, available: false, p0: NaN, risk_percent: null, reason: loadError || 'Loading incidence tables…'};
        const row = catalog.records.find(row => row.source_disease === mapping?.source_disease && row.age === state.age && row.years === state.years);
        const risk = row?.risks[state.sex];
        const provenance = {source: 'csv', source_disease: mapping?.source_disease,
            source_details: catalog.sources.find(source => source.id === row?.source_id)};
        for (const field of ['source_key', 'source_population', 'source_period', 'source_age_bands',
            'source_measure', 'source_citation', 'source_url', 'calculation_method', 'notes',
            'source_row', 'source_rows']) {
            if (row && Object.hasOwn(row, field)) provenance[field] = row[field];
        }
        if (row?.components) provenance.components = row.components.map(component => ({
            source_disease: component.source_disease, source_row: component.source_row,
            risk_percent: component.risks[state.sex]
        }));
        return Number.isFinite(risk)
            ? {...context, ...provenance, available: true, p0: risk / 100, risk_percent: risk}
            : {...context, ...provenance, available: false, p0: NaN, risk_percent: null,
                reason: 'No cumulative incidence is available for the selected disease, sex, starting age and observation period in the supplied tables.'};
    }
    function coverageNote(info) {
        if (info.available || !catalog || state.baseline_source !== 'csv') return '';
        const rows = catalog.records.filter(row => row.source_disease === info.source_disease && row.years === state.years);
        const sameWindow = rows.find(row => row.age === state.age);
        const sexes = catalog.sexes.filter(sex => Number.isFinite(sameWindow?.risks[sex.id]));
        if (sexes.length) return `Available for this interval: ${sexes.map(sex => sex.label).join(', ')}.`;
        const ages = rows.filter(row => Number.isFinite(row.risks[state.sex])).map(row => row.age);
        if (ages.length) return `Available starting ages for this sex and observation period: ${ages.join(', ')}.`;
        return 'Choose a supported sex and age window, or enter a manual reference risk.';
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
        for (const input of document.querySelectorAll('[data-cohort-setting]')) input.value = String(state.keep_latest_cohort);
        const info = baseline();
        $('settings-disease-name').textContent = acrossCvds ? 'All displayed cardiovascular diseases' : (info.disease || 'Selected disease');
        $('settings-disease-definition').textContent = acrossCvds
            ? 'Each disease column uses its exact matching incidence record; a manual risk applies equally to every column.'
            : (info.source_disease ? `Table definition: ${info.source_disease}` : '');
        $('settings-risk-value').textContent = acrossCvds
            ? (state.baseline_source === 'manual' && info.available ? `${info.risk_percent}% for every CVD` : 'Disease-specific')
            : (info.available ? `${info.risk_percent}%` : 'Unavailable');
        const sex = catalog?.sexes.find(row => row.id === state.sex)?.label || state.sex;
        const context = `${sex}. Starting age ${state.age}; ${state.years} years of observation; through age ${state.age + state.years}.`;
        $('settings-risk-context').textContent = context;
        const rareNote = info.rare_event_approximation ? 'Aortic stenosis uses HR = RR = OR under the rare-event approximation.' : '';
        let note;
        if (info.rare_event_approximation) {
            note = `${rareNote} ${info.available && info.p0 > 0
                ? 'The selected cumulative incidence supplies case-count estimates and sample-size calculations.'
                : 'HR, RR and OR can be pooled without a baseline. Case-count estimates, sample-size calculations and IRR conversion require a positive reference risk.'}`;
            if (!info.available) note += ` ${info.reason}`;
        } else {
            note = info.available
                ? (info.p0 > 0 ? 'This reference risk is used to recompute the evidence-tool results.' : 'The table reports 0%; a positive manual reference risk is needed for effect conversion and sample-size calculations.')
                : `${info.reason} Evidence remains visible; a supported or manual reference risk enables conversion and pooling.`;
        }
        if (acrossCvds) note = state.baseline_source === 'manual'
            ? 'This manual cumulative incidence is used for every CVD column when the matrix is recomputed.'
            : 'Each CVD column is recomputed with its matching cumulative incidence for this sex, starting age and observation period.';
        note = [note, coverageNote(info), info.notes].filter(Boolean).join(' ');
        $('settings-baseline-note').textContent = note;
        if ($('settings-source-description')) $('settings-source-description').textContent = acrossCvds
            ? 'The matrix API resolves each disease against the configured incidence tables and records that provenance in JSON and CSV downloads.'
            : [info.source_details?.label, info.source_citation, info.source_population, info.source_period]
                .filter(Boolean).join(' ');
        const sourceReference = $('settings-source-reference');
        if (sourceReference) {
            sourceReference.hidden = acrossCvds || !info.source_url;
            if (!acrossCvds && info.source_url) sourceReference.href = info.source_url;
            else sourceReference.removeAttribute('href');
        }
        if ($('pooled-incidence')) {
            $('pooled-incidence').value = info.available ? info.risk_percent : '';
            $('pooled-incidence').readOnly = true;
            $('pooled-incidence').title = 'Change the reference population and period in Settings.';
        }
        if ($('baseline-risk-label')) $('baseline-risk-label').textContent = info.available ? info.risk_percent : 'Unavailable';
    }
    function setField(key, value) {
        if (['keep_latest_cohort','include_preprints'].includes(key)) value = String(value) === 'true';
        state[key] = ['age', 'years', 'manual_risk_percent'].includes(key) ? (value === '' ? null : Number(value)) : value;
        if (catalog && !catalog.intervals.some(([age, years]) => age === state.age && years === state.years)) {
            state.years = Math.max(...catalog.intervals.filter(([age]) => age === state.age).map(([, years]) => years));
        }
        save(); sync();
        window.dispatchEvent(new CustomEvent('analysissettingschange', {detail: get()}));
        if (['keep_latest_cohort','include_preprints'].includes(key) && $('summary-disease')) {
            const url = new URL(location.href);
            url.searchParams.set('keep_latest_cohort', String(state.keep_latest_cohort));
            url.searchParams.set('include_preprints', String(state.include_preprints));
            url.searchParams.set('disease', $('summary-disease').value);
            location.assign(url.href);
        }
    }
    async function setup() {
        try {
            const response = await fetch('/api/incidence-catalog');
            if (!response.ok) throw new Error('The incidence tables could not be loaded.');
            catalog = await response.json();
            try {
                const saved = JSON.parse(localStorage.getItem(storageKey) || '{}');
                for (const key of Object.keys(defaults)) if (Object.hasOwn(saved, key)) state[key] = saved[key];
                displayMeasure = ['RR', 'HR', 'OR'].includes(saved.displayMeasure) ? saved.displayMeasure : 'RR';
            } catch (_) { /* Ignore invalid saved preferences. */ }
            const cohortParams = new URLSearchParams(location.search);
            const requestedLatest = cohortParams.get('keep_latest_cohort') ?? cohortParams.get('latest_cohort');
            if (requestedLatest !== null) state.keep_latest_cohort = ['true', 'yes', '1'].includes(requestedLatest.toLowerCase());
            else state.keep_latest_cohort = state.keep_latest_cohort === true;
            const requestedPreprints=cohortParams.get('include_preprints');
            state.include_preprints=requestedPreprints===null ? state.include_preprints===true : ['true','yes','1'].includes(requestedPreprints.toLowerCase());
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
        for (const input of document.querySelectorAll('[data-cohort-setting]')) input.addEventListener('change', event => setField('keep_latest_cohort', event.target.value));
        $('settings-effect-measure').addEventListener('change', event => {
            displayMeasure = event.target.value; save(); sync();
            $('display-measure')?.dispatchEvent(new Event('change'));
        });
        $('display-measure')?.addEventListener('change', event => {displayMeasure = event.target.value; save(); sync();});
        diseaseInput()?.addEventListener('change', sync);
        $('open-analysis-settings')?.addEventListener('click', sync);
        sync();
        window.dispatchEvent(new Event('analysissettingsready'));
        // A saved global preference must match the server-rendered summary mode.
        if ($('summary-disease') && ((!state.keep_latest_cohort && !new URLSearchParams(location.search).has('keep_latest_cohort') && !new URLSearchParams(location.search).has('latest_cohort')) || (state.include_preprints && !new URLSearchParams(location.search).has('include_preprints')))) {
            const url = new URL(location.href);
            url.searchParams.set('keep_latest_cohort', String(state.keep_latest_cohort));
            url.searchParams.set('include_preprints', String(state.include_preprints));
            location.replace(url.href);
        }
    }
    window.AnalysisSettings = {get, baseline, p0: () => baseline().p0, sync, measure: () => displayMeasure};
    window.AnalysisSettings.ready = setup();
})();
