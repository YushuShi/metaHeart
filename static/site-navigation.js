(() => {
    'use strict';
    const header = document.querySelector('.site-header');
    if (!header) return;
    const sizeHeader = () => document.documentElement.style.setProperty('--site-header-height', `${header.getBoundingClientRect().height}px`);
    sizeHeader();
    if (window.ResizeObserver) new ResizeObserver(sizeHeader).observe(header);
    else window.addEventListener('resize', sizeHeader);

    // Keep population and language choices when moving between views.
    function syncLinks() {
        const current = new URL(location.href);
        const language = window.MetaHeartI18n?.getLanguage?.() || document.documentElement.lang || 'en';
        const modeControl = document.getElementById('include-subexposures');
        const includeMode = modeControl?.value || (typeof window.metaIncludeSubexposures === 'function' ? (window.metaIncludeSubexposures() ? 'yes' : 'no') : current.searchParams.get('include_subexposures') || 'yes');
        document.querySelectorAll('input[name="lang"]').forEach(field => { field.value = language; });
        document.querySelectorAll('input[name="include_subexposures"]').forEach(field => { field.value = includeMode; });
        const fields = {
            smoking_status: ['filter-smoking-status', 'summary-smoking-status', 'selection-smoking-status'],
            ethnicity: ['filter-ethnicity', 'summary-ethnicity', 'selection-ethnicity'],
            gender: ['filter-gender', 'summary-gender', 'selection-gender'],
            include_subexposures: ['include-subexposures'],
        };
        for (const link of header.querySelectorAll('a[data-site-link]')) {
            const url = new URL(link.href, location.href);
            for (const key of ['scope', 'disease', 'exposure', 'outcome', 'lang']) {
                if (current.searchParams.has(key)) url.searchParams.set(key, current.searchParams.get(key));
            }
            for (const [key, ids] of Object.entries(fields)) {
                const control = ids.map(id => document.getElementById(id)).find(Boolean);
                if (control) url.searchParams.set(key, control.value);
                else if (current.searchParams.has(key)) url.searchParams.set(key, current.searchParams.get(key));
            }
            const scope = document.getElementById('summary-scope');
            const disease = document.getElementById('disease');
            const selectionDisease = document.getElementById('selection-disease');
            const summaryDisease = document.getElementById('summary-disease');
            if (summaryDisease?.value) url.searchParams.set('disease', summaryDisease.value);
            if (scope?.value) url.searchParams.set('scope', scope.value);
            if (disease?.value) {
                url.searchParams.set('disease', disease.value);
                const key = disease.selectedOptions?.[0]?.dataset.scopeKey;
                if (key) url.searchParams.set('scope', key);
            }
            if (selectionDisease?.value) url.searchParams.set('disease', selectionDisease.value);
            const exposure = document.getElementById('selection-exposure') || document.getElementById('exposure');
            if (exposure?.value) url.searchParams.set('exposure', exposure.dataset.canonicalExposure || exposure.value);
            url.searchParams.set('lang', language);
            url.searchParams.set('include_subexposures', includeMode);
            link.href = url.pathname + url.search + url.hash;
        }
    }
    const initial = new URL(location.href);
    const diseaseControl = document.getElementById('disease');
    const wantedDisease = initial.searchParams.get('disease') || initial.searchParams.get('scope');
    if (diseaseControl && wantedDisease) {
        const selected = [...diseaseControl.options].find(option => option.value === wantedDisease || option.dataset.scopeKey === wantedDisease);
        if (selected) diseaseControl.value = selected.value;
    }
    const exposureControl = document.getElementById('exposure');
    if (exposureControl && initial.searchParams.has('exposure')) exposureControl.value = initial.searchParams.get('exposure');
    syncLinks();
    document.addEventListener('change', syncLinks);
    document.addEventListener('subexposureschange', syncLinks);
    window.addEventListener('metaheart:languagechange', syncLinks);
    document.addEventListener('submit', syncLinks, true);
    header.addEventListener('click', event => {
        if (event.target.closest('a[data-site-link]')) syncLinks();
    }, true);
})();
