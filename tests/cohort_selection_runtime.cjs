/* Exercise the actual response merger with the actual checkbox selection adapter. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const script = fs.readFileSync('static/script.js', 'utf8');
const start = script.indexOf('    function updateResultsUI(');
const end = script.indexOf('        if (analysisContext)', start);
assert.ok(start >= 0 && end > start);
const old = {'Effect ID': 'old', 'Cohort Name': 'Old name', cohort_latest_excluded: true, cohort_selection_reason: 'Newer retained'};
const newest = {'Effect ID': 'new', cohort_latest_excluded: false};
const context = {window: {}, allStudies: [old, newest], currentStudies: [old, newest], boxes: []};
context.document = {querySelectorAll: () => context.boxes};
context.renderStudiesTable = () => {
    context.boxes = context.currentStudies.map((row, index) => ({
        dataset: {index: String(index)}, disabled: row.cohort_latest_excluded === true,
        checked: row.cohort_latest_excluded !== true, defaultChecked: row.cohort_latest_excluded !== true
    }));
};
vm.createContext(context);
vm.runInContext(fs.readFileSync('static/case-counts.js', 'utf8'), context);
vm.runInContext(script.slice(start, end) + '\n}', context);
context.renderStudiesTable();
// Second Update submits only the retained row; the old decision must survive.
context.updateResultsUI({cohort_selection: {enabled: true, excluded_record_keys: []},
    studies: [{'Effect ID': 'new', cohort_selection_evaluated: true}]});
assert.equal(old.cohort_latest_excluded, true);
assert.equal(context.boxes[0].disabled, true);
// A full display response can carry refreshed metadata for an unevaluated row.
context.updateResultsUI({cohort_selection: {enabled: true, excluded_record_keys: []},
    studies: [{'Effect ID': 'old', 'Cohort Name': 'Corrected name', cohort_selection_evaluated: false},
              {'Effect ID': 'new', cohort_selection_evaluated: true}]});
assert.equal(old['Cohort Name'], 'Corrected name');
assert.equal(old.cohort_latest_excluded, true);
// Manual Deselect all remains unchecked while cohort exclusions remain disabled.
context.boxes[1].checked = false;
context.updateResultsUI({cohort_selection: {enabled: true, excluded_record_keys: []}, studies: []});
assert.equal(context.boxes[1].checked, false);
assert.equal(context.boxes[0].disabled, true);
// Turning the option off restores cohort eligibility without undoing manual choices.
context.updateResultsUI({cohort_selection: {enabled: false, excluded_record_keys: []}, studies: []});
assert.equal(old.cohort_latest_excluded, false);
assert.equal(context.boxes[0].disabled, false);
assert.equal(context.boxes[1].checked, false);
console.log('Repeated cohort updates and manual selection remain stable.');
