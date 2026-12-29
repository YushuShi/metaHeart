/* Execute each application's actual table renderer with current-baseline cases. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = process.argv[2] || path.resolve(__dirname, '..');
const CaseCounts = require(path.join(root, 'static/case-counts.js'));
const source = fs.readFileSync(path.join(root, 'static/script.js'), 'utf8');
const template = fs.readFileSync(path.join(root, 'templates/index.html'), 'utf8');
const field = template.match(/<input[^>]+id="filter-min-cases"[^>]*>/)[0];
assert.equal(Number(field.match(/value="([^"]*)"/)[1]), 0);
const start = source.indexOf('    function renderStudiesTable(');
const end = source.indexOf('    // Toggle details row visibility', start);
assert(start >= 0 && end > start);
const canonicalEffectMeasure = source.match(/    function canonicalEffectMeasure\([^\n]*\) \{[\s\S]*?\n    \}/)[0];
const caseValues = [undefined, null, 0, 1, 49, 50, 51];
for (const rareEvent of [false, true]) for (const risk of [null, .1]) for (const minimum of ['0', null, '50']) {
    const rendered = [];
    const studies = caseValues.map((Cases, index) => ({
        Study:`Example ${index}`,PMID:String(index+1),Cases,
        'Sample Size':1000,'Effect Type':['OR', 'HR', 'RR'][index % 3],'Effect Size':1.2,
        'Lower CI':1.1,'Upper CI':1.4,'Quality Score':'Moderate','Estimated Cases':999
    }));
    studies.push({...studies[6],'Quality Score':'Fair'}, {...studies[6],subexposure_pooling_selected:false});
    const control = minimum === null ? null : {value:minimum};
    const baseline = () => ({p0:risk,age:60,years:10,sex:'female',race:'all',rare_event_approximation:rareEvent});
    const context = {
        currentStudies:studies,
        elements:{studiesTbody:{innerHTML:'',appendChild:row=>rendered.push(row)},
            filterMinCases:control,disease:{value:'Example disease',dataset:{}}},
        document:{createElement:()=>({style:{},querySelector:selector=>selector==='[data-pooling-selection-notice]'?{}:null}),getElementById:()=>null},
        window:{CaseCounts,AnalysisSettings:{measure:value=>value,baseline}},
        selectedCaseBaseline:baseline,
        qualitySelectionRow:row=>row,
        matchesQualitySelection:row=>['Good','Moderate'].includes(row['Quality Score']),
        meetsSelectedJbiThreshold:row=>['Good','Moderate'].includes(row['Quality Score']),
        allowsFairQuality:()=>false,fairQualityOptInAvailable:()=>false,
        isPrimaryPoolingEstimate:()=>true,
        hasEligibleEffectMeasurement:row=>['RR','IRR','OR','HR'].includes(row['Effect Type']),
        refreshEstimatedCaseMetadata:row=>CaseCounts.refresh(row,baseline()),itemizedJbiEntries:()=>[],
        getBaselineRisk:()=>risk,selectedBaselineRisk:()=>risk,analysisBaselineRisk:()=>risk,
        analysisEndpointValue:()=>'Incidence',isIncidenceEndpoint:()=>true,
        selectedDiseaseValue:()=>'Example disease',studyBaselineRisk:()=>risk,
        demographicValue:()=>'-',localizedStudyValue:value=>value||'-',
        caseEstimationBadge:()=>'',directionImputationBadge:()=>'',derivationBadges:()=>'',
        escapeStudyHtml:String,escapeHtml:String,escapeSourceText:String,numericInputValue:value=>value??'',
        studyOriginalEffect:row=>({type:row['Effect Type'],size:row['Effect Size'],lower:row['Lower CI'],upper:row['Upper CI']}),
        studyConvertedEffect:row=>({type:'RR',size:row['Effect Size'],lower:row['Lower CI'],upper:row['Upper CI']}),
        studyValue:(row,keys,fallback)=>keys.map(key=>row[key]).find(value=>value!=null)??fallback,
        formattedEffectValue:value=>value??'NA',studyEndpoint:()=>'Incidence',
        appendDirectionImputationNotice(){},directionIsImputed:()=>false,
        reportedOutcomeType:()=>'Incidence',analysisEffectType:row=>row['Effect Type'],formattedStudyNumber:value=>value??'NA',
        uiText:value=>value,updateSortIcons(){}
    };
    vm.createContext(context);
    vm.runInContext(canonicalEffectMeasure+'\n'+source.slice(start,end)+'\nrenderStudiesTable();',context);
    assert.equal(rendered.length,studies.length*2);
    for(let index=0;index<studies.length;index++) {
        const html=rendered[2*index].innerHTML;
        const checkbox=html.match(/<input[^>]+type="checkbox"[^>]*>/)[0];
        const counts=CaseCounts.refresh({...studies[index]},baseline());
        const expected=index<caseValues.length && CaseCounts.meetsMinimum(counts.value,minimum);
        assert.equal(/\bchecked\b/.test(checkbox)&&! /\bdisabled\b/.test(checkbox),expected,`${path.basename(root)}: minimum=${minimum}, risk=${risk}, row=${index}`);
        assert.equal(studies[index].Cases,index<caseValues.length?caseValues[index]:51);
        assert.equal(studies[index]['Estimated Cases'],studies[index].Cases==null&&risk!==null?100:null);
        if (rareEvent && ['HR', 'OR'].includes(studies[index]['Effect Type'])) {
            assert.match(html, /HR = RR = OR under the rare-event approximation/);
            assert.match(html, /Est\. RR:.*1\.200/);
        }
    }
}
console.log(path.basename(root)+': actual renderer passed default zero, inclusive cutoff, changing estimates, reported zero, and existing exclusions.');
