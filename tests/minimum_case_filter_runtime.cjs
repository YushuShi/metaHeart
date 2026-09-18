/* Exercise the real table renderer and case editor at the cutoff boundaries. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = process.argv[2] || path.resolve(__dirname, '..');
const source = fs.readFileSync(path.join(root, 'static/script.js'), 'utf8');
const template = fs.readFileSync(path.join(root, 'templates/index.html'), 'utf8');
const field = template.match(/<input[^>]+id="filter-min-cases"[^>]*>/)[0];
const defaultValue = field.match(/value="([^"]*)"/)[1];
assert.equal(Number(defaultValue), 0);
const start = source.indexOf('    function renderStudiesTable(');
const end = source.indexOf('    // Toggle details row visibility', start);
assert(start >= 0 && end > start);
const caseValues = [undefined, null, 0, 1, 49, 50, 51];

for (const minimum of [defaultValue, null, '50']) {
    const rendered = [];
    const studies = caseValues.map((Cases, index) => ({
        Study: `Example ${index}`, PMID: String(index + 1), Cases,
        'Sample Size': 1000, 'Effect Type': 'RR', 'Effect Size': 1.2,
        'Lower CI': 1.1, 'Upper CI': 1.4, 'Quality Score': 'Moderate'
    }));
    studies.push({...studies[6], 'Quality Score': 'Fair'},
        {...studies[6], subexposure_pooling_selected: false},
        {...studies[6], manual_review_pending: true, ui_display_only: true});
    const control = minimum === null ? null : {value: minimum};
    const editedCheckbox = {disabled: false, checked: false, closest: () => ({style: {}})};
    const context = {
        currentStudies: studies,
        elements: {studiesTbody: {innerHTML: '', appendChild: row => rendered.push(row)},
            filterMinCases: control, disease: {value: 'Example disease', dataset: {}}},
        document: {
            createElement: () => ({style: {}, querySelector: () => null}),
            getElementById: id => id === 'filter-min-cases' ? control : null,
            querySelector: () => editedCheckbox
        },
        window: {AnalysisSettings: {measure: value => value}},
        qualitySelectionRow: row => row,
        matchesQualitySelection: row => ['Good', 'Moderate'].includes(row['Quality Score']),
        hasEligibleEffectMeasurement: row => ['RR', 'IRR', 'OR', 'HR'].includes(row['Effect Type']),
        refreshEstimatedCaseMetadata() {}, itemizedJbiEntries: () => [],
        getBaselineRisk: () => null, selectedBaselineRisk: () => null,
        selectedDiseaseValue: () => 'Example disease',
        demographicValue: () => '-', localizedStudyValue: value => value || '-',
        caseEstimationBadge: () => '', directionImputationBadge: () => '',
        escapeStudyHtml: String, escapeHtml: String, numericInputValue: value => value ?? '',
        uiText: value => value, updateSortIcons() {}
    };
    vm.createContext(context);
    vm.runInContext(source.slice(start, end) + '\nrenderStudiesTable();', context);
    assert.equal(rendered.length, studies.length * 2);
    for (let i = 0; i < studies.length; i++) {
        const html = rendered[2 * i].innerHTML;
        const checkbox = html.match(/<input[^>]+type="checkbox"[^>]*>/)[0];
        const expected = i < caseValues.length && (minimum !== '50' || i >= 5);
        assert.equal(/\bchecked\b/.test(checkbox), expected, `Minimum ${minimum}, cases ${caseValues[i]}, row ${i}`);
    }
    const handler = [...rendered[0].innerHTML.matchAll(/onchange="([^"]*)"/g)]
        .map(match => match[1]).find(text => text.includes("currentStudies[idx]['Cases']"));
    if (handler) {
        for (const value of ['', '0', '1', '49', '50', '51']) {
            vm.runInContext(`(function(){${handler}}).call({value:${JSON.stringify(value)}});`, context);
            assert.equal(editedCheckbox.checked, minimum !== '50' || Number(value) >= 50,
                `Case editor minimum ${minimum}, value ${value}`);
        }
    }
}
console.log(path.basename(root) + ': default/no-control pooling, optional cutoff boundaries, and existing exclusions passed.');
