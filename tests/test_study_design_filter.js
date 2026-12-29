/* Exercise the real Extracted Studies filter against recorded Design metadata. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(path.join(root, 'static/script.js'), 'utf8');
const start = source.indexOf('    function applyFilters() {');
const end = source.indexOf('\n    function ', start + 10);
assert.ok(start >= 0 && end > start, 'real filter function is available');
const implementation = source.slice(start, end);

const records = [
    ['19066370', 'Randomized, double-blind, placebo-controlled, four-arm trial', 'Median follow-up 5.46 years'],
    ['21896650', 'Randomized controlled trial', 'Three-year treatment and prostate-cancer endpoint period'],
    ['22887343', 'Phase 3 randomized, double-blind, placebo-controlled clinical trial', 'Follow-up every six months'],
    ['rct', 'RCT', 'Prospective'],
    ['clinical', ' clinical trials ', 'Prospective'],
    ['british', 'Randomised controlled trial', '3 years'],
    ['intervention', 'randomized comparative intervention study', '3 months'],
    ['prospective', 'Prospective cohort study', 'Median 12 years of follow-up'],
    ['retrospective', 'Retrospective cohort', '1990-2005'],
    ['design-wins-prospective', 'prospective case-cohort', 'Retrospective'],
    ['design-wins-retrospective', 'retrospective analysis', 'Prospective'],
    ['nested-trial', 'Prospective cohort analysis within the randomized, placebo-controlled Prostate Cancer Prevention Trial', '6 years'],
    ['nested-case-control', 'Nested case–control study within a randomized screening trial', 'Prospective'],
    ['legacy-prospective', 'cohort study', ' prospective '],
    ['legacy-retrospective', 'case_control', 'RETROSPECTIVE'],
    ['unclassified', 'case-control study', '1998-2002'],
    ['unknown', null, null],
    ['trial-emulation', 'Retrospective target-trial emulation', '3 years'],
    ['both', 'Prospective and retrospective cohort study', '1990-2010'],
    ['nonrandomized-cohort', 'Nonrandomized intervention cohort', '3 months'],
    ['treatment-study', 'Randomized prospective treatment study', '3 months'],
    ['trial-observational-follow-up', 'randomized controlled trial with post-intervention observational follow-up', '6 years'],
    ['nested-biomarker', 'Prospective biomarker analysis nested within a randomized supplementation trial', '3 years'],
    ['nonrandomized-community', 'non-randomized community intervention with nested comparison', '3 months'],
].map(([PMID, Design, Timing]) => ({PMID, Design, Timing, 'Quality Score': 'Good'}));

function filtered(selection, studies = records, extraElements = {}) {
    const context = {
        elements: {filterTiming: {value: selection}, filterQuality: {value: 'All'}, ...extraElements},
        allStudies: studies, currentStudies: [], sortCurrentStudies() {}, renderStudiesTable() {},
        window: {CaseCounts: {rememberSelection() {}, restoreSelection() {}}},
        clearCohortSelectionForCandidates() {},
    };
    vm.runInNewContext(implementation + '\napplyFilters();', context);
    return Array.from(context.currentStudies, study => study.PMID);
}
const trials = ['19066370', '21896650', '22887343', 'rct', 'clinical', 'british', 'intervention', 'treatment-study', 'trial-observational-follow-up'];
assert.deepEqual(filtered('Clinical Trials'), trials);
assert.deepEqual(filtered('Clinical Trial'), trials);
assert.deepEqual(filtered('Prospective'), [
    'prospective', 'design-wins-prospective', 'nested-trial', 'nested-case-control', 'legacy-prospective', 'both', 'treatment-study', 'nested-biomarker',
]);
assert.deepEqual(filtered('Retrospective'), [
    'retrospective', 'design-wins-retrospective', 'legacy-retrospective', 'trial-emulation', 'both',
]);
assert.deepEqual(filtered('All'), records.map(study => study.PMID));
assert.deepEqual(filtered('Clinical Trials', [
    {...records[0], exposure_measurement_type: 'dietary_intake'},
    {...records[1], exposure_measurement_type: 'human_biospecimen'},
], {filterExposureType: {value: 'Dietary intake or supplement'}}), ['19066370']);

// The original failing selenium records must pass with their unmodified saved metadata.
const selenium = path.join(root, 'Cached_results/selenium/prostate_cancer_incidence_true_core.json');
if (path.basename(root) === 'MetaVir' && fs.existsSync(selenium)) {
    const cached = JSON.parse(fs.readFileSync(selenium, 'utf8')).studies;
    const original = cached.filter(study => trials.slice(0, 3).includes(String(study.PMID)));
    assert.equal(original.length, 3);
    assert.deepEqual(filtered('Clinical Trials', original), original.map(study => study.PMID));
}
console.log(`${path.basename(root)}: recorded Design filters passed`);
