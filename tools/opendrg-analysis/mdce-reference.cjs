#!/usr/bin/env node
'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {load,csv}=require('./probe.cjs');
const {sha}=require('./analyze.cjs');
function run(input,analysis,casesFile,output){
  const summary=JSON.parse(fs.readFileSync(path.join(analysis,'summary.json')));
  const source=fs.readFileSync(path.join(input,summary.selected_engine.file),'utf8');
  assert.equal(sha(Buffer.from(source)),summary.selected_engine.sha256);
  const id=summary.engines.find(e=>e.file===summary.selected_engine.file).module;
  const engine=load(source,id);
  const cases=fs.readFileSync(casesFile,'utf8').trim().split('\n').map(JSON.parse);
  const results=cases.map(item=>{
    const c=item.case;
    const record=csv({gender:c.sex==='female'?'2':'1',age:c.age ?? '',days:c.age_days ?? '',weight:c.birth_weight ?? '',
      diagnoses:[c.principal_diagnosis,...(c.secondary_diagnoses||[])],
      procedures:[...(c.principal_procedure ? [c.principal_procedure] : c.secondary_procedures?.length ? [''] : []),...(c.secondary_procedures||[])]});
    return {id:item.id,source_sha256:summary.selected_engine.sha256,
      csv_result:engine.run(record),secondary_facts_result:engine.runSecondaryFacts(record)};
  });
  fs.writeFileSync(output,results.map(r=>JSON.stringify(r)).join('\n')+'\n');
  console.log(JSON.stringify({cases:results.length,adapters:['original_csv','core_with_secondary_diagnosis_facts'],
    exceptions:results.filter(r=>r.csv_result.error||r.secondary_facts_result.error).length}));
}
if(require.main===module){
  const [flag,input,analysis,cases,output]=process.argv.slice(2);
  if(flag!=='--execute-local-engine'||!output)throw new Error('Usage: node mdce-reference.cjs --execute-local-engine INPUT ANALYSIS_DIR CASES_JSONL OUTPUT_JSONL');
  run(input,analysis,cases,output);
}
