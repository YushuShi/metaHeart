
let currentStudies = [];
let subexposureRequestSequence = 0;
let allStudies = []; // Store full dataset
let currentSort = { field: 'Quality Score', direction: 'asc' };
let lastHeadlineData = null; // Store original RR results for transformation
let lastHeadlineStudyCount = null;
let lastAnalysisContext = null;

function uiText(source, variables = {}) {
    if (window.MetaHeartI18n) return window.MetaHeartI18n.t(source, variables);
    return String(source).replace(/\{([a-zA-Z0-9_]+)\}/g, (match, key) => (
        Object.prototype.hasOwnProperty.call(variables, key) ? String(variables[key]) : match
    ));
}
let reviewStoreWarningShown = false;

// Global Error Handler for Debugging
window.onerror = function (msg, url, line, col, error) {
    console.error("Global Error:", msg, "at", url, ":", line);
    const errorMsg = document.getElementById('error-message');
    if (errorMsg) {
        errorMsg.textContent = uiText('JavaScript Error: {message} (at line {line})', { message: msg, line });
        errorMsg.classList.remove('hidden');
    }
};

document.addEventListener('DOMContentLoaded', async () => {
    console.log("MetaHeart JS Loaded");

    // Elements
    const elements = {
        outcome: document.getElementById('outcome'),
        exposure: document.getElementById('exposure'),
        exposureOptions: document.getElementById('exposure-options'),
        disease: document.getElementById('disease'),
        analyzeBtn: document.getElementById('analyze-btn'),
        updateBtn: document.getElementById('update-btn'),
        loading: document.getElementById('loading'),
        results: document.getElementById('results'),
        errorMsg: document.getElementById('error-message'),
        filterTiming: document.getElementById('filter-timing'),
        filterMinCases: document.getElementById('filter-min-cases'),
        filterQuality: document.getElementById('filter-quality'),
        filterMeasure: document.getElementById('filter-measure'),
        filterExposureType: document.getElementById('filter-exposure-type'),
        selectAllCheckbox: document.getElementById('select-all-checkbox'),
        selectAllBtn: document.getElementById('select-all-btn'),
        exportStudiesBtn: document.getElementById('export-studies-btn'),
        deselectAllBtn: document.getElementById('deselect-all-btn'),
        studiesTbody: document.querySelector('#studies-table tbody'),
        forestPlot: document.getElementById('forest-plot'),
        funnelPlot: document.getElementById('funnel-plot'),
        headlineResult: document.getElementById('headline-result'),
        pooledEs: document.getElementById('pooled-es'),
        pooledCi: document.getElementById('pooled-ci'),
        interpretation: document.getElementById('interpretation'),
        lastUpdated: document.getElementById('last-updated'),
        heterogeneityStats: document.getElementById('heterogeneity-stats'),
        valI2: document.getElementById('val-i2'),
        valTau2: document.getElementById('val-tau2'),
        valEggers: document.getElementById('val-eggers'),
        funnelInterpretation: document.getElementById('funnel-interpretation'),
        resultsInterpretation: document.getElementById('results-interpretation'),
        influenceSection: document.getElementById('influence-section'),
        baujatPlot: document.getElementById('baujat-plot'),
        looTbody: document.getElementById('loo-tbody'),
        synonymsBox: document.getElementById('synonyms-box'),
        synonymsPills: document.getElementById('synonyms-pills'),
        displayMeasure: document.getElementById('display-measure'),
        pooledLabel: document.getElementById('pooled-label'),
        pooledPowerAnalysis: document.getElementById('pooled-power-analysis'),
        pooledIncidence: document.getElementById('pooled-incidence'),
        baselineRiskLabel: document.getElementById('baseline-risk-label'),
        pooledPowerEsText: document.getElementById('pooled-power-es-text'),
        pooledPowerNTotal: document.getElementById('pooled-power-n-total'),
        pooledPowerCases: document.getElementById('pooled-power-cases'),
        powerAlpha: document.getElementById('power-alpha'),
        powerValue: document.getElementById('power-value'),
        powerSides: document.getElementById('power-sides'),
        powerEffect: document.getElementById('power-effect'),
        powerArms: document.getElementById('power-arms'),
        powerTextDisplay: document.getElementById('power-text-display'),
        alphaTextDisplay: document.getElementById('alpha-text-display'),
        sidesTextDisplay: document.getElementById('sides-text-display'),
        piContainer: document.getElementById('pi-container'),
        pooledPi: document.getElementById('pooled-pi'),
        pooledPowerPerGroup: document.getElementById('pooled-power-per-group')
    };

    function meetsDefaultJbiThreshold(study) {
        const rating = String(study['Quality Score'] || '').trim().toLowerCase();
        return rating === 'good' || rating === 'moderate';
    }

    function canonicalEffectMeasure(value) {
        const effectType = String(value || '')
            .toUpperCase()
            .replace(/[^A-Z]+/g, ' ')
            .trim();
        const aliases = {
            'RISK RATIO': 'RR',
            'RELATIVE RISK': 'RR',
            'INCIDENCE RATE RATIO': 'IRR',
            'ODDS RATIO': 'OR',
            'HAZARD RATIO': 'HR'
        };
        return aliases[effectType] || effectType;
    }

    function hasEligibleEffectMeasurement(study) {
        const eligibleType = ['RR', 'IRR', 'OR', 'HR']
            .includes(canonicalEffectMeasure(study['Effect Type']));
        const effect = Number(study['Effect Size']);
        const lower = Number(study['Lower CI']);
        const upper = Number(study['Upper CI']);
        return eligibleType && effect > 0 && lower > 0 && upper > 0 && lower <= effect && effect <= upper;
    }

    function itemizedJbiEntries(study) {
        if (!study.JBI || typeof study.JBI !== 'object' || Array.isArray(study.JBI)) return [];
        return Object.entries(study.JBI)
            .filter(([question]) => /^q\d+$/i.test(question))
            .sort(([a], [b]) => {
                const numberA = parseInt(a.replace(/[^0-9]/g, '')) || 0;
                const numberB = parseInt(b.replace(/[^0-9]/g, '')) || 0;
                return numberA - numberB;
            })
            .map(([question, answer]) => ({
                question: question.toUpperCase(),
                answer: String(answer || 'Unclear')
            }));
    }

    const jbiTooltip = document.createElement('div');
    jbiTooltip.className = 'jbi-tooltip';
    jbiTooltip.id = 'jbi-item-tooltip';
    jbiTooltip.setAttribute('role', 'tooltip');
    jbiTooltip.hidden = true;
    document.body.appendChild(jbiTooltip);

    function hideJbiTooltip() {
        jbiTooltip.hidden = true;
        jbiTooltip.replaceChildren();
    }

    function showJbiTooltip(anchor, qualityScore, entries) {
        jbiTooltip.replaceChildren();

        const heading = document.createElement('div');
        heading.className = 'jbi-tooltip-heading';
        heading.textContent = uiText('JBI Assessment:');
        jbiTooltip.appendChild(heading);

        const rating = document.createElement('div');
        rating.className = 'jbi-tooltip-rating';
        rating.textContent = uiText('Overall rating: {rating}', { rating: uiText(qualityScore) });
        jbiTooltip.appendChild(rating);

        if (entries.length) {
            const list = document.createElement('dl');
            list.className = 'jbi-tooltip-list';
            entries.forEach((entry) => {
                const question = document.createElement('dt');
                question.textContent = entry.question;
                const answer = document.createElement('dd');
                answer.textContent = uiText(entry.answer);
                list.append(question, answer);
            });
            jbiTooltip.appendChild(list);
        } else {
            const unavailable = document.createElement('div');
            unavailable.className = 'jbi-tooltip-unavailable';
            unavailable.textContent = uiText('Itemized JBI assessment is unavailable.');
            jbiTooltip.appendChild(unavailable);
        }

        jbiTooltip.hidden = false;
        jbiTooltip.style.visibility = 'hidden';
        const anchorRect = anchor.getBoundingClientRect();
        const tooltipRect = jbiTooltip.getBoundingClientRect();
        const margin = 8;
        const left = Math.min(
            window.innerWidth - tooltipRect.width - margin,
            Math.max(margin, anchorRect.left + (anchorRect.width - tooltipRect.width) / 2)
        );
        let top = anchorRect.bottom + margin;
        if (top + tooltipRect.height > window.innerHeight - margin) {
            top = Math.max(margin, anchorRect.top - tooltipRect.height - margin);
        }
        jbiTooltip.style.left = `${left}px`;
        jbiTooltip.style.top = `${top}px`;
        jbiTooltip.style.visibility = 'visible';
    }
    let exposures = [];

    function selectedExposureValue() {
        if (!elements.exposure) return '';
        const stored = elements.exposure.dataset.canonicalExposure;
        if (stored) return stored;
        const visibleValue = elements.exposure.value.trim();
        const resolved = exposures.find((exposure) => (
            exposure.toLowerCase() === visibleValue.toLowerCase()
            || uiText(exposure).toLowerCase() === visibleValue.toLowerCase()
        ));
        return resolved || visibleValue;
    }

    function setSelectedExposure(canonicalExposure) {
        if (!elements.exposure) return;
        const canonical = String(canonicalExposure || '').trim();
        if (!canonical) {
            delete elements.exposure.dataset.canonicalExposure;
            elements.exposure.value = '';
            return;
        }
        elements.exposure.dataset.canonicalExposure = canonical;
        elements.exposure.value = uiText(canonical);
    }

    function localizedAnalysisLabel(value) {
        const raw = String(value || '').trim();
        if (!raw) return raw;
        const normalized = raw.replace(/_/g, ' ').replace(/\s+/g, ' ').trim();
        const exposureMatch = exposures.find((exposure) => (
            exposure.toLowerCase() === normalized.toLowerCase()
        ));
        if (exposureMatch) return uiText(exposureMatch);

        const candidates = [raw, normalized];
        if (normalized) {
            candidates.push(normalized.charAt(0).toUpperCase() + normalized.slice(1).toLowerCase());
        }
        for (const candidate of candidates) {
            const translated = uiText(candidate);
            if (translated !== candidate) return translated;
        }
        return normalized;
    }

    function headlineDirection(measure, increased) {
        if (measure === 'OR') return uiText(increased ? 'increased odds' : 'decreased odds');
        if (measure === 'HR') return uiText(increased ? 'increased hazard' : 'decreased hazard');
        return uiText(increased ? 'increased risk' : 'decreased risk');
    }

    function resultsDirection(measure, increased) {
        if (measure === 'OR') return uiText(increased ? 'higher odds' : 'lower odds');
        if (measure === 'HR') return uiText(increased ? 'higher hazard' : 'lower hazard');
        return uiText(increased ? 'higher risk' : 'lower risk');
    }

    function heterogeneityInterpretation(i2, includeBetweenStudy) {
        let level;
        let implication;
        if (i2 < 25) {
            level = includeBetweenStudy ? 'low between-study heterogeneity' : 'low heterogeneity';
            implication = 'indicating consistent findings across the included studies';
        } else if (i2 < 50) {
            level = includeBetweenStudy ? 'moderate between-study heterogeneity' : 'moderate heterogeneity';
            implication = 'suggesting some variability in the results across studies';
        } else if (i2 < 75) {
            level = includeBetweenStudy ? 'substantial between-study heterogeneity' : 'substantial heterogeneity';
            implication = 'reflecting considerable variability across studies';
        } else {
            level = includeBetweenStudy ? 'very high between-study heterogeneity' : 'very high heterogeneity';
            implication = 'reflecting highly inconsistent results across studies';
        }
        return { level: uiText(level), implication: uiText(implication) };
    }

    function renderHeadlineInterpretation(measure, es, low, upp) {
        if (!elements.interpretation || !lastHeadlineData || !lastHeadlineData.interpretation) return;
        elements.interpretation.classList.remove('notranslate');
        elements.interpretation.removeAttribute('translate');

        const original = String(lastHeadlineData.interpretation);

        if (/statistically significant/i.test(original)) {
            // The server determines significance from the unrounded estimate.
            // Preserve that decision instead of recalculating it from the
            // two-decimal CI displayed in the browser.
            const isSignificant = !/not statistically significant/i.test(original);
            if (!isSignificant) {
                elements.interpretation.textContent = uiText('Not statistically significant');
                return;
            }
            const increased = /increased/i.test(original) || (!/decreased/i.test(original) && es > 1);
            elements.interpretation.textContent = uiText('Statistically significant ({direction})', {
                direction: headlineDirection(measure, increased)
            });
            return;
        }

        elements.interpretation.textContent = uiText(original);
    }

    function renderResultsInterpretation(measure, es, low, upp) {
        if (!elements.resultsInterpretation || !lastHeadlineData) return;
        elements.resultsInterpretation.classList.remove('notranslate');
        elements.resultsInterpretation.removeAttribute('translate');

        const original = String(lastHeadlineData.results_interpretation || '');
        elements.resultsInterpretation.style.display = original ? 'block' : 'none';
        if (!original) {
            elements.resultsInterpretation.textContent = '';
            return;
        }

        if (!/^The pooled analysis of \d+ studies yielded/i.test(original)) {
            elements.resultsInterpretation.textContent = uiText(original);
            return;
        }

        const i2 = Number(lastHeadlineData.i2);
        if (![es, low, upp, i2].every(Number.isFinite)) {
            elements.resultsInterpretation.textContent = uiText(original);
            return;
        }

        const countMatch = original.match(/^The pooled analysis of (\d+) studies/i);
        const count = countMatch ? countMatch[1] : String(lastHeadlineStudyCount || '');
        // The saved interpretation reflects the server's unrounded test;
        // displayed CI limits may round to exactly 1.00.
        const isSignificant = !/indicating no statistically significant association/i.test(original);
        const increased = es > 1;
        // Keep the labels tied to the analysis response. A user may edit the
        // controls before changing language or effect measure.
        const exposure = localizedAnalysisLabel(
            lastAnalysisContext ? lastAnalysisContext.exposure : selectedExposureValue()
        );
        const disease = localizedAnalysisLabel(
            lastAnalysisContext ? lastAnalysisContext.disease : selectedDiseaseValue()
        );
        const common = {
            count,
            estimate: es.toFixed(2),
            low: low.toFixed(2),
            high: upp.toFixed(2),
            exposure,
            disease,
            i2: i2.toFixed(2)
        };

        if (isSignificant) {
            const heterogeneity = heterogeneityInterpretation(i2, true);
            common.direction = resultsDirection(measure, increased);
            common.heterogeneity = heterogeneity.level;
            common.implication = heterogeneity.implication;
            const template = i2 >= 50
                ? 'The pooled analysis of {count} studies yielded an overall effect size of {estimate} (95% CI: {low}–{high}), suggesting that {exposure} is associated with a {direction} of {disease}. However, this association should be interpreted with caution, as there was {heterogeneity} (I² = {i2}%), {implication}.'
                : 'The pooled analysis of {count} studies yielded an overall effect size of {estimate} (95% CI: {low}–{high}), suggesting that {exposure} is associated with a {direction} of {disease}. These findings were supported by {heterogeneity} (I² = {i2}%), {implication}.';
            elements.resultsInterpretation.textContent = uiText(template, common);
            return;
        }

        const heterogeneity = heterogeneityInterpretation(i2, false);
        common.relationship = uiText(increased ? 'positive' : 'inverse');
        common.heterogeneity = heterogeneity.level;
        common.implication = heterogeneity.implication;
        elements.resultsInterpretation.textContent = uiText(
            'The pooled analysis of {count} studies yielded an effect size of {estimate} (95% CI: {low}–{high}), indicating no statistically significant association between {exposure} and {disease}. Although the point estimate suggests a potential {relationship} relationship, the confidence interval includes the null. These findings were accompanied by {heterogeneity} (I² = {i2}%), {implication}.',
            common
        );
    }

    function renderFunnelInterpretation() {
        if (!elements.funnelInterpretation || !lastHeadlineData) return;
        elements.funnelInterpretation.classList.remove('notranslate');
        elements.funnelInterpretation.removeAttribute('translate');
        const original = String(lastHeadlineData.funnel_interpretation || '');
        if (!original) {
            elements.funnelInterpretation.textContent = uiText('No interpretation available.');
            return;
        }

        const hasStudyCount = lastHeadlineStudyCount !== null
            && Number.isFinite(Number(lastHeadlineStudyCount));
        const studyCount = Number(lastHeadlineStudyCount);
        const hasEggerP = lastHeadlineData.eggers_p !== null
            && lastHeadlineData.eggers_p !== undefined
            && String(lastHeadlineData.eggers_p).trim() !== ''
            && Number.isFinite(Number(lastHeadlineData.eggers_p));
        const exposure = localizedAnalysisLabel(
            lastAnalysisContext ? lastAnalysisContext.exposure : selectedExposureValue()
        );
        const disease = localizedAnalysisLabel(
            lastAnalysisContext ? lastAnalysisContext.disease : selectedDiseaseValue()
        );
        if (hasStudyCount && studyCount < 10) {
            elements.funnelInterpretation.textContent = uiText(
                'Egger’s test was not performed because fewer than 10 studies were available. With a small number of studies, the test generally has insufficient power to reliably detect funnel plot asymmetry.'
            );
            return;
        }
        if (hasStudyCount && !hasEggerP) {
            elements.funnelInterpretation.textContent = uiText(
                'Egger’s test could not be reliably estimated for this meta-analysis.'
            );
            return;
        }
        if (hasStudyCount && hasEggerP) {
            const p = Number(lastHeadlineData.eggers_p).toFixed(4);
            const template = Number(lastHeadlineData.eggers_p) < 0.05
                ? 'Egger’s test indicates significant funnel plot asymmetry (p={p}) for the meta-analysis of {exposure} and {disease}. This finding suggests the presence of small-study effects, which may arise from publication bias or other sources of heterogeneity related to study size. The pooled estimate should therefore be interpreted with appropriate caution.'
                : 'Egger’s test does not indicate significant funnel plot asymmetry (p={p}) for the meta-analysis of {exposure} and {disease}. There is no statistical evidence of small-study effects based on this test, although the absence of significance does not rule out publication bias.';
            elements.funnelInterpretation.textContent = uiText(template, {
                p, exposure, disease
            });
            return;
        }

        let match = original.match(
            /^Egger's test indicates no significant funnel plot asymmetry \(p=([^)]*)\)\. The distribution of studies appears symmetric, suggesting a lower risk of publication bias\.$/i
        );
        if (match) {
            elements.funnelInterpretation.textContent = uiText(
                "Egger's test indicates no significant funnel plot asymmetry (p={p}). The distribution of studies appears symmetric, suggesting a lower risk of publication bias.",
                { p: match[1] }
            );
            return;
        }

        match = original.match(
            /^The significant funnel plot asymmetry \(Egger's p=([^)]*)\) indicates substantial publication bias in this meta-analysis on (.+) and (.+)\. This specific pattern suggests that smaller studies with smaller or null effects may be underrepresented, compromising the reliability of the pooled estimate and potentially leading to an overestimation of the true association\.$/i
        );
        if (match) {
            elements.funnelInterpretation.textContent = uiText(
                "The significant funnel plot asymmetry (Egger's p={p}) indicates substantial publication bias in this meta-analysis on {exposure} and {disease}. This specific pattern suggests that smaller studies with smaller or null effects may be underrepresented, compromising the reliability of the pooled estimate and potentially leading to an overestimation of the true association.",
                {
                    p: match[1],
                    exposure: localizedAnalysisLabel(match[2]),
                    disease: localizedAnalysisLabel(match[3])
                }
            );
            return;
        }

        match = original.match(/^Egger's test p-value: (.+)\.$/i);
        if (match) {
            elements.funnelInterpretation.textContent = uiText("Egger's test p-value: {p}.", { p: match[1] });
            return;
        }

        match = original.match(/^Formal Egger's testing requires at least (\d+) eligible studies\.$/i);
        if (match) {
            elements.funnelInterpretation.textContent = uiText(
                "Formal Egger's testing requires at least {count} eligible studies.",
                { count: match[1] }
            );
            return;
        }

        match = original.match(/^Egger’s test is generally not recommended when fewer than (\d+) studies are available\.$/i);
        if (match) {
            elements.funnelInterpretation.textContent = uiText(
                'Egger’s test is generally not recommended when fewer than {count} studies are available.',
                { count: match[1] }
            );
            return;
        }

        if (/^Insufficient studies to perform formal publication bias testing\.$/i.test(original)) {
            elements.funnelInterpretation.textContent = uiText(
                'Insufficient studies to perform formal publication bias testing.'
            );
            return;
        }

        if (/^Egger's test could not be estimated from the available studies\.$/i.test(original)) {
            elements.funnelInterpretation.textContent = uiText(
                "Egger's test could not be estimated from the available studies."
            );
            return;
        }

        if (/^No interpretation available\.$/i.test(original)) {
            elements.funnelInterpretation.textContent = uiText('No interpretation available.');
            return;
        }

        elements.funnelInterpretation.textContent = uiText(original);
    }

    window.addEventListener('metaheart:languagechange', () => {
        if (!elements.exposure) return;
        const canonical = elements.exposure.dataset.canonicalExposure;
        if (canonical) setSelectedExposure(canonical);
        if (elements.exposureOptions && elements.exposureOptions.style.display === 'block') {
            elements.exposure.dispatchEvent(new Event('input'));
        }
        if (elements.disease) updateBaselineIncidence();
    });

    // Verify critical elements
    for (const [name, el] of Object.entries(elements)) {
        if (!el && name !== 'funnelPlot') {
            console.warn(`Critical element missing: ${name}`);
        }
    }

    // Initialize Last Updated - removed default call to avoid showing current time on load

    // Exposure Input Handling
    if (elements.exposure) {
        setSelectedExposure(new URLSearchParams(location.search).get('exposure') || 'Vitamin A');

        let synonymsMap = {}; // { "soy": {core: "...", downstream: "..."}, ... }
        try {
            const [expRes, synRes, configRes] = await Promise.all([
                fetch('/api/exposures'),
                fetch('/api/synonyms'),
                fetch('/api/config')
            ]);
            if (expRes.ok) exposures = await expRes.json();
            if (synRes.ok) synonymsMap = await synRes.json();
            if (configRes.ok) {
                const configData = await configRes.json();
                if (configData.last_updated) {
                    updateLastUpdated(configData.last_updated);
                }
            }
        } catch (e) {
            console.error("Error fetching exposures/synonyms/config:", e);
        }

        // Show synonyms for current exposure value on load
        updateSynonymsBox(selectedExposureValue());

        function getSynEntry(val) {
            const lc = (val || '').toLowerCase().trim();
            // 1. Direct match with key
            let matchKey = Object.keys(synonymsMap).find(k => k.toLowerCase() === lc);

            // 2. Resolve to canonical key if the value is listed inside any core synonym list
            if (!matchKey) {
                matchKey = Object.keys(synonymsMap).find(k => {
                    const entry = synonymsMap[k];
                    if (!entry || !entry.core) return false;
                    const coreTerms = entry.core.split(',').map(t => t.trim().toLowerCase());
                    return coreTerms.includes(lc);
                });
            }

            // 3. Fallback to substring matching
            if (!matchKey) {
                matchKey = Object.keys(synonymsMap).find(k => lc.includes(k.toLowerCase()) || k.toLowerCase().includes(lc));
            }

            if (!matchKey) return null;
            const entry = synonymsMap[matchKey];
            return entry;
        }

        function cleanAndNormalizeTerms(terms, val) {
            const seen = new Set();
            const result = [];

            // Helper to clean apostrophes and trim
            const clean = (s) => (s || '').replace(/[’â€™Ã¢â‚¬â„¢]/g, "'").trim().toLowerCase();
            const valClean = clean(val);

            terms.forEach(term => {
                const cleaned = clean(term);
                if (!cleaned || cleaned === valClean || seen.has(cleaned)) {
                    return;
                }
                seen.add(cleaned);

                // Capitalize the term nicely for display
                let formatted = term.split(' ').map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ');

                // Keep some special acronyms uppercase
                if (formatted.toLowerCase() === '5-htp') formatted = '5-HTP';
                else if (formatted.toLowerCase() === 'bcaas') formatted = 'BCAAs';
                else if (formatted.toLowerCase() === 'cbd') formatted = 'CBD';
                else if (formatted.toLowerCase() === 'hmb') formatted = 'HMB';
                else if (formatted.toLowerCase() === 'msm') formatted = 'MSM';
                else if (formatted.toLowerCase() === 'nac') formatted = 'NAC';

                result.push(formatted);
            });

            return result;
        }

        function updateSynonymsBox(val) {
            if (!elements.synonymsBox || !elements.synonymsPills) return;
            const entry = getSynEntry(val);
            if (!entry && !val) {
                elements.synonymsBox.style.display = 'none';
                return;
            }

            const canonicalVal = val.trim();
            const primaryVal = uiText(canonicalVal);
            const rawSynonyms = entry && entry.core ? entry.core.split(',') : [];
            const cleanedSynonyms = cleanAndNormalizeTerms(rawSynonyms, canonicalVal)
                .filter(term => term.toLocaleLowerCase() !== primaryVal.toLocaleLowerCase());
            const coreTerms = [primaryVal].concat(cleanedSynonyms);

            const rawDownstream = entry && entry.downstream ? entry.downstream.split(',') : [];
            const downstreamTerms = cleanAndNormalizeTerms(rawDownstream, canonicalVal);

            const corePills = coreTerms.map((t, i) => `<span style="
                display:inline-block; padding: 3px 10px; border-radius: 20px;
                font-size: 0.8rem; font-weight: ${i === 0 ? 700 : 400};
                background: rgba(var(--primary-rgb),${i === 0 ? '0.15' : '0.06'});
                border: 1px solid rgba(var(--primary-rgb),${i === 0 ? '0.45' : '0.2'});
                color: #333;
            ">${t}</span>`).join('');

            const downstreamPills = downstreamTerms.map(t => `<span style="
                display:inline-block; padding: 3px 10px; border-radius: 20px;
                font-size: 0.8rem; font-weight: 400;
                background: rgba(100,100,100,0.07);
                border: 1px solid rgba(150,150,150,0.35);
                color: #555;
            ">${t}</span>`).join('');

            elements.synonymsPills.innerHTML = corePills + (downstreamPills ? '<span style="font-size:0.7rem;color:#999;align-self:center;padding:0 4px;">|</span>' + downstreamPills : '');
            elements.synonymsBox.style.display = (coreTerms.length > 0 || downstreamTerms.length > 0) ? 'block' : 'none';
        }

        function getDropdownMatches(val) {
            if (!val) return exposures.map(e => ({ label: e, value: e, hint: null }));

            const lc = val.toLowerCase();
            const results = [];
            const seen = new Set();

            exposures.forEach(exp => {
                if (exp.toLowerCase().includes(lc) || uiText(exp).toLowerCase().includes(lc)) {
                    results.push({ label: exp, value: exp, hint: null });
                    seen.add(exp.toLowerCase());
                }
            });

            // Also match against synonyms
            Object.entries(synonymsMap).forEach(([key, entry]) => {
                if (!entry) return;
                const synStr = typeof entry === 'string' ? entry : [entry.core, entry.downstream].filter(Boolean).join(',');
                const syns = synStr.split(',').map(s => s.trim()).filter(Boolean);
                const matchedSyn = syns.find(s => s.toLowerCase().includes(lc));
                if (!matchedSyn) return;

                // Find the canonical exposure name (case-insensitive key match)
                const canonical = exposures.find(e => e.toLowerCase() === key.toLowerCase()) || key;
                if (!seen.has(canonical.toLowerCase())) {
                    results.push({ label: canonical, value: canonical, hint: matchedSyn });
                    seen.add(canonical.toLowerCase());
                }
            });

            return results;
        }

        elements.exposure.addEventListener('input', () => {
            const val = elements.exposure.value;
            const stored = elements.exposure.dataset.canonicalExposure;
            if (stored && val.trim().toLowerCase() !== stored.toLowerCase()
                && val.trim().toLowerCase() !== uiText(stored).toLowerCase()) {
                delete elements.exposure.dataset.canonicalExposure;
            }
            updateSynonymsBox(selectedExposureValue());
            const matches = getDropdownMatches(val.toLowerCase ? val : val);

            if (elements.exposureOptions) {
                elements.exposureOptions.innerHTML = '';
                if (matches.length > 0) {
                    matches.forEach(match => {
                        const div = document.createElement('div');
                        if (match.hint) {
                            div.innerHTML = `${uiText(match.label)} <span style="font-size:0.8em; opacity:0.65; font-style:italic;">— ${match.hint}</span>`;
                        } else {
                            div.textContent = uiText(match.label);
                        }
                        div.addEventListener('click', () => {
                            setSelectedExposure(match.value);
                            elements.exposureOptions.style.display = 'none';
                            updateSynonymsBox(match.value);
                        });
                        elements.exposureOptions.appendChild(div);
                    });
                    elements.exposureOptions.style.display = 'block';
                } else {
                    elements.exposureOptions.style.display = 'none';
                }
            }
        });

        elements.exposure.addEventListener('focus', () => {
            elements.exposure.dispatchEvent(new Event('input'));
        });

        document.addEventListener('click', (e) => {
            if (elements.exposureOptions && !elements.exposure.contains(e.target) && !elements.exposureOptions.contains(e.target)) {
                elements.exposureOptions.style.display = 'none';
            }
        });
    }

    // Select All Logic (Fixed Nesting)
    if (elements.selectAllCheckbox) {
        elements.selectAllCheckbox.addEventListener('change', (e) => {
            const checkboxes = document.querySelectorAll('.study-checkbox');
            checkboxes.forEach(cb => cb.checked = !cb.disabled && e.target.checked);
        });
    }

    // Delegated Change Listener for Study Checkboxes
    document.addEventListener('change', (e) => {
        if (e.target && e.target.classList.contains('study-checkbox')) {
            if (elements.selectAllCheckbox) {
                const checkboxes = document.querySelectorAll('.study-checkbox');
                const checkedCount = Array.from(checkboxes).filter(cb => cb.checked).length;
                elements.selectAllCheckbox.checked = checkedCount === checkboxes.length;
                elements.selectAllCheckbox.indeterminate = checkedCount > 0 && checkedCount < checkboxes.length;
            }
        }
    });

    function firstStudyValue(study, keys) {
        for (const key of keys) {
            const value = study[key];
            if (value !== undefined && value !== null && String(value).trim()) {
                return String(value).trim();
            }
        }
        return '';
    }

    function demographicValue(study, keys) {
        const value = firstStudyValue(study, keys);
        return value && value !== '-' ? value : 'NA';
    }

    function studyIdentifier(study, type) {
        const isPmcid = type === 'PMCID';
        const direct = firstStudyValue(study, isPmcid
            ? ['PMCID', 'pmcid', 'PMC ID', 'pmc_id']
            : ['PMID', 'pmid']);
        const searchable = [
            direct,
            study.Study,
            study.Reference,
            study.Link,
            study.full_text_url,
            study['Full Text Link']
        ].filter(Boolean).join(' ');
        if (isPmcid) {
            const match = searchable.match(/\bPMC\s*:?\s*(\d+)\b/i);
            if (match) return `PMC${match[1]}`;
            return /^\d+$/.test(direct) ? `PMC${direct}` : '';
        }
        if (direct) {
            const directMatch = direct.match(/\d+/);
            if (directMatch) return directMatch[0];
        }
        const match = searchable.match(/(?:\bPMID\s*:?\s*|pubmed\.ncbi\.nlm\.nih\.gov\/)(\d+)\b/i);
        return match ? match[1] : '';
    }

    function csvCell(value) {
        let text = value === undefined || value === null ? '' : String(value);
        if (/^[\s]*[=+@]/.test(text) || (/^[\s]*-/.test(text) && Number.isNaN(Number(text)))) {
            text = `'${text}`;
        }
        return `"${text.replace(/"/g, '""')}"`;
    }

    function escapeStudyHtml(value) {
        return String(value ?? '').replace(/[&<>"']/g, character => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
        }[character]));
    }

    function studyFlag(study, displayKey, extractionKey) {
        return ['true', '1', 'yes'].includes(String(study[extractionKey] ?? study[displayKey]).toLowerCase());
    }

    function caseEstimationBadge(study) {
        if (!studyFlag(study, 'Cases Estimated', 'cases_estimated')) return '';
        const provenance = study['Case Estimation'] || study.case_estimation || {};
        const explanation = uiText('Estimated from N × the selected {risk}% cumulative incidence for {disease}.', {
            risk: provenance.risk_percent ?? '',
            disease: uiText(provenance.disease || study['Direct Disease'] || selectedDiseaseValue())
        });
        return `<span class="imputation-badge cases-estimated-badge" title="${escapeStudyHtml(explanation)}">${uiText('Cases estimated')}</span>`;
    }

    function derivationBadges(study) {
        const badges = [];
        if (study.provisional_chatgpt?.status === 'provisional') {
            badges.push('<span class="imputation-badge" title="Temporary reviewer selection. The original review is preserved.">Provisional ChatGPT estimate</span>');
        }
        if (study.paper_conflict) {
            badges.push('<span class="imputation-badge" title="' + escapeStudyHtml(study.paper_conflict) + '">Conflicting figures in article</span>');
        }
        if (study.r3_review) {
            const note = study.r3_review.history === 'Previous' ? 'Earlier review reconsidered' : 'Full-text review';
            badges.push('<span class="imputation-badge" title="' + escapeStudyHtml(note + ' · ' + study.r3_review.date) + '">December review</span>');
        }
        const pair = study.sex_combination;
        if (pair) {
            const detail = pair.method + '. ' + pair.ci_method + '. ' + pair.measure + ' ' +
                pair.effect.toFixed(3) + ' (' + pair.ci_lower.toFixed(3) + '–' + pair.ci_upper.toFixed(3) + ')';
            badges.push('<span class="imputation-badge" title="' + escapeStudyHtml(detail) + '">Sex strata pooled once</span>');
        }
        if (/wald/i.test(String(study.ci_method || ''))) {
            badges.push('<span class="imputation-badge" title="' + escapeStudyHtml(study.ci_method) + '">Derived Wald CI</span>');
        }
        return badges.join(' ');
    }

    function directionImputationBadge(study) {
        if (!studyFlag(study, 'Effect Direction Imputed', 'effect_direction_imputed')) return '';
        const reason = study.effect_direction_imputation_reason || study['Effect Direction Imputation Reason']
            || uiText('Default comparison direction assumed because it was not explicit in the article.');
        return `<span class="imputation-badge direction-imputed-badge" title="${escapeStudyHtml(reason)}">${uiText('Direction imputed')}</span>`;
    }

    function studyCount(value, allowZero = false) {
        if (value === null || value === undefined || typeof value === 'boolean'
            || String(value).trim() === '') return null;
        const number = Number(String(value).replace(/,/g, ''));
        return Number.isSafeInteger(number) && (allowZero ? number >= 0 : number > 0) ? number : null;
    }

    function selectedCaseBaseline() {
        return {...window.AnalysisSettings.get(), ...window.AnalysisSettings.baseline()};
    }

    function refreshEstimatedCaseMetadata(study) {
        return window.CaseCounts.refresh(study, selectedCaseBaseline());
    }

    function clearCohortSelectionForCandidates() {
        if (!window.AnalysisSettings?.get().keep_latest_cohort) return;
        for (const study of new Set([...allStudies, ...currentStudies])) {
            study.cohort_latest_excluded = false;
            delete study.cohort_selection_reason;
            delete study.sex_combination;
        }
    }

    function refreshCaseSelection() {
        window.CaseCounts.rememberSelection(currentStudies);
        clearCohortSelectionForCandidates();
        renderStudiesTable();
        window.CaseCounts.restoreSelection(currentStudies);
    }

    window.updateStudyCounts = (index, field, value) => {
        currentStudies[index][field] = window.CaseCounts.count(value, field === 'Cases');
        if (field === 'Sample Size') currentStudies[index].Participants = currentStudies[index][field];
        refreshCaseSelection();
    };

    function exportStudiesToCsv() {
        if (!currentStudies.length) {
            alert(uiText('No studies to export.'));
            return;
        }
        const columns = [
            'Row', 'Selected', 'Study', 'PMID', 'PMCID', 'Effect Type', 'Effect Size',
            'Lower CI', 'Upper CI', 'CI calculation', 'Both-sex calculation', 'Provisional reviewer selection', 'Review date', 'Article conflict', 'P Value', 'Sample Size', 'Cases', 'Estimated Cases', 'Minimum Cases',
            'Cases Estimated', 'Case Estimation', 'Effect Direction Imputed', 'Effect Direction Imputation Reason',
            'Include subexposures', 'Source exposure', 'Quality Score', 'VERIFY', 'Exclusion Flags', 'Article', 'Comparison',
            'Direct Disease', 'Displayed Disease', 'Disease Hierarchy Inherited',
            'Design', 'Timing', 'Continent', 'Gender', 'Ethnicity', 'Exposure Measurement', 'Measurement Group', 'Measurement Detail', 'Original Exposure Measurement', 'Exposure Measurement Override', 'Exposure Measurement Policy', 'Journal', 'Year', 'Link',
            'Reference cumulative incidence (%)', 'Reference sex', 'Reference starting age', 'Reference observation years', 'Reference risk source', 'Reference disease definition'
        ].map(column => uiText(column));
        const rows = currentStudies.map((study, index) => {
            refreshEstimatedCaseMetadata(study);
            const checkbox = document.querySelector(`.study-checkbox[data-index="${index}"]`);
            return [
                index + 1,
                uiText(checkbox && checkbox.checked ? 'Yes' : 'No'),
                study.Study,
                studyIdentifier(study, 'PMID'),
                studyIdentifier(study, 'PMCID'),
                study['Effect Type'],
                study['Effect Size'],
                study['Lower CI'],
                study['Upper CI'],
                study.ci_method || '',
                study.sex_combination ? JSON.stringify(study.sex_combination) : '',
                study.provisional_chatgpt?.status === 'provisional' ? 'ChatGPT' : '',
                study.r3_review?.date || '', study.paper_conflict || '',
                study['P Value'],
                study.Participants || study['Sample Size'],
                study.Cases,
                study['Estimated Cases'],
                window.CaseCounts.minimum(elements.filterMinCases?.value),
                studyFlag(study, 'Cases Estimated', 'cases_estimated'),
                study['Case Estimation'] ? JSON.stringify(study['Case Estimation']) : '',
                studyFlag(study, 'Effect Direction Imputed', 'effect_direction_imputed'),
                study.effect_direction_imputation_reason || study['Effect Direction Imputation Reason'] || '',
                window.metaIncludeSubexposures && !window.metaIncludeSubexposures() ? 'No' : 'Yes',
                study.subexposure_source || selectedExposureValue(),
                study['Quality Score'],
                study.verifications || 0,
                study.exclusion_flags || 0,
                study.Reference,
                study.comparison_type,
                study['Direct Disease'],
                study['Displayed Disease'],
                study['Disease Hierarchy Inherited'],
                study.Design,
                study.Timing,
                study.Continent,
                demographicValue(study, ['Gender', 'gender', 'Sex', 'sex']),
                demographicValue(study, ['Ethnicity', 'ethnicity']),
                study.exposure_measurement_type || 'NA',
                study.exposure_measurement_type === 'dietary_intake' ? 'Dietary intake or supplement'
                    : study.exposure_measurement_type === 'human_biospecimen' ? 'Human biospecimen' : (study.exposure_measurement_type || 'NA'),
                study.exposure_measurement_detail || '',
                study.exposure_measurement_type_original || 'NA',
                study.exposure_measurement_overridden === true,
                study.exposure_measurement_policy ? JSON.stringify(study.exposure_measurement_policy) : '',
                study.Journal,
                study.Year,
                study.Link,
                window.AnalysisSettings.baseline().risk_percent ?? '',
                window.AnalysisSettings.get().sex,
                window.AnalysisSettings.get().age,
                window.AnalysisSettings.get().years,
                window.AnalysisSettings.get().baseline_source,
                window.AnalysisSettings.baseline().source_disease || ''
            ];
        });
        const csv = [columns, ...rows].map(row => row.map(csvCell).join(',')).join('\r\n');
        const blob = new Blob([`\uFEFF${csv}`], { type: 'text/csv;charset=utf-8' });
        const scope = [selectedDiseaseValue(), selectedExposureValue()]
            .filter(Boolean)
            .join('_')
            .toLowerCase()
            .replace(/[^a-z0-9]+/g, '_')
            .replace(/^_+|_+$/g, '');
        const downloadUrl = URL.createObjectURL(blob);
        const anchor = document.createElement('a');
        anchor.href = downloadUrl;
        anchor.download = `metaheart_extracted_studies${scope ? `_${scope}` : ''}.csv`;
        anchor.style.display = 'none';
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        setTimeout(() => URL.revokeObjectURL(downloadUrl), 0);
    }

    // Select All / Export / Deselect All Buttons
    if (elements.selectAllBtn) {
        elements.selectAllBtn.addEventListener('click', () => {
            const checkboxes = document.querySelectorAll('.study-checkbox');
            checkboxes.forEach(cb => cb.checked = !cb.disabled);
            if (elements.selectAllCheckbox) {
                elements.selectAllCheckbox.checked = true;
                elements.selectAllCheckbox.indeterminate = false;
            }
        });
    }
    if (elements.exportStudiesBtn) {
        elements.exportStudiesBtn.addEventListener('click', exportStudiesToCsv);
    }
    if (elements.deselectAllBtn) {
        elements.deselectAllBtn.addEventListener('click', () => {
            const checkboxes = document.querySelectorAll('.study-checkbox');
            checkboxes.forEach(cb => cb.checked = false);
            if (elements.selectAllCheckbox) {
                elements.selectAllCheckbox.checked = false;
                elements.selectAllCheckbox.indeterminate = false;
            }
        });
    }

    // Filtering
    if (elements.filterTiming) elements.filterTiming.addEventListener('change', applyFilters);
    if (elements.filterMinCases) elements.filterMinCases.addEventListener('input', refreshCaseSelection);
    if (elements.filterQuality) elements.filterQuality.addEventListener('change', applyFilters);
    if (elements.filterMeasure) elements.filterMeasure.addEventListener('change', applyFilters);
    if (elements.filterExposureType) {
        elements.filterExposureType.addEventListener('change', () => {
            applyFilters();
            if (elements.updateBtn) {
                elements.updateBtn.click();
            }
        });
    }

    // Quality chooses inclusion; all grades remain visible for review.
    function selectedQualityFilter() {
        return elements.filterQuality ? elements.filterQuality.value : 'Moderate+';
    }

    function fairQualityRequested() {
        return selectedQualityFilter() === 'All';
    }

    function qualitySelectionRow(study) {
        if (!fairQualityRequested() || study.fair_quality_opt_in_available !== true) return study;
        // The server supplies only the fields its quality-only review permits.
        return { ...study, ...(study.fair_quality_selection_overrides || {}) };
    }

    function matchesQualitySelection(study) {
        const grade = String(study['Quality Score'] || '').trim().toLowerCase();
        if (grade === 'fair') return fairQualityRequested() && study.fair_quality_opt_in_available === true;
        if (selectedQualityFilter() === 'Good') return grade === 'good';
        return grade === 'good' || grade === 'moderate';
    }

    function applyFilters() {
        window.CaseCounts.rememberSelection(currentStudies);
        clearCohortSelectionForCandidates();
        const timing = elements.filterTiming ? elements.filterTiming.value : 'All';
        const measure = elements.filterMeasure ? elements.filterMeasure.value : 'All';
        const exposureType = elements.filterExposureType ? elements.filterExposureType.value : 'Anything';

        function matchesStudyDesign(study, selected) {
            const normalize = value => String(value || '').trim().toLowerCase()
                .replace(/[_\u2010-\u2015\u2212]/g, '-').replace(/\s+/g, ' ');
            const filter = normalize(selected);
            if (!filter || filter === 'all') return true;

            const design = normalize(study.Design);
            // An observational analysis within a trial retains its own recorded design.
            const trialPosition = design.search(/\b(?:rcts?|trials?)\b/);
            const observationalPosition = design.search(/\bobservational\b/);
            const observational = /\b(?:cohort|case[ -]?(?:control|referent)|cross[ -]?sectional|ecological|biomarker[ -]analysis)\b/.test(design) ||
                (observationalPosition >= 0 && (trialPosition < 0 || observationalPosition < trialPosition));
            const clinicalTrial = !observational && !/\btrial[ -]emulation\b/.test(design) && (
                trialPosition >= 0 ||
                (/\brandomi[sz]ed\b/.test(design) && !/\bnon[ -]?randomi[sz]ed\b/.test(design) &&
                    /\b(?:intervention|controlled|treatment)\b/.test(design))
            );
            if (/^clinical trials?$/.test(filter)) return clinicalTrial;
            if (filter !== 'prospective' && filter !== 'retrospective') return false;

            const temporal = filter === 'prospective' ? /\bprospective\b/ : /\bretrospective\b/;
            // Design is authoritative; Timing is only a legacy temporal fallback.
            if (/\b(?:prospective|retrospective)\b/.test(design)) return temporal.test(design);
            if (clinicalTrial) return false;
            return temporal.test(normalize(study.Timing));
        }

        currentStudies = allStudies.filter(study => {
            if (!matchesStudyDesign(study, timing)) return false;
            // Quality affects selection, not whether an extracted row is visible.
            if (measure !== 'All' && canonicalEffectMeasure(study['Effect Type']) !== measure) return false;

            const studyExpType = study.exposure_measurement_type || 'unclear';
            if (exposureType === 'Dietary intake or supplement') {
                if (studyExpType !== 'dietary_intake') return false;
            } else if (exposureType === 'Human biospecimen only') {
                if (studyExpType !== 'human_biospecimen') return false;
            }
            return true;
        });

        sortCurrentStudies();
        renderStudiesTable();
        window.CaseCounts.restoreSelection(currentStudies);
    }

    function selectedDiseaseOption() {
        return elements.disease && elements.disease.selectedOptions
            ? elements.disease.selectedOptions[0]
            : null;
    }

    function selectedDiseaseValue() {
        const option = selectedDiseaseOption();
        return option && option.dataset.disease
            ? option.dataset.disease
            : (elements.disease ? elements.disease.value : '');
    }

    function selectedBaselineRisk() {
        if (window.AnalysisSettings) return window.AnalysisSettings.p0();
        const option = selectedDiseaseOption();
        const risk = Number(option && option.dataset.baselineRisk);
        return Number.isFinite(risk) && risk > 0 && risk < 1 ? risk : NaN;
    }

    function studyBaselineRisk(study) {
        return selectedBaselineRisk();
    }

    function updateBaselineIncidence() {
        if (!elements.disease || !elements.pooledIncidence) return;
        const risk = selectedBaselineRisk();
        const option = selectedDiseaseOption();
        const configuredPercent = window.AnalysisSettings ? risk * 100 : Number(option && option.dataset.baselineRiskPercent);
        const percent = Number.isFinite(configuredPercent) ? configuredPercent : risk * 100;
        const displayPercent = Number.isFinite(percent) ? String(Number(percent.toFixed(10))) : '';
        elements.pooledIncidence.value = displayPercent;
        if (elements.baselineRiskLabel) elements.baselineRiskLabel.textContent = displayPercent || 'Unavailable';
        updatePooledPowerAnalysis();
    }

    let lastKeepLatestCohort = window.AnalysisSettings?.get().keep_latest_cohort || false;
    let lastIncludePreprints = window.AnalysisSettings?.get().include_preprints || false;
    window.addEventListener('analysissettingsready', () => {lastKeepLatestCohort=window.AnalysisSettings.get().keep_latest_cohort;lastIncludePreprints=window.AnalysisSettings.get().include_preprints;updateBaselineIncidence();});
    window.addEventListener('analysissettingschange', () => {
        const sourceChanged = window.AnalysisSettings.get().include_preprints !== lastIncludePreprints;
        lastIncludePreprints = window.AnalysisSettings.get().include_preprints;
        if(sourceChanged){runAnalysis();return;}
        const keepLatest = window.AnalysisSettings.get().keep_latest_cohort;
        if (keepLatest !== lastKeepLatestCohort) {
            lastKeepLatestCohort = keepLatest;
            if (allStudies.length || !elements.loading.classList.contains('hidden')) {runAnalysis();return;}
        }
        ++subexposureRequestSequence;
        updateBaselineIncidence();
        if (currentStudies.length) {
            refreshCaseSelection();
            elements.updateBtn.disabled = false;
            elements.updateBtn.click();
        } else if (!elements.loading.classList.contains('hidden')) runAnalysis();
    });

    if (elements.disease) {
        elements.disease.addEventListener('change', () => {
            ++subexposureRequestSequence;
            elements.loading.classList.add('hidden');
            updateBaselineIncidence();
            if (elements.results) elements.results.classList.add('hidden');
            lastHeadlineData = null;
            lastHeadlineStudyCount = null;
            lastAnalysisContext = null;
            allStudies = [];
            currentStudies = [];
        });
        updateBaselineIncidence();
    }

    if (elements.analyzeBtn) {
        elements.analyzeBtn.addEventListener('click', runAnalysis);
    }

    function selectedStudiesFromTable() {
        return Array.from(document.querySelectorAll('.study-checkbox'))
            .filter((checkbox) => checkbox.checked && !checkbox.disabled)
            .map((checkbox) => currentStudies[Number(checkbox.dataset.index)])
            .filter(Boolean);
    }

    async function requestReanalysis(selectedStudies, analysisContext) {
        const requestSequence = subexposureRequestSequence;
        const context = analysisContext || lastAnalysisContext || {
            disease: selectedDiseaseValue(),
            exposure: selectedExposureValue()
        };
        const response = await fetch('/reanalyze', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                analysis_settings: window.AnalysisSettings.get(),
                min_cases: window.CaseCounts.minimum(elements.filterMinCases?.value),
                include_subexposures: window.metaIncludeSubexposures ? window.metaIncludeSubexposures() : true,
                studies: selectedStudies,
                disease: context.disease,
                exposure: context.exposure,
                outcome: elements.outcome ? elements.outcome.value : 'Incidence',
                exclude_meta: true,
                quality_filter: selectedQualityFilter(),
                allow_fair_quality: fairQualityRequested()
            })
        });
        const data = await response.json();
        if (requestSequence !== subexposureRequestSequence) {
            const error = new Error("Analysis mode changed");
            error.name = "AbortError";
            throw error;
        }
        if (!response.ok || data.error) {
            throw new Error(uiText(data.error || `Server returned ${response.status}: ${response.statusText}`));
        }
        return data;
    }

    // Run Analysis Function
    document.addEventListener('subexposureschange', () => {
        if (allStudies.length || lastAnalysisContext || (elements.loading && !elements.loading.classList.contains('hidden'))) runAnalysis();
        else subexposureRequestSequence += 1;
    });

    async function runAnalysis() {
        const requestSequence = ++subexposureRequestSequence;
        await window.AnalysisSettings.ready;
        if (requestSequence !== subexposureRequestSequence) return;
        const disease = selectedDiseaseValue();
        const exposure = selectedExposureValue();
        const outcome = elements.outcome.value;
        const excludeMeta = true;

        if (!disease || !exposure) {
            alert(uiText('Please enter both disease and exposure.'));
            return;
        }

        elements.loading.classList.remove('hidden');
        elements.results.classList.add('hidden');
        elements.errorMsg.classList.add('hidden');

        try {
            const response = await fetch('/analyze', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                analysis_settings: window.AnalysisSettings.get(),
                min_cases: window.CaseCounts.minimum(elements.filterMinCases?.value),
                quality_filter: selectedQualityFilter(), allow_fair_quality: fairQualityRequested(),
                include_subexposures: window.metaIncludeSubexposures ? window.metaIncludeSubexposures() : true,
                    disease,
                    exposure,
                    outcome,
                    exclude_meta: excludeMeta
                })
            });

            let data;
            try {
                data = await response.json();
            } catch (jsonErr) {
                // Ignore json parse error if not JSON
            }

            if (requestSequence !== subexposureRequestSequence) return;
            if (!response.ok) {
                const errMsg = (data && data.error) ? data.error : `Server returned ${response.status}: ${response.statusText}`;
                throw new Error(errMsg);
            }

            if (data && data.error) {
                elements.errorMsg.textContent = data.error;
                elements.errorMsg.classList.remove('hidden');
            } else {
                if (data.review_store_available === false && !reviewStoreWarningShown) {
                    reviewStoreWarningShown = true;
                    alert(uiText('Article flag status is temporarily unavailable. The evidence results are still shown, but do not rely on the displayed flag counts.'));
                }
                allStudies = Array.isArray(data.studies) ? data.studies : [];
                applyFilters();
                const analysisContext = { disease, exposure };
                let displayedAnalysis = data;

                const selectedStudies = selectedStudiesFromTable();
                if (selectedStudies.length > 0) {
                    displayedAnalysis = await requestReanalysis(selectedStudies, analysisContext);
                } else {
                    // A Fair-only scope still has evidence worth displaying.
                    displayedAnalysis = { ...data, headline: null, plot_url: null,
                        funnel_plot_url: null, baujat_plot_url: null,
                        summary_html: '<p>Screened evidence is listed for review. No studies currently meet the pooling criteria for this category.</p>' };
                }

                if (requestSequence !== subexposureRequestSequence) return;
                updateResultsUI(displayedAnalysis, analysisContext);
                elements.results.classList.remove('hidden');
            }
        } catch (e) {
            if (requestSequence !== subexposureRequestSequence || e.name === "AbortError") return;
            elements.errorMsg.textContent = uiText(
                'Error: {message}. Please check your connection and server status.',
                { message: e.message }
            );
            elements.errorMsg.classList.remove('hidden');
            console.error("Analyze error:", e);
        } finally {
            if (requestSequence === subexposureRequestSequence) elements.loading.classList.add('hidden');
        }
    }

    // Update (Re-analyze) Logic
    if (elements.updateBtn) {
        elements.updateBtn.addEventListener('click', async () => {
            const selectedStudies = selectedStudiesFromTable();

            if (selectedStudies.length === 0) {
                updateResultsUI({headline:null, studies:currentStudies, plot_url:null, funnel_plot_url:null, baujat_plot_url:null,
                    summary_html:'<p>No studies meet the selected pooling criteria.</p>'}, lastAnalysisContext);
                return;
            }

            elements.updateBtn.textContent = uiText('Updating...');
            elements.updateBtn.disabled = true;
            const analysisContext = lastAnalysisContext || {
                disease: selectedDiseaseValue(),
                exposure: selectedExposureValue()
            };

            try {
                const data = await requestReanalysis(selectedStudies, analysisContext);
                const currentMode = window.metaIncludeSubexposures && !window.metaIncludeSubexposures() ? 'no' : 'yes';
                if (data.include_subexposures && data.include_subexposures !== currentMode) return;
                updateResultsUI(data, analysisContext);
            } catch (e) {
                if (e.name === "AbortError") return;
                console.error("Update error:", e);
                alert(`${uiText('Failed to update analysis.')} ${e.message}`);
            } finally {
                elements.updateBtn.textContent = uiText('Update Analysis');
                elements.updateBtn.disabled = false;
            }
        });
    }

    // Render Table
    function renderStudiesTable() {
        if (!elements.studiesTbody) return;
        elements.studiesTbody.innerHTML = '';

        currentStudies.forEach((study, index) => {
            const sourceStudy = study;
            study = qualitySelectionRow(study);
            const tr = document.createElement('tr');
            if(study.preprint_derived===true)tr.classList.add('preprint-derived');
            const outcomeTerm = 'Cases';

            if (study.verification_status === 'review_requested') tr.style.backgroundColor = '#fff8e1';


            const caseCounts = refreshEstimatedCaseMetadata(study);
            if (study !== sourceStudy) refreshEstimatedCaseMetadata(sourceStudy);
            const casesVal = caseCounts.reported ?? NaN;
            const finalCasesVal = caseCounts.value ?? NaN;
            const passesMinimum = window.CaseCounts.meetsMinimum(caseCounts.value, elements.filterMinCases?.value);
            const eligibleEffectMeasurement = hasEligibleEffectMeasurement(study);
            const minCases = elements.filterMinCases ? (parseInt(elements.filterMinCases.value) || 0) : 0;
            const qualityScore = String(study['Quality Score'] || 'Fair');
            const qualityIsEligible = matchesQualitySelection(study);
            const isFair = qualityScore.trim().toLowerCase() === 'fair';
            const hierarchyNotSelected = study.subexposure_pooling_selected === false;
            const reviewHoldReason = study.manual_review_pending ? (study.display_only_reason || study.pooling_exclusion_reason || "Manual review is pending; this study is not pooled.") : "";
            const parentProjectionIsPoolable = !(
                study.pool_in_parent_meta_analysis === false
                || String(study.pool_in_parent_meta_analysis).toLowerCase() === 'false'
                || study.pool_in_exposure_parent_meta_analysis === false
                || study.pool_in_disease_parent_meta_analysis === false
            );
            const jbiEntries = itemizedJbiEntries(study);
            const isChecked = (study.cohort_latest_excluded !== true && !reviewHoldReason && !hierarchyNotSelected && parentProjectionIsPoolable && qualityIsEligible && eligibleEffectMeasurement && passesMinimum) ? 'checked' : '';

            // Build Exclusion Reason Title
            let unselectedReason = "";
            if (!isChecked) {
                if (study.cohort_latest_excluded === true) unselectedReason = study.cohort_selection_reason;
                else if (reviewHoldReason) unselectedReason = reviewHoldReason;
                else if (!parentProjectionIsPoolable) unselectedReason = uiText('Counted as inherited evidence but not pooled as a parent-endpoint estimate');
                else if (hierarchyNotSelected && !isFair) unselectedReason = study.subexposure_pooling_reason || 'Not selected for pooling in this hierarchy view';
                else if (!qualityIsEligible) unselectedReason = uiText('Excluded by default: JBI rating is below Moderate');
                else if (!eligibleEffectMeasurement) unselectedReason = uiText('Excluded from meta-analysis: effect measurement must be RR, IRR, OR, or HR');
                else if (minCases > 0 && isNaN(finalCasesVal)) unselectedReason = uiText('Excluded: Cases not specified or invalid');
                else if (finalCasesVal < minCases) {
                    const isEst = isNaN(casesVal);
                    unselectedReason = uiText('Excluded: Cases < {minimum}{estimated}', {
                        minimum: minCases,
                        estimated: isEst ? uiText(' (estimated)') : ''
                    });
                }
            }

            if (study.verification_status === 'review_requested') {
                tr.style.backgroundColor = '#fff8e1';
            } else if (!isChecked) {
                tr.style.opacity = '0.6'; // Make initially excluded rows look slightly faded
                tr.style.backgroundColor = 'rgba(200, 200, 200, 0.15)';
            }

            tr.innerHTML = `
                <td style="text-align: center; padding: 0.75rem; vertical-align: middle;">
                    <button class="expand-btn" data-index="${index}" style="background: none; border: none; color: var(--primary); padding: 0; cursor: pointer; font-size: 1.1rem; width: 100%; display: flex; align-items: center; justify-content: center; transition: transform 0.2s;" onclick="window.toggleStudyDetails(${index}, this)">▶</button>
                </td>
                <td><input type="checkbox" class="study-checkbox" data-index="${index}" ${passesMinimum && study.cohort_latest_excluded !== true ? '' : 'disabled'} ${isChecked} ${(reviewHoldReason || (isFair && !study.fair_quality_opted_in) || hierarchyNotSelected) ? 'disabled title="Displayed for review; not selected for pooling in this view."' : ''}></td>
                <td>${index + 1}</td>
                <td title="${escapeStudyHtml(unselectedReason)}">
                    <a href="${study.Link}" target="_blank" class="notranslate" translate="no" style="color: var(--primary); text-decoration: none; font-weight: 800;">
                        ${(() => {
                            let parts = study.Study.split(' ');
                            let first = parts[0].toLowerCase();
                            if (first === 'van' || first === 'de' || first === 'la' || first === 'al') {
                                let nameParts = [];
                                for (let p of parts) {
                                    if (p === 'et' || p.startsWith('(')) break;
                                    nameParts.push(p);
                                }
                                if (nameParts.length > 1) nameParts.pop();
                                return nameParts.join(' ') + ' et al.';
                            }
                            return parts[0] + ' et al.';
                        })()}
                    </a>
                    ${study.preprint_derived ? '<div><strong>Preprint-derived evidence</strong></div>' : ''}
                    ${study['Cohort Name'] ? `<div class="notranslate" translate="no" style="font-size:0.75em; margin-top:0.2rem;" title="${escapeStudyHtml(study['Cohort Publication Date'] || '')}">${escapeStudyHtml(study['Cohort Name'])}</div>` : ''}
                </td>
                <td>
                    <div style="display: flex; flex-direction: column; gap: 2px;">
                        <div style="display: flex; align-items: center; gap: 2px;">
                            <span class="notranslate" translate="no" style="font-size: 0.7em; min-width: 20px;">${study['Effect Type'] || 'NA'}</span>
                            <input type="number" step="0.001" value="${Number.isFinite(parseFloat(study['Effect Size'])) ? parseFloat(study['Effect Size']).toFixed(3) : ''}" placeholder="NA"
                                   style="width: 60px; font-size: 0.8em;"
                                   onchange="currentStudies[${index}]['Effect Size'] = parseFloat(this.value)">
                        </div>
                        ${(() => {
                            const es = parseFloat(study['Effect Size']);
                            const type = canonicalEffectMeasure(study['Effect Type']);
                            if (!isNaN(es)) {
                                const directDisease = study['Direct Disease'];
                                if (directDisease && directDisease !== '-' && directDisease !== selectedDiseaseValue()) return '';
                                if (window.AnalysisSettings?.baseline().rare_event_approximation && ['OR', 'HR'].includes(type)) {
                                    return `<div style="font-size: 0.65em; color: #777; padding-left: 2px;" title="${uiText('Aortic stenosis: HR = RR = OR under the rare-event approximation.')}">${uiText('Est. RR:')} <span class="notranslate" translate="no">${es.toFixed(3)}</span></div>`;
                                }
                                const p0 = selectedBaselineRisk();
                                if (!Number.isFinite(p0) || p0 <= 0 || p0 >= 1) return '';
                                const pctText = (p0 * 100).toFixed(1).replace('.0', '') + '%';
                                if (type === 'OR' || type === 'ODDS RATIO') {
                                    const rr = es / (1 - p0 + (p0 * es));
                                    return `<div style="font-size: 0.65em; color: #777; padding-left: 2px;" title="${uiText('Estimated Relative Risk (assuming {risk} baseline risk)', { risk: pctText })}">${uiText('Est. RR:')} <span class="notranslate" translate="no">${rr.toFixed(3)}</span></div>`;
                                } else if (type === 'HR' || type === 'HAZARD RATIO' || type === 'IRR' || type === 'INCIDENCE RATE RATIO') {
                                    const rr = (1 / p0) * (1 - Math.exp(es * Math.log(1 - p0)));
                                    return `<div style="font-size: 0.65em; color: #777; padding-left: 2px;" title="${uiText('Estimated Relative Risk (assuming {risk} baseline risk)', { risk: pctText })}">${uiText('Est. RR:')} <span class="notranslate" translate="no">${rr.toFixed(3)}</span></div>`;
                                }
                            }
                            return '';
                        })()}
                        ${directionImputationBadge(study)}
                        ${derivationBadges(study)}
                    </div>
                </td>
                <td>
                    <div style="display: flex; gap: 2px;">
                        <input type="number" step="0.001" value="${Number.isFinite(parseFloat(study['Lower CI'])) ? parseFloat(study['Lower CI']).toFixed(3) : ''}" placeholder="NA" style="width: 50px; font-size: 0.8em;" onchange="currentStudies[${index}]['Lower CI'] = parseFloat(this.value)">
                        <input type="number" step="0.001" value="${Number.isFinite(parseFloat(study['Upper CI'])) ? parseFloat(study['Upper CI']).toFixed(3) : ''}" placeholder="NA" style="width: 50px; font-size: 0.8em;" onchange="currentStudies[${index}]['Upper CI'] = parseFloat(this.value)">
                    </div>
                </td>
                <td>
                    <div style="display:flex; flex-direction:column; gap:3px;">
                        <div style="display:flex; align-items:center; gap:3px; font-size:0.75em;">
                            <span style="opacity:0.65;">N:</span>
                            <input type="number" step="1" value="${parseInt(String(study.Participants || study['Sample Size'] || '').replace(/,/g,'')||0) || ''}"
                                   style="width:68px; font-size:0.95em;"
                                   onchange="window.updateStudyCounts(${index}, 'Sample Size', this.value)">
                        </div>
                        <div style="display:flex; align-items:center; gap:3px; font-size:0.75em;">
                            <span style="opacity:0.65;">${outcomeTerm}:</span>
                            <input type="number" step="1"
                                   value="${caseCounts.reported ?? ''}"
                                   placeholder="${study['Estimated Cases'] !== undefined && study['Estimated Cases'] !== null ? 'est. ' + study['Estimated Cases'] : ''}"
                                   style="width:68px; font-size:0.95em;"
                                   onchange="window.updateStudyCounts(${index}, 'Cases', this.value)">
                        </div>
                        ${caseEstimationBadge(study)}
                    </div>
                </td>
                <td>
                    <div class="quality-badge quality-${qualityScore.toLowerCase()}"
                         tabindex="0" aria-describedby="jbi-item-tooltip"
                         style="font-size: 0.7rem; padding: 2px 6px; border-radius: 12px; color: white;">
                         ${uiText(qualityScore)}
                    </div>
                    ${reviewHoldReason ? `<small class="pooling-exclusion-note">${escapeStudyHtml(reviewHoldReason)}</small>` : ''}
                    ${!reviewHoldReason && isFair && !study.fair_quality_opted_in ? '<small class="pooling-exclusion-note">Not pooled (Fair JBI)</small>' : ''}
                    ${study.subexposure_inherited ? `<small>From: ${study.subexposure_source}</small>` : ''}
                    ${!reviewHoldReason && hierarchyNotSelected && !isFair ? '<small class="pooling-exclusion-note">Not pooled in this view</small>' : ''}
                </td>
                <td>
                    <button onclick="window.verifyStudy('${study.PMID}', this)" style="cursor: pointer;">✓ ${study.verifications || 0}</button>
                </td>
                <td>
                    <button onclick="window.excludeStudy('${study.PMID}', this)"
                            style="cursor: pointer; background: ${(study.exclusion_flags || 0) > 0 ? '#f57c00' : '#6c757d'}; color: white; border: none; padding: 2px 8px; border-radius: 4px;"
                            title="Flag for developer review (2 flags email developers; results do not change)">
                        ⚑ ${study.exclusion_flags || 0}
                    </button>
                </td>
                <td class="notranslate" translate="no" style="font-size: 0.75em;" title="${unselectedReason}">${study.Reference || '-'}</td>
                <td style="font-size: 0.75em;" title="${unselectedReason}">
                    <b>Context:</b> ${study.comparison_type || '-'}<br>
                    <b>Reported endpoint:</b> ${study['Direct Disease'] || selectedDiseaseValue()}<br>
                    <b>Viewing under:</b> ${study['Displayed Disease'] || selectedDiseaseValue()}<br>
                    <b>Design:</b> ${study.Design || '-'}<br>
                    <b>Location:</b> ${study.Continent || '-'}<br>
                    <b>Gender:</b> ${demographicValue(study, ['Gender', 'gender', 'Sex', 'sex'])}<br>
                    <b>Ethnicity:</b> ${demographicValue(study, ['Ethnicity', 'ethnicity'])}<br>
                    <b>Exposure quantification:</b><br>
                    <select ${study.exposure_measurement_overridden === true ? 'disabled' : ''} onchange="currentStudies[${index}]['exposure_measurement_type'] = this.value; (function(selectEl) {
                        const val = selectEl.value;
                        if (val === 'dietary_intake') selectEl.style.color = '#2e7d32';
                        else if (val === 'human_biospecimen') selectEl.style.color = '#1565c0';
                        else selectEl.style.color = '#e65100';
                    })(this)" style="font-weight: bold; border: 1px solid #ccc; border-radius: 4px; padding: 2px; font-size: 0.8em; max-width: 100%; box-sizing: border-box; color: ${
                        (() => {
                            const t = study.exposure_measurement_type || 'unclear';
                            if (t === 'dietary_intake') return '#2e7d32';
                            if (t === 'human_biospecimen') return '#1565c0';
                            return '#e65100';
                        })()
                    }">
                        <option value="NA" ${(!study.exposure_measurement_type || study.exposure_measurement_type === 'NA') ? 'selected' : ''}>NA</option>
                        <option value="unclear" ${study.exposure_measurement_type === 'unclear' ? 'selected' : ''}>Unclear</option>
                        <option value="dietary_intake" ${study.exposure_measurement_type === 'dietary_intake' ? 'selected' : ''}>Dietary intake or supplement</option>
                        <option value="human_biospecimen" ${study.exposure_measurement_type === 'human_biospecimen' ? 'selected' : ''}>Biospecimen</option>
                    </select>
                    ${study.exposure_measurement_overridden === true ? '<br><small title="User-approved exposure classification; original measurement is retained in exported provenance." style="color:#456;">Project classification</small>' : ''}
                </td>
                <td class="notranslate" translate="no" style="font-size: 0.75em;" title="${unselectedReason}">${study.Journal || '-'}</td>
                <td class="notranslate" translate="no" style="font-size: 0.75em;" title="${unselectedReason}">${study.Year || '-'}</td>
            `;

            const qualityBadge = tr.querySelector('.quality-badge');
            if (qualityBadge) {
                const showTooltip = () => showJbiTooltip(qualityBadge, qualityScore, jbiEntries);
                qualityBadge.addEventListener('mouseenter', showTooltip);
                qualityBadge.addEventListener('mouseleave', hideJbiTooltip);
                qualityBadge.addEventListener('focus', showTooltip);
                qualityBadge.addEventListener('blur', hideJbiTooltip);
                qualityBadge.addEventListener('keydown', (event) => {
                    if (event.key === 'Escape') {
                        hideJbiTooltip();
                        qualityBadge.blur();
                    }
                });
            }

            // Build Details row
            const detailsTr = document.createElement('tr');
            detailsTr.className = 'details-row hidden'+(study.preprint_derived===true?' preprint-derived':'');
            detailsTr.id = `details-row-${index}`;
            if (study.verification_status === 'review_requested') detailsTr.style.backgroundColor = '#fff8e1';
            else if (!isChecked) detailsTr.style.backgroundColor = 'rgba(200, 200, 200, 0.15)';
            else detailsTr.style.backgroundColor = '#fafafa';

            // Get supporting text dictionary safely
            const est = study.extraction_supporting_text || {
                "sample_size": "",
                "effect_size": "",
                "effect_direction": "",
                "p_value": "",
                "confidence_interval": "",
                "outcome_definition": "",
                "exposure_definition": ""
            };

            detailsTr.innerHTML = `
                <td colspan="14" style="padding: 1.25rem 2rem; border-bottom: 1px solid var(--border);">
                    ${study.preprint_derived ? `<p><strong>Preprint-derived evidence — not peer reviewed.</strong> ${escapeStudyHtml(study.preprint_source?.id || '')} · version ${escapeStudyHtml(study.preprint_source?.version || 'unspecified')} · ${escapeStudyHtml(study.preprint_source?.posted_date || '')}</p>` : ''}
                    ${study.p_value_human_adjudication?.decision_authority === 'human_user_adjudication' ? `
                        <p style="margin: 0 0 1rem; color: #37474f; font-size: 0.88rem;">
                            <strong>Study-specific human adjudication:</strong> the paired p value is treated as a
                            two-sided highest-versus-lowest contrast test. The original published wording below is
                            preserved, including the DGLA trend label. This is a curator decision, not a publisher correction.
                        </p>` : ''}
                    <div class="snippets-container" style="display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 1.25rem; border-left: 4px solid var(--primary); padding-left: 1.25rem; margin-left: 0.5rem;">
                        <div class="snippet-item" style="display: flex; flex-direction: column; gap: 0.25rem;">
                            <span style="font-weight: 700; color: #555; font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em;">Exposure Measurement Explanation</span>
                            <span style="font-size: 0.88rem; font-style: italic; color: #111; line-height: 1.45;">${study.exposure_measurement_supporting_text ? `<span class="notranslate" translate="no">"${study.exposure_measurement_supporting_text}"</span>` : '<i>Not available</i>'}</span>
                        </div>
                        <div class="snippet-item" style="display: flex; flex-direction: column; gap: 0.25rem;">
                            <span style="font-weight: 700; color: #555; font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em;">Sample Size Quote</span>
                            <span style="font-size: 0.88rem; font-style: italic; color: #111; line-height: 1.45;">${est.sample_size ? `<span class="notranslate" translate="no">"${est.sample_size}"</span>` : '<i>Not available</i>'}</span>
                        </div>
                        <div class="snippet-item" style="display: flex; flex-direction: column; gap: 0.25rem;">
                            <span style="font-weight: 700; color: #555; font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em;">Effect Size Quote</span>
                            <span style="font-size: 0.88rem; font-style: italic; color: #111; line-height: 1.45;">${est.effect_size ? `<span class="notranslate" translate="no">"${est.effect_size}"</span>` : '<i>Not available</i>'}</span>
                        </div>
                        <div class="snippet-item" style="display: flex; flex-direction: column; gap: 0.25rem;">
                            <span style="font-weight: 700; color: #555; font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em;">Effect Direction Quote</span>
                            <span style="font-size: 0.88rem; font-style: italic; color: #111; line-height: 1.45;">${est.effect_direction ? `<span class="notranslate" translate="no">"${est.effect_direction}"</span>` : '<i>Not available</i>'}</span>
                        </div>
                        <div class="snippet-item" style="display: flex; flex-direction: column; gap: 0.25rem;">
                            <span style="font-weight: 700; color: #555; font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em;">P-Value Quote</span>
                            <span style="font-size: 0.88rem; font-style: italic; color: #111; line-height: 1.45;">${est.p_value ? `<span class="notranslate" translate="no">"${est.p_value}"</span>` : '<i>Not available</i>'}</span>
                        </div>
                        <div class="snippet-item" style="display: flex; flex-direction: column; gap: 0.25rem;">
                            <span style="font-weight: 700; color: #555; font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em;">${study.p_value_human_adjudication ? 'Confidence Interval Calculation' : 'Confidence Interval Quote'}</span>
                            <span style="font-size: 0.88rem; font-style: italic; color: #111; line-height: 1.45;">${est.confidence_interval ? `<span class="notranslate" translate="no">"${est.confidence_interval}"</span>` : '<i>Not available</i>'}</span>
                        </div>
                        <div class="snippet-item" style="display: flex; flex-direction: column; gap: 0.25rem;">
                            <span style="font-weight: 700; color: #555; font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em;">Outcome Definition Quote</span>
                            <span style="font-size: 0.88rem; font-style: italic; color: #111; line-height: 1.45;">${est.outcome_definition ? `<span class="notranslate" translate="no">"${est.outcome_definition}"</span>` : '<i>Not available</i>'}</span>
                        </div>
                        <div class="snippet-item" style="display: flex; flex-direction: column; gap: 0.25rem;">
                            <span style="font-weight: 700; color: #555; font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em;">Exposure Definition Quote</span>
                            <span style="font-size: 0.88rem; font-style: italic; color: #111; line-height: 1.45;">${est.exposure_definition ? `<span class="notranslate" translate="no">"${est.exposure_definition}"</span>` : '<i>Not available</i>'}</span>
                        </div>
                    </div>
                </td>
            `;

            elements.studiesTbody.appendChild(tr);
            elements.studiesTbody.appendChild(detailsTr);
        });
        updateSortIcons();
    }

    // Toggle details row visibility
    window.toggleStudyDetails = (index, btn) => {
        const detailsRow = document.getElementById(`details-row-${index}`);
        if (!detailsRow) return;

        if (detailsRow.classList.contains('hidden')) {
            detailsRow.classList.remove('hidden');
            btn.textContent = '▼';
            btn.style.color = 'var(--primary-hover)';
        } else {
            detailsRow.classList.add('hidden');
            btn.textContent = '▶';
            btn.style.color = 'var(--primary)';
        }
    };

    // Verify Study (attached to window for inline onclick)
    window.verifyStudy = async (pmid, btn) => {
        if (!pmid) return;
        const study = currentStudies.find(s => String(s.PMID) === String(pmid));
        const disease = selectedDiseaseValue();
        const exposure = selectedExposureValue();
        const outcome = elements.outcome.value;

        btn.disabled = true;
        try {
            const res = await fetch('/verify', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ pmid, study_data: study, disease, exposure, outcome })
            });
            const data = await res.json();
            if (!res.ok) {
                throw new Error(data.error || `Server returned ${res.status}`);
            }
            if (res.ok) {
                btn.textContent = `✓ ${data.count}`;
                if (study) study.verifications = data.count;
                if (data.review_requested) {
                    if (study) study.verification_status = 'review_requested';
                    btn.style.background = '#f57c00';
                    if (data.notification_sent) {
                        alert(uiText('Two matching submissions were received. Developers have been emailed for review; results remain unchanged.'));
                    } else if (data.notification_pending) {
                        alert(uiText('Two matching submissions were saved and the review email is pending; results remain unchanged.'));
                    } else if (!data.notification_already_sent) {
                        alert(uiText('Developer review was requested, but the notification email could not be sent. Results remain unchanged.'));
                    }
                }
            }
        } catch (e) {
            console.error("Verify error:", e);
            alert(uiText('The verification was not saved: {message}', { message: e.message }));
        } finally {
            btn.disabled = false;
        }
    };

    window.excludeStudy = async (pmid, btn) => {
        if (!pmid) return;
        if (!confirm(uiText('Flag this study for developer review? Two flags will email developers.'))) return;

        btn.disabled = true;
        try {
            const disease = selectedDiseaseValue();
            const exposure = selectedExposureValue();
            const outcome = elements.outcome.value;

            const res = await fetch('/exclude', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ pmid, study_data: currentStudies.find(s => String(s.PMID) === String(pmid)), disease, exposure, outcome })
            });
            const data = await res.json();
            if (!res.ok) {
                throw new Error(data.error || `Server returned ${res.status}`);
            }
            if (res.ok) {
                const study = currentStudies.find(s => String(s.PMID) === String(pmid));
                if (study) study.exclusion_flags = data.exclusions;
                btn.textContent = `⚑ ${data.exclusions}`;
                btn.style.background = '#f57c00';
                if (data.already_flagged) {
                    alert(uiText('Your flag was already recorded for this article.'));
                }
                if (data.review_requested) {
                    if (study) study.verification_status = 'review_requested';
                    if (data.notification_sent) {
                        alert(uiText('The review threshold was reached. Developers have been emailed; results remain unchanged.'));
                    } else if (data.notification_already_sent) {
                        alert(uiText('Developers were already notified about these flags. Results remain unchanged.'));
                    } else if (data.notification_pending) {
                        alert(uiText('The review request was saved and its email notification is pending. Results remain unchanged.'));
                    } else {
                        alert(uiText('Developer review was requested, but the notification email could not be sent. Results remain unchanged.'));
                    }
                }
            }
        } catch (e) {
            console.error("Exclude error:", e);
            alert(uiText('The flag was not saved: {message}', { message: e.message }));
        } finally {
            btn.disabled = false;
        }
    };

    // Sorting
    function sortCurrentStudies() {
        const field = currentSort.field;
        const qualityOrder = { Good: 0, Moderate: 1, Fair: 2, Poor: 3 };

        currentStudies.sort((a, b) => {
            let valA = a[field], valB = b[field];
            if (field === 'Effect Size') { valA = parseFloat(a[field]); valB = parseFloat(b[field]); }
            if (field === 'Sample Size') {
                valA = parseInt(String(a.Participants || a['Sample Size'] || '').replace(/,/g, ''), 10);
                valB = parseInt(String(b.Participants || b['Sample Size'] || '').replace(/,/g, ''), 10);
                if (Number.isNaN(valA)) valA = currentSort.direction === 'asc' ? Infinity : -Infinity;
                if (Number.isNaN(valB)) valB = currentSort.direction === 'asc' ? Infinity : -Infinity;
            }
            if (field === 'Quality Score') {
                valA = qualityOrder[a[field]] ?? qualityOrder.Fair;
                valB = qualityOrder[b[field]] ?? qualityOrder.Fair;
            }
            if (valA < valB) return currentSort.direction === 'asc' ? -1 : 1;
            if (valA > valB) return currentSort.direction === 'asc' ? 1 : -1;
            return 0;
        });
    }

    window.handleSort = (field) => {
        if (currentSort.field === field) currentSort.direction = currentSort.direction === 'asc' ? 'desc' : 'asc';
        else { currentSort.field = field; currentSort.direction = 'asc'; }

        sortCurrentStudies();
        renderStudiesTable();
    };

    function updateSortIcons() {
        document.querySelectorAll('th.sortable').forEach(th => th.classList.remove('sort-asc', 'sort-desc'));
        const map = { 'Study': 'th-study', 'Effect Size': 'th-es', 'Sample Size': 'th-n-cases', 'Quality Score': 'th-quality', 'Year': 'th-year', 'Journal': 'th-journal' };
        const id = map[currentSort.field];
        if (id) {
            const el = document.getElementById(id);
            if (el) el.classList.add(currentSort.direction === 'asc' ? 'sort-asc' : 'sort-desc');
        }
    }

    function updateLastUpdated(ts = null) {
        if (!elements.lastUpdated) return;
        let date;
        if (ts) {
            if (typeof ts === 'number' || !isNaN(Number(ts))) {
                // It's a Unix timestamp (seconds since epoch)
                date = new Date(Number(ts) * 1000);
            } else if (typeof ts === 'string') {
                // It's a string timestamp (e.g. YYYY-MM-DD HH:MM:SS)
                // Split on non-digit characters to construct a local Date object
                const parts = ts.split(/[- :T]/);
                if (parts.length >= 6) {
                    date = new Date(parts[0], parts[1] - 1, parts[2], parts[3], parts[4], parts[5]);
                } else {
                    const isoStr = ts.replace(' ', 'T');
                    date = new Date(isoStr);
                    if (isNaN(date.getTime())) {
                        date = new Date(ts);
                    }
                }
            }
        } else {
            return;
        }
        elements.lastUpdated.textContent = isNaN(date.getTime()) ? ts : date.toLocaleString();
    }
    function updateResultsUI(data, analysisContext = null) {
        if (data.cohort_selection) {
            const recordText = value => ['', '-', 'nan', 'none', 'null', 'na', 'n/a'].includes(String(value ?? '').trim().toLowerCase()) ? '' : String(value).trim();
            const recordKey = row => recordText(row['Effect ID']) || recordText(row.record_id)
                || ['PMID', 'Study', 'Effect Type', 'Gender', 'Direct Exposure', 'Direct Disease'].map(field => recordText(row[field])).join('|');
            const returned = new Map((data.studies || []).map(row => [recordKey(row), row]));
            const excluded = new Set(data.cohort_selection.excluded_record_keys || []);
            const combined = new Map();
            for (const pair of data.cohort_selection.population_selection?.combined || []) {
                if (pair.retained) for (const key of pair.sources) combined.set(key, pair);
            }
            window.CaseCounts.rememberSelection(currentStudies);
            for (const study of new Set([...allStudies, ...currentStudies])) {
                const key = recordKey(study), updated = returned.get(key);
                // Omitted or ineligible rows were not evaluated by this request.
                // Preserve their prior cohort decision until the candidates change.
                if (!data.cohort_selection.enabled || updated?.cohort_selection_evaluated === true || excluded.has(key)) {
                    study.cohort_latest_excluded = excluded.has(key);
                    delete study.cohort_selection_reason;
                    if (study.cohort_latest_excluded) study.cohort_selection_reason =
                        data.cohort_selection.exclusion_reasons_by_key?.[key] || updated?.cohort_selection_reason ||
                        'A later publication from the same cohort was retained for this poolable comparison.';
                    study.sex_combination = combined.get(key) || null;
                }
                for (const field of ['Cohort Name', 'Cohort Publication Date', 'cohort_provenance']) {
                    if (updated && Object.hasOwn(updated, field)) study[field] = updated[field];
                }
            }
            renderStudiesTable();
            window.CaseCounts.restoreSelection(currentStudies);
        }
        if (analysisContext) {
            lastAnalysisContext = {
                disease: analysisContext.disease,
                exposure: analysisContext.exposure
            };
        }
        // Clear the previous scope before rendering a Fair-only evidence table.
        if (elements.headlineResult) elements.headlineResult.classList.toggle('hidden', !data.headline);
        for (const section of [elements.heterogeneityStats, elements.pooledPowerAnalysis, elements.influenceSection]) {
            if (section && !data.headline) section.classList.add('hidden');
        }
        for (const [plot, url] of [[elements.forestPlot, data.plot_url], [elements.funnelPlot, data.funnel_plot_url], [elements.baujatPlot, data.baujat_plot_url]]) {
            if (!plot) continue;
            plot.classList.toggle('hidden', !url);
            if (!url) plot.removeAttribute('src');
        }
        if (!data.headline) {
            lastHeadlineData = null;
            lastHeadlineStudyCount = null;
        }
        const noPoolingNote = document.getElementById('no-pooling-note');
        if (noPoolingNote) {
            noPoolingNote.classList.toggle('hidden', !!data.headline);
            noPoolingNote.textContent = data.baseline && !data.baseline.rare_event_approximation && (!data.baseline.available || data.baseline.p0 === 0)
                ? 'A matching positive cumulative incidence is unavailable. Evidence is listed below; select a manual reference risk in Settings to convert and pool estimates.'
                : 'Screened evidence is listed for review. No studies currently meet the pooling criteria for this category.';
        }
        if (elements.forestPlot && data.plot_url) elements.forestPlot.src = `/${data.plot_url}?t=${Date.now()}`;
        if (elements.funnelPlot && data.funnel_plot_url) elements.funnelPlot.src = `/${data.funnel_plot_url}?t=${Date.now()}`;

        if (data.headline && elements.headlineResult) {
            elements.headlineResult.classList.remove('hidden');
            elements.pooledEs.textContent = data.headline.pooled_es;
            elements.pooledCi.textContent = `${data.headline.ci_low}, ${data.headline.ci_upp}`;

            // Since the pooled result is now explicitly calculated as an RR in the backend,
            // we no longer need to show the estimated OR/HR conversions for the headline.
            const rrContainer = document.getElementById('estimated-rr-container');
            if (rrContainer) {
                rrContainer.style.display = 'none';
            }

            // Save original data for measure transformation toggle
            lastHeadlineData = JSON.parse(JSON.stringify(data.headline));
            const interpretationCount = String(data.headline.results_interpretation || '').match(
                /^The pooled analysis of (\d+) studies/i
            );
            lastHeadlineStudyCount = Number(data.headline.n_studies)
                || (interpretationCount ? Number(interpretationCount[1]) : null)
                || (Array.isArray(data.studies) ? data.studies.length : null);
            if (elements.displayMeasure) {
                // Reset to RR whenever new data is loaded
                elements.displayMeasure.value = window.AnalysisSettings?.measure() || 'RR';
            }
            applyResultMeasureTransformation();

            // Heterogeneity & Egger's
            if (elements.heterogeneityStats) {
                elements.heterogeneityStats.classList.remove('hidden');
                elements.valI2.textContent = data.headline.i2 !== null ? data.headline.i2 : '-';
                elements.valTau2.textContent = data.headline.tau2 !== null ? data.headline.tau2 : '-';
                elements.valEggers.textContent = (data.headline.eggers_p !== null && data.headline.eggers_p !== undefined) ? data.headline.eggers_p.toFixed(4) : '-';
            }

            // Pooled Power Analysis Update
            updatePooledPowerAnalysis();
            if (elements.pooledIncidence && !elements.pooledIncidence.hasListener) {
                elements.pooledIncidence.addEventListener('input', updatePooledPowerAnalysis);
                elements.pooledIncidence.hasListener = true;
            }
            if (elements.powerAlpha && !elements.powerAlpha.hasListener) {
                elements.powerAlpha.addEventListener('input', updatePooledPowerAnalysis);
                elements.powerAlpha.hasListener = true;
            }
            if (elements.powerValue && !elements.powerValue.hasListener) {
                elements.powerValue.addEventListener('input', updatePooledPowerAnalysis);
                elements.powerValue.hasListener = true;
            }
            if (elements.powerSides && !elements.powerSides.hasListener) {
                elements.powerSides.addEventListener('change', updatePooledPowerAnalysis);
                elements.powerSides.hasListener = true;
            }
            if (elements.powerEffect && !elements.powerEffect.hasListener) {
                elements.powerEffect.addEventListener('change', updatePooledPowerAnalysis);
                elements.powerEffect.hasListener = true;
            }
            if (elements.powerArms && !elements.powerArms.hasListener) {
                elements.powerArms.addEventListener('change', updatePooledPowerAnalysis);
                elements.powerArms.hasListener = true;
            }

            // Influence & Sensitivity
            if (elements.influenceSection) {
                if (data.baujat_plot_url || (data.headline.loo_results && data.headline.loo_results.length > 0)) {
                    elements.influenceSection.classList.remove('hidden');
                    if (elements.baujatPlot && data.baujat_plot_url) {
                        elements.baujatPlot.src = `/${data.baujat_plot_url}?t=${Date.now()}`;
                    }
                    if (elements.looTbody) {
                        elements.looTbody.innerHTML = '';
                        (data.headline.loo_results || []).forEach(res => {
                            const tr = document.createElement('tr');
                            tr.innerHTML = `
                                <td class="notranslate" translate="no">${res.omitted}</td>
                                <td data-loo-significant="${Boolean(res.is_significant)}" style="color: ${res.is_significant ? '#b91c1c' : '#666'}">
                                    ${(res.pooled_es !== undefined && res.pooled_es !== null) ? res.pooled_es.toFixed(2) : '-'} (${(res.ci_low !== undefined && res.ci_low !== null) ? res.ci_low.toFixed(2) : '-'}, ${(res.ci_upp !== undefined && res.ci_upp !== null) ? res.ci_upp.toFixed(2) : '-'})
                                </td>
                            `;
                            elements.looTbody.appendChild(tr);
                        });
                    }
                } else {
                    elements.influenceSection.classList.add('hidden');
                }
            }
        }



        // Update Table Head
        const thCases = document.getElementById('th-n-cases');
        if (thCases && elements.outcome) {
            const term = 'Cases';
            thCases.innerHTML = `N<span class="sort-icon"></span> / ${term}`;
        }
    }

    // Measure Transformation Logic
    if (elements.displayMeasure) {
        elements.displayMeasure.addEventListener('change', applyResultMeasureTransformation);
    }

    function applyResultMeasureTransformation() {
        if (!lastHeadlineData || !elements.pooledEs || !elements.pooledCi) return;

        const measure = elements.displayMeasure ? elements.displayMeasure.value : 'RR';
        const savedBaselineRisk = Number(lastHeadlineData.baseline_risk);
        const p0 = Number.isFinite(savedBaselineRisk) && savedBaselineRisk > 0
            ? savedBaselineRisk
            : selectedBaselineRisk();
        let es = parseFloat(lastHeadlineData.pooled_es);
        let low = parseFloat(lastHeadlineData.ci_low);
        let upp = parseFloat(lastHeadlineData.ci_upp);
        let pi_low = lastHeadlineData.pi_low !== undefined && lastHeadlineData.pi_low !== null ? parseFloat(lastHeadlineData.pi_low) : null;
        let pi_upp = lastHeadlineData.pi_upp !== undefined && lastHeadlineData.pi_upp !== null ? parseFloat(lastHeadlineData.pi_upp) : null;

        let label = uiText('Pooled Relative Risk (RR)');
        const displayRatio = rr => {
            if (lastHeadlineData.rare_event_approximation === true) return Number.isFinite(rr) && rr > 0 ? rr : NaN;
            if (!Number.isFinite(p0) || p0 <= 0 || p0 >= 1 || !Number.isFinite(rr) || rr <= 0 || p0 * rr >= 1) return NaN;
            return measure === 'OR' ? rr * (1 - p0) / (1 - rr * p0)
                : Math.log1p(-p0 * rr) / Math.log1p(-p0);
        };

        if (measure === 'OR') {
            label = uiText('Pooled Odds Ratio (OR)');
        } else if (measure === 'HR') {
            label = uiText('Pooled Hazard Ratio (HR)');
        }
        if (measure === 'OR' || measure === 'HR') {
            [es, low, upp] = [es, low, upp].map(displayRatio);
            if (pi_low !== null) pi_low = displayRatio(pi_low);
            if (pi_upp !== null) pi_upp = displayRatio(pi_upp);
        }

        // Update UI
        if (elements.pooledLabel) elements.pooledLabel.textContent = label;
        elements.pooledEs.textContent = isNaN(es) ? 'N/A' : es.toFixed(2);
        elements.pooledCi.textContent = `${isNaN(low) ? 'N/A' : low.toFixed(2)}, ${isNaN(upp) ? 'N/A' : upp.toFixed(2)}`;
        if (elements.piContainer && elements.pooledPi) {
            if (pi_low !== null && pi_upp !== null && !isNaN(pi_low) && !isNaN(pi_upp)) {
                elements.pooledPi.textContent = `${pi_low.toFixed(2)}, ${pi_upp.toFixed(2)}`;
                elements.piContainer.style.display = 'inline';
            } else {
                elements.piContainer.style.display = 'none';
            }
        }

        if ([es, low, upp].every(Number.isFinite)) {
            renderHeadlineInterpretation(measure, es, low, upp);
            renderResultsInterpretation(measure, es, low, upp);
        } else {
            const unavailable = uiText('The estimate or an interval limit cannot be converted at this reference incidence. Choose another reference risk or display RR.');
            if (elements.interpretation) elements.interpretation.textContent = unavailable;
            if (elements.resultsInterpretation) elements.resultsInterpretation.textContent = unavailable;
        }
        renderFunnelInterpretation();

        // Keep pooled power analysis in sync
        updatePooledPowerAnalysis();
    }

    function updatePooledPowerAnalysis() {
        if (!lastHeadlineData || !elements.pooledPowerAnalysis) return;

        const p1 = parseFloat(elements.pooledIncidence.value) / 100.0;

        // Determine primaryRR based on user selection
        const effectSelection = elements.powerEffect ? elements.powerEffect.value : 'pooled';
        let primaryRR;
        let effectSelectionText = "";
        if (effectSelection === 'lower') {
            primaryRR = parseFloat(lastHeadlineData.ci_low);
            effectSelectionText = uiText(' (Lower 95% CI)');
        } else if (effectSelection === 'upper') {
            primaryRR = parseFloat(lastHeadlineData.ci_upp);
            effectSelectionText = uiText(' (Upper 95% CI)');
        } else if (effectSelection === 'pi_lower') {
            primaryRR = parseFloat(lastHeadlineData.pi_low);
            effectSelectionText = uiText(' (Lower 95% PI)');
        } else if (effectSelection === 'pi_upper') {
            primaryRR = parseFloat(lastHeadlineData.pi_upp);
            effectSelectionText = uiText(' (Upper 95% PI)');
        } else {
            primaryRR = parseFloat(lastHeadlineData.pooled_es);
        }

        if ((effectSelection === 'pi_lower' && lastHeadlineData.pi_low == null) ||
            (effectSelection === 'pi_upper' && lastHeadlineData.pi_upp == null)) {
            elements.pooledPowerAnalysis.classList.remove('hidden');
            if (elements.pooledPowerEsText) elements.pooledPowerEsText.textContent = "N/A" + effectSelectionText;
            if (elements.pooledPowerNTotal) elements.pooledPowerNTotal.textContent = uiText('N/A (≥3 studies required)');
            if (elements.pooledPowerPerGroup) elements.pooledPowerPerGroup.textContent = "";
            if (elements.pooledPowerCases) elements.pooledPowerCases.textContent = "-";
            return;
        }

        if (isNaN(primaryRR) || isNaN(p1) || p1 <= 0 || p1 >= 1) {
            elements.pooledPowerAnalysis.classList.add('hidden');
            return;
        }

        elements.pooledPowerAnalysis.classList.remove('hidden');
        if (elements.pooledPowerEsText) elements.pooledPowerEsText.textContent = primaryRR.toFixed(2) + effectSelectionText;

        // Alpha, Power, Sides
        const alpha = elements.powerAlpha ? parseFloat(elements.powerAlpha.value) : 0.05;
        const power = elements.powerValue ? parseFloat(elements.powerValue.value) : 0.80;
        const sides = elements.powerSides ? parseInt(elements.powerSides.value) : 2;

        if (elements.alphaTextDisplay) elements.alphaTextDisplay.textContent = alpha;
        if (elements.powerTextDisplay) elements.powerTextDisplay.textContent = uiText('{power}% power', { power: (power * 100).toFixed(0) });
        if (elements.sidesTextDisplay) elements.sidesTextDisplay.textContent = uiText(sides === 1 ? 'one-sided' : 'two-sided');

        const p2 = p1 * primaryRR;
        const zAlpha = getZ(1 - alpha / sides);
        const zBeta = getZ(power);
        const pBar = (p1 + p2) / 2.0;
        const qBar = 1.0 - pBar;
        const diff = p1 - p2;

        if (Math.abs(diff) < 1e-8) {
            elements.pooledPowerNTotal.textContent = "N/A (RR=1.0)";
            if (elements.pooledPowerPerGroup) elements.pooledPowerPerGroup.textContent = "";
            elements.pooledPowerCases.textContent = "-";
            return;
        }

        const arms = elements.powerArms ? parseInt(elements.powerArms.value) : 2;
        let total_n, expected_cases, per_group_text = "";

        if (arms === 2) {
            const n_per_group = Math.pow(zAlpha * Math.sqrt(2 * pBar * qBar) + zBeta * Math.sqrt(p1 * (1 - p1) + p2 * (1 - p2)), 2) / Math.pow(diff, 2);
            total_n = Math.ceil(n_per_group) * 2;
            expected_cases = Math.ceil(total_n * pBar);
            per_group_text = uiText('({count} per group)', { count: Math.ceil(n_per_group).toLocaleString() });
        } else {
            // Single arm formula
            const n_single = Math.pow(zAlpha * Math.sqrt(p1 * (1 - p1)) + zBeta * Math.sqrt(p2 * (1 - p2)), 2) / Math.pow(diff, 2);
            total_n = Math.ceil(n_single);
            expected_cases = Math.ceil(total_n * p2);
            per_group_text = uiText('(single arm)');
        }

        if (elements.pooledPowerNTotal) elements.pooledPowerNTotal.textContent = total_n.toLocaleString();
        if (elements.pooledPowerPerGroup) elements.pooledPowerPerGroup.textContent = per_group_text;
        if (elements.pooledPowerCases) elements.pooledPowerCases.textContent = expected_cases.toLocaleString();
    }

    // --- Tab Switching Logic (Removed as only one tab remains) ---

    // --- Power Calculator Logic (Helper for integrated results calculator) ---
    function getZ(p) {
        if (p < 0.5) return -getZ(1 - p);
        const t = Math.sqrt(-2.0 * Math.log(1.0 - p));
        const c0 = 2.515517, c1 = 0.802853, c2 = 0.010328;
        const d1 = 1.432788, d2 = 0.189269, d3 = 0.001308;
        return t - (c0 + c1 * t + c2 * t * t) / (1.0 + d1 * t + d2 * t * t + d3 * t * t * t);
    }

    window.addEventListener('metaheart:languagechange', () => {
        if (elements.updateBtn) {
            elements.updateBtn.textContent = uiText(elements.updateBtn.disabled ? 'Updating...' : 'Update Analysis');
        }
        if (currentStudies.length) renderStudiesTable();
        if (lastHeadlineData) applyResultMeasureTransformation();
    });
});
