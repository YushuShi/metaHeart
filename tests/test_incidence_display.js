const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('static/script.js', 'utf8');
const implementation = source.match(/    function applyResultMeasureTransformation\(\) \{[\s\S]*?\n    \}/)[0];
function display(measure, p0, effect = 2) {
    const elements = {displayMeasure: {value: measure}, pooledEs: {}, pooledCi: {}, pooledLabel: {}};
    const context = {elements, lastHeadlineData: {baseline_risk: p0, pooled_es: effect, ci_low: 1.5, ci_upp: 2.5},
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
console.log('Incidence display conversion checks passed.');
