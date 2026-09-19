const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('static/script.js', 'utf8');
const implementation = source.match(/    function applyResultMeasureTransformation\(\) \{[\s\S]*?\n    \}/)[0];
function display(measure, p0, effect = 2, rareEvent = false) {
    const elements = {displayMeasure: {value: measure}, pooledEs: {}, pooledCi: {}, pooledLabel: {},
        piContainer: {style: {}}, pooledPi: {}};
    const context = {elements, lastHeadlineData: {baseline_risk: p0, pooled_es: effect, ci_low: 1.5, ci_upp: 2.5,
        pi_low: 1.2, pi_upp: 3.5, rare_event_approximation: rareEvent},
        uiText: text => text, selectedBaselineRisk: () => p0,
        renderHeadlineInterpretation() {}, renderResultsInterpretation() {}, renderFunnelInterpretation() {}, updatePooledPowerAnalysis() {}};
    vm.runInNewContext(implementation + '\napplyResultMeasureTransformation();', context);
    return elements;
}
assert.equal(display('OR', .2).pooledEs.textContent, '2.67');
assert.equal(display('OR', .2).pooledCi.textContent, '1.71, 4.00');
assert.equal(display('OR', .8).pooledEs.textContent, 'N/A');
assert.equal(display('HR', .8).pooledEs.textContent, 'N/A');
assert.equal(display('HR', .2).pooledEs.textContent, '2.29');
assert.equal(display('RR', .2).pooledEs.textContent, '2.00');
assert.equal(display('OR', .5).pooledEs.textContent, 'N/A');
for (const measure of ['RR', 'OR', 'HR']) {
    for (const p0 of [null, NaN, 0, .012022, .8]) {
        const result = display(measure, p0, 2, true);
        assert.equal(result.pooledEs.textContent, '2.00');
        assert.equal(result.pooledCi.textContent, '1.50, 2.50');
        assert.equal(result.pooledPi.textContent, '1.20, 3.50');
    }
}
console.log('Incidence display conversion checks passed.');
