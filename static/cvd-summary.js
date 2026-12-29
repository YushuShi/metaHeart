(() => {
    'use strict';
    const root = document.getElementById('cvd-summary');
    if (!root) return;
    const $ = id => document.getElementById(id);
    const t = (source, values = {}) => window.MetaHeartI18n?.t(source, values)
        || source.replace(/\{(\w+)\}/g, (_, key) => String(values[key] ?? `{${key}}`));
    const node = (tag, className = '', text = '') => {
        const element = document.createElement(tag);
        if (className) element.className = className;
        if (text) element.textContent = text;
        return element;
    };
    const labels = {
        lower: 'Lower risk association', lower_significant: 'Lower risk association, 95% CI excludes 1',
        higher: 'Higher risk association', higher_significant: 'Higher risk association, 95% CI excludes 1'
    };
    const omissions = {
        missing: 'No eligible estimate', insufficient_evidence: 'Fewer than 2 evidence estimates',
        neutral: 'Recomputed RR equals 1', invalid_estimate: 'A valid RR and 95% CI are unavailable',
        study_count_unavailable: 'Contributing study count could not be verified',
        source_count_mismatch: 'Saved and source evidence counts do not match'
    };
    const number = value => typeof value === 'number' && Number.isFinite(value)
        ? value.toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 4}) : '—';
    const ratio = estimate => `${number(estimate.rr)} (${number(estimate.ci_low)}–${number(estimate.ci_high)})`;
    const query = new URLSearchParams(location.search);
    let measurement = query.get('measurement') === 'dietary' ? 'dietary' : 'combined';
    let data, diseases = [], exposures = [], results = new Map(), selectedDetail = null;
    let requestSequence = 0, activeRequest = null, settingsReady = false, requestLocale = null;
    const tooltip = $('cvd-tooltip');
    const dialog = $('cvd-result-dialog');

    function summaryUrl(disease) {
        const url = new URL('/summary', location.origin);
        url.searchParams.set('disease', disease.label);
        url.searchParams.set('include_subexposures', root.dataset.subexposures);
        url.searchParams.set('keep_latest_cohort', String(activeSettings().keep_latest_cohort === true));
        url.searchParams.set('include_preprints',String(activeSettings().include_preprints===true));
        return url.pathname + url.search;
    }

    function activeSettings() {
        return window.AnalysisSettings?.get?.() || {
            baseline_source: 'csv', age: 60, years: 10, sex: 'both', manual_risk_percent: null
        };
    }

    function applySettings(urlValue, settings) {
        const url = new URL(urlValue, location.href);
        for (const field of ['baseline_source', 'age', 'years', 'sex', 'manual_risk_percent', 'keep_latest_cohort','include_preprints']) {
            const value = settings[field];
            if (value == null || value === '') url.searchParams.delete(field);
            else url.searchParams.set(field, value);
        }
        const language = window.MetaHeartI18n?.getLanguage?.() || 'en';
        if (language === 'en') url.searchParams.delete('lang');
        else url.searchParams.set('lang', language);
        return url;
    }

    function updateDownloadLinks(settings) {
        for (const link of root.querySelectorAll('a[data-cvd-download]')) {
            link.href = applySettings(link.href, settings).href;
        }
    }

    async function jsonResponse(response) {
        const contentType = response.headers?.get?.('content-type') || '';
        if (!contentType.toLocaleLowerCase().includes('application/json')) {
            throw new Error(t('The summary service returned an unexpected response. Please reload the page and try again.'));
        }
        let payload;
        try {
            payload = await response.json();
        } catch (_) {
            throw new Error(t('The summary service returned invalid data. Please reload the page and try again.'));
        }
        if (!response.ok) {
            throw new Error(payload?.error || t('The summary data could not be recomputed. Please try again.'));
        }
        return payload;
    }

    function hideTooltip() { tooltip.hidden = true; }

    function detailText(exposure, disease, result) {
        return `${t(exposure.label)} · ${t(disease.label)}\nRR ${ratio(result)}\n`
            + `${t('{studies} studies · {evidence} evidence estimates', {studies: result.n_studies, evidence: result.n_evidence})}\n`
            + (result.preprint_sources?.length?`Preprint-derived evidence items: ${result.preprint_sources.length} (not peer reviewed)\n`:'')
            + (result.cohort_names?.length ? `Cohorts: ${result.cohort_names.join('; ')}\n` : '')
            + t(labels[result.direction]);
    }

    function showTooltip(button, text) {
        tooltip.textContent = text;
        tooltip.hidden = false;
        const box = button.getBoundingClientRect();
        tooltip.style.left = `${Math.max(12, Math.min(box.left, window.innerWidth - tooltip.offsetWidth - 12))}px`;
        const below = box.bottom + 8;
        tooltip.style.top = `${below + tooltip.offsetHeight > window.innerHeight - 12 ? Math.max(12, box.top - tooltip.offsetHeight - 8) : below}px`;
    }

    function showDetails(exposure, disease, estimate, mode) {
        hideTooltip();
        selectedDetail = [exposure, disease, estimate, mode];
        const content = $('cvd-detail-content');
        content.replaceChildren();
        const title = node('h2', '', t(exposure.label));
        title.id = 'cvd-detail-title';
        content.append(title, node('p', 'cvd-detail-disease', t(disease.label)),
            node('p', 'cvd-muted', t(labels[estimate.direction])));
        const stats = node('dl', 'cvd-result-stats');
        const rows = [
            ['RR (95% CI)', ratio(estimate)],
            ['Studies', String(estimate.n_studies)],
            ['Evidence estimates', String(estimate.n_evidence)],
            ['Identified cohorts', estimate.cohort_names?.join('; ') || 'Not reported'],
            ['Measurements', t(mode === 'dietary' ? 'Dietary intake or supplement' : 'All measurements')],
            ['Heterogeneity (I²)', estimate.i2 == null ? '—' : `${number(estimate.i2)}%`]
        ];
        const baseline = disease.baseline;
        if (baseline) {
            rows.push(['Baseline cumulative incidence', baseline.available ? `${number(baseline.risk_percent)}%` : 'Unavailable']);
            rows.push(['Reference interval', `${baseline.sex}; age ${baseline.age}; ${baseline.years} years`]);
        }
        if (estimate.pi_low != null && estimate.pi_high != null) {
            rows.push(['95% PI', `${number(estimate.pi_low)}–${number(estimate.pi_high)}`]);
        }
        for (const [label, value] of rows) stats.append(node('dt', '', t(label)), node('dd', '', value));
        content.append(stats, node('p', 'cvd-muted', t('Studies are distinct PMIDs. One study may contribute more than one eligible estimate.')),
            node('p', 'cvd-muted', `Recomputed from saved source record${estimate.source_record_numbers.length === 1 ? '' : 's'} ${estimate.source_record_numbers.join(', ')} after effect-measure conversion.`));
        if (estimate.evidence_pmids?.length) {
            const studies = node('details', 'cvd-study-links');
            studies.append(node('summary', '', t('View {count} source studies', {count: estimate.evidence_pmids.length})));
            const links = node('div', 'cvd-pmid-list');
            for (const pmid of estimate.evidence_pmids) {
                if (!/^\d+$/.test(pmid)) continue;
                const link = node('a', '', pmid);
                link.href = `https://pubmed.ncbi.nlm.nih.gov/${pmid}/`;
                link.target = '_blank';
                link.rel = 'noopener noreferrer';
                links.append(link);
            }
            studies.append(links);
            content.append(studies);
        }
        const actions = node('div', 'cvd-detail-links');
        for (const [label, url] of [['Open disease summary', summaryUrl(disease)]]) {
            const link = node('a', '', t(label));
            link.href = url;
            actions.append(link);
        }
        content.append(actions);
        $('cvd-close-detail').setAttribute('aria-label', t('Close result details'));
        if (!dialog.open) dialog.showModal();
    }

    function dot(exposure, disease, estimate) {
        const button = node('button', 'cvd-dot');
        const text = detailText(exposure, disease, estimate);
        button.type = 'button';
        const recovered=estimate.preprint_sources?.length>0;
        if(recovered)button.classList.add('preprint-derived');
        button.style.setProperty('--dot', recovered?'#000080':estimate.color);
        button.style.setProperty('--association',estimate.color);
        button.style.setProperty('--diameter', `${estimate.radius_px * 2}px`);
        button.dataset.direction = estimate.direction;
        button.dataset.studies = estimate.n_studies;
        button.setAttribute('aria-label', text.replaceAll('\n', '. '));
        button.addEventListener('mouseenter', () => showTooltip(button, text));
        button.addEventListener('focus', () => showTooltip(button, text));
        button.addEventListener('mouseleave', hideTooltip);
        button.addEventListener('blur', hideTooltip);
        button.addEventListener('click', () => showDetails(exposure, disease, estimate, measurement));
        return button;
    }

    function exposureLabel(exposure) {
        const label = node('th', 'cvd-exposure-label');
        label.scope = 'row';
        label.style.setProperty('--category', exposure.color);
        if (!exposure.education_link) {
            label.textContent = t(exposure.label);
            return label;
        }
        const education = node('a', 'cvd-exposure-education-link', t(exposure.label));
        education.href = exposure.education_link.url;
        education.target = '_blank';
        education.rel = 'noopener noreferrer';
        education.hreflang = exposure.education_link.fallback_locale || exposure.education_link.locale;
        const accessibleLabel = t(
            'Learn about {exposure} from {source} (opens in a new tab)',
            {exposure: t(exposure.label), source: exposure.education_link.source}
        );
        education.title = accessibleLabel;
        education.setAttribute('aria-label', accessibleLabel);
        label.append(education);
        return label;
    }

    function syncUrl() {
        const url = new URL(location.href);
        for (const [key, value] of [['measurement', measurement], ['q', $('cvd-search').value], ['category', $('cvd-category').value]]) {
            if (!value || value === 'all' || (key === 'measurement' && value === 'combined')) url.searchParams.delete(key);
            else url.searchParams.set(key, value);
        }
        history.replaceState(null, '', url.href);
    }

    function render() {
        if (!data) return;
        hideTooltip();
        const search = $('cvd-search').value.trim().toLocaleLowerCase();
        const category = $('cvd-category').value;
        const rows = exposures.filter(exposure => (category === 'all' || exposure.category === category)
            && [exposure.label, t(exposure.label), exposure.id.replaceAll('_', ' ')].some(label => label.toLocaleLowerCase().includes(search)));
        for (const button of root.querySelectorAll('[data-measurement]')) {
            button.setAttribute('aria-pressed', String(button.dataset.measurement === measurement));
        }
        for (const links of root.querySelectorAll('[data-download-mode]')) links.hidden = links.dataset.downloadMode !== measurement;
        $('cvd-matrix-title').textContent = t(measurement === 'combined' ? 'All exposure measurements' : 'Dietary intake or supplement');
        $('cvd-measurement-note').textContent = t(measurement === 'combined'
            ? 'Dietary intake, supplements and measured levels, as included by each source.'
            : 'Includes food, beverage, supplement and total intake.');
        $('cvd-coverage').textContent = t('{shown} / {total} exposure rows', {shown: rows.length, total: exposures.length});
        const settings = data.analysis_settings;
        const sexes = {both: 'Overall (both sexes)', male: 'Male', female: 'Female'};
        const source = settings.baseline_source === 'manual'
            ? `manual ${settings.manual_risk_percent}%`
            : 'disease-specific tables';
        $('cvd-snapshot').textContent = `${sexes[settings.sex] || settings.sex}; starting age ${settings.age}; ${settings.years} years; ${source} · `
            + t('Include subexposures: {mode}', {mode: t(data.include_subexposures === 'yes' ? 'Yes' : 'No')});
        let sourceLegend=$('cvd-preprint-legend');
        if(!sourceLegend){sourceLegend=node('p','preprint-derived');sourceLegend.id='cvd-preprint-legend';$('cvd-measurement-note').after(sourceLegend);}
        sourceLegend.hidden=!data.results.some(pair=>pair[measurement]?.preprint_sources?.length);sourceLegend.textContent='Navy: includes preprint-derived evidence (not peer reviewed); association is stated in each result.';
        const target = $('cvd-matrix');
        const scroll = [target.scrollLeft, target.scrollTop];
        target.replaceChildren();
        let dots = 0;
        if (rows.length) {
            const table = node('table', 'cvd-matrix');
            table.append(node('caption', 'cvd-sr-only', t('Exposure by CVD dot plot')));
            const head = node('thead');
            const header = node('tr');
            const corner = node('th', 'cvd-corner', t('Exposure / CVD'));
            corner.scope = 'col';
            header.append(corner);
            for (const disease of diseases) {
                const th = node('th', 'cvd-disease-label');
                th.scope = 'col';
                th.append(node('span', '', t(disease.label)));
                header.append(th);
            }
            head.append(header); table.append(head);
            let group, previousCategory;
            for (const exposure of rows) {
                if (exposure.category !== previousCategory) {
                    previousCategory = exposure.category;
                    group = node('tbody');
                    const categoryRow = node('tr', 'cvd-category-row');
                    const label = node('th');
                    label.scope = 'rowgroup'; label.colSpan = diseases.length + 1;
                    label.style.setProperty('--category', exposure.color);
                    label.append(node('span', '', t(exposure.category)));
                    categoryRow.append(label); group.append(categoryRow); table.append(group);
                }
                const row = node('tr', 'cvd-exposure-row');
                row.append(exposureLabel(exposure));
                for (const disease of diseases) {
                    const cell = node('td', 'cvd-cell');
                    const estimate = results.get(`${exposure.id}|${disease.id}`)?.[measurement];
                    if (estimate?.direction) { cell.append(dot(exposure, disease, estimate)); dots++; }
                    else {
                        const reason = t(omissions[estimate?.omission_reason || 'missing']);
                        cell.setAttribute('aria-label', reason); cell.title = reason;
                    }
                    row.append(cell);
                }
                group.append(row);
            }
            target.append(table);
        } else target.append(node('p', 'cvd-empty', t('No exposures match these filters.')));
        target.scrollLeft = scroll[0]; target.scrollTop = scroll[1];
        $('cvd-matrix-count').textContent = t('{results} results · {rows} exposure rows · {diseases} CVDs. Scroll within the matrix; names and headers stay visible.',
            {results: dots, rows: rows.length, diseases: diseases.length});
        const omitted = data.diseases.filter(disease => !disease.in_matrix).map(disease => t(disease.label));
        $('cvd-omitted').textContent = omitted.length ? t('Fewer than 3 eligible exposures in the combined results: {diseases}.', {diseases: omitted.join(' · ')}) : '';
        syncUrl();
    }

    function renderSizeLegend() {
        const legend = $('cvd-size-legend');
        legend.replaceChildren(node('span', '', t('Studies')));
        for (const n of [3, 10, 30, 100]) {
            const item = node('span');
            const circle = node('i');
            // Same area scale used for the classified cells in the snapshot.
            const diameter = 2 * Math.sqrt(16 + 128 * Math.max(0, Math.min(1, Math.log(n / 3) / Math.log(100 / 3))));
            circle.style.width = circle.style.height = `${diameter}px`;
            item.append(circle, document.createTextNode(n === 3 ? '1–3' : n === 100 ? '100+' : String(n)));
            legend.append(item);
        }
    }

    for (const button of root.querySelectorAll('[data-measurement]')) button.addEventListener('click', () => {
        measurement = button.dataset.measurement; render();
    });
    let debounce;
    $('cvd-search').addEventListener('input', () => { clearTimeout(debounce); debounce = setTimeout(render, 100); });
    $('cvd-category').addEventListener('change', render);
    $('cvd-filters').addEventListener('submit', event => event.preventDefault());
    $('cvd-filters').addEventListener('reset', event => {
        event.preventDefault(); $('cvd-search').value = ''; $('cvd-category').value = 'all'; render();
    });
    $('cvd-matrix').addEventListener('scroll', hideTooltip);
    window.addEventListener('resize', hideTooltip);
    document.addEventListener('keydown', event => { if (event.key === 'Escape') hideTooltip(); });
    $('cvd-close-detail').addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => { selectedDetail = null; });
    window.addEventListener('metaheart:languagechange', event => {
        renderSizeLegend();
        const language = event.detail?.language || window.MetaHeartI18n?.getLanguage?.() || 'en';
        if (settingsReady && (requestLocale !== language || root.dataset.ready === 'error')) loadSummary();
    });
    renderSizeLegend();
    async function loadSummary() {
        const sequence = ++requestSequence;
        const settings = activeSettings();
        requestLocale = window.MetaHeartI18n?.getLanguage?.() || 'en';
        updateDownloadLinks(settings);
        activeRequest?.abort();
        activeRequest = new AbortController();
        $('cvd-status').textContent = t('Recomputing summary matrices for the selected incidence settings…');
        $('cvd-status').classList.remove('cvd-error');
        root.dataset.ready = 'loading';
        try {
            const response = await fetch(applySettings(root.dataset.source, settings), {
                signal: activeRequest.signal, cache: 'no-store'
            });
            const payload = await jsonResponse(response);
            if (sequence !== requestSequence) return;
            data = payload;
            const retainedDiseases = new Set(data.matrix.disease_ids), retainedExposures = new Set(data.matrix.exposure_ids);
            diseases = data.diseases.filter(disease => retainedDiseases.has(disease.id));
            exposures = data.exposures.filter(exposure => retainedExposures.has(exposure.id));
            results = new Map(data.results.map(result => [`${result.exposure_id}|${result.disease_id}`, result]));
            const category = $('cvd-category').value || query.get('category') || 'all';
            const allCategories = node('option', '', t('All categories'));
            allCategories.value = 'all';
            $('cvd-category').replaceChildren(allCategories);
            for (const category of data.categories) {
                if (!exposures.some(exposure => exposure.category === category.label)) continue;
                const option = node('option', '', category.label); option.value = category.label; $('cvd-category').append(option);
            }
            if (!$('cvd-search').dataset.initialized) {
                $('cvd-search').value = query.get('q') || '';
                $('cvd-search').dataset.initialized = 'true';
            }
            if ([...$('cvd-category').options].some(option => option.value === category)) $('cvd-category').value = category;
            $('cvd-panel').hidden = !exposures.length;
            $('cvd-status').textContent = exposures.length ? '' : t('No CVDs meet the summary evidence thresholds yet.');
            if (dialog.open) dialog.close();
            render(); root.dataset.ready = 'true';
        } catch (error) {
            if (error.name === 'AbortError' || sequence !== requestSequence) return;
            $('cvd-status').textContent = error.message;
            $('cvd-status').classList.add('cvd-error'); root.dataset.ready = 'error';
            console.error('Across-CVD summary:', error);
        }
    }

    window.addEventListener('analysissettingschange', loadSummary);
    (async () => {
        if (window.AnalysisSettings?.ready) await window.AnalysisSettings.ready;
        else await new Promise(resolve => window.addEventListener('analysissettingsready', resolve, {once: true}));
        settingsReady = true;
        await loadSummary();
    })();
})();
