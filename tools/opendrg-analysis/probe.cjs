#!/usr/bin/env node
'use strict';
// Executes a user-provided local engine only when explicitly requested.
// A vm context prevents accidental prototype/state sharing; it is NOT a security sandbox.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const { sha } = require('./analyze.cjs');

function load(source, moduleId) {
  const context = vm.createContext({});
  vm.runInContext('globalThis.self = {};', context);
  vm.runInContext(source, context, { timeout: 5000 });
  vm.runInContext(`{
    const chunks = self.webpackChunkdrg_group;
    const module = { exports: {} };
    chunks[0][1][${JSON.stringify(moduleId)}](module);
    globalThis.engine = module.exports;
  }`, context, { timeout: 5000 });
  return {
    run(record) {
      context.input = JSON.stringify(record);
      return JSON.parse(vm.runInContext(`(() => {
        try { return JSON.stringify({ value: engine.group_record_str(JSON.parse(input)) }); }
        catch (e) { return JSON.stringify({ error: { name: e.name, message: e.message } }); }
      })()`, context, { timeout: 1000 }));
    },
    runSecondaryFacts(record) {
      // Synthetic unquoted CSV only. Reproduce the observed UI fact scope, not its DOM/QC pipeline.
      if (record.includes('"')) throw new Error('secondary-fact probe supports unquoted synthetic CSV only');
      context.input = JSON.stringify(record);
      return JSON.parse(vm.runInContext(`(() => {
        try {
          const parts = JSON.parse(input).split(',');
          const record = Object.fromEntries(['Index','gender','age','ageDay','weight','dept','inHospitalDays','leavingType']
            .map((key,index) => [key,parts[index]]));
          record.zdList = parts[8] ? parts[8].split('|') : [];
          record.ssList = parts[9] ? parts[9].split('|') : [];
          record.cce = engine.CCE[record.zdList[0]] || '';
          record.mccList = record.zdList.slice(1).filter(code => Object.hasOwn(engine.MCC,code) && engine.MCC[code] !== record.cce);
          record.ccList = record.zdList.slice(1).filter(code => Object.hasOwn(engine.CC,code) && engine.CC[code] !== record.cce);
          record.ssValidList = record.ssList.filter(code => engine.SS_VALID.includes(code));
          return JSON.stringify({value:[record,engine.group_record(record)]});
        } catch(e) { return JSON.stringify({error:{name:e.name,message:e.message}}); }
      })()`, context, {timeout:1000}));
    },
  };
}
function csv(spec) {
  return ['SYNTHETIC', spec.gender ?? '1', spec.age ?? '45', spec.days ?? '', spec.weight ?? '', '', '5', '1',
    (spec.diagnoses || ['J18.900']).join('|'), (spec.procedures || []).join('|'), 'synthetic'].join(',');
}
function probes(tables) {
  const cc = Object.fromEntries(tables.CC.entries), mcc = Object.fromEntries(tables.MCC.entries), cce = Object.fromEntries(tables.CCE.entries);
  const principal = 'J18.900';
  const severe = Object.keys(mcc).find(code => !cce[principal] || mcc[code] !== cce[principal]);
  const mild = Object.keys(cc).find(code => !cce[principal] || cc[code] !== cce[principal]);
  const noExclusion = Object.keys(cc).find(code => !cce[code] || cc[code] !== cce[code]);
  const specifications = [
    ['baseline', {}], ['age_69', {age:'69'}], ['age_70', {age:'70'}], ['age_blank', {age:''}],
    ['age_nonnumeric', {age:'invalid'}], ['invalid_gender', {gender:'9'}], ['blank_diagnosis', {diagnoses:[]}],
    ['mcc', {diagnoses:[principal,severe]}], ['cc', {diagnoses:[principal,mild]}],
    ['both', {diagnoses:[principal,severe,mild]}], ['both_reordered', {diagnoses:[principal,mild,severe]}],
    ['repeated_secondary', {diagnoses:[principal,severe,severe]}],
    ['principal_cc_only', {diagnoses:[noExclusion]}], ['principal_cc_plus_unrelated', {diagnoses:[noExclusion,'Z99.900']}],
    ['ic2_single', {diagnoses:['M16.900'],procedures:['81.5100']}],
    ['ic2_duplicate', {diagnoses:['M16.900'],procedures:['81.5100','81.5100']}],
    ['ic2_distinct', {diagnoses:['M16.900'],procedures:['81.5100','81.5400']}],
    ['ic2_not_principal', {diagnoses:['M16.900'],procedures:['00.0000','81.5100','81.5400']}],
    ['unrelated_valid_operation', {procedures:['81.5100']}],
  ];
  for (const days of ['','0','28','29']) for (const weight of ['','999','1000','1499','1500','2499','2500']) {
    specifications.push([`newborn_${days || 'blank'}_${weight || 'blank'}`,{age:'0',days,weight,diagnoses:['P22.000']}]);
  }
  for (const [category, entries] of [['cc',tables.CC.entries],['mcc',tables.MCC.entries]]) {
    for (let i=0; i<entries.length; i+=Math.max(1,Math.floor(entries.length/60))) {
      specifications.push([`sample_${category}_${i}`, {diagnoses:[entries[i][0]],age:String((i%90)+1)}]);
    }
  }
  return specifications.map(([id,spec]) => ({id,record:csv(spec)}));
}
function main(inputDir, outputDir) {
  const summary = JSON.parse(fs.readFileSync(path.join(outputDir,'summary.json')));
  const source = fs.readFileSync(path.join(inputDir,summary.selected_engine.file),'utf8');
  assert.equal(sha(Buffer.from(source)), summary.selected_engine.sha256, 'Input changed since static analysis');
  const readable = fs.readFileSync(path.join(outputDir,'engine.readable.js'),'utf8');
  const moduleId = summary.engines.find(e => e.file === summary.selected_engine.file).module;
  const tables = JSON.parse(fs.readFileSync(path.join(outputDir,'exported-tables.json')));
  const original = load(source,moduleId), transformed = load(readable,moduleId), cases=probes(tables), observations=[];
  for (const test of cases) {
    const a = original.run(test.record), b = transformed.run(test.record);
    assert.deepEqual(b,a,'Readable engine differs at '+test.id);
    observations.push({...test,...a});
  }
  // Reuse in reverse order to detect cross-case state left by successful/invalid calls.
  for (const item of [...observations].reverse()) assert.deepEqual(original.run(item.record),
    item.error ? {error:item.error} : {value:item.value}, 'Cross-case state changed '+item.id);
  const report = {source_sha256:summary.selected_engine.sha256,synthetic_only:true,
    oracle:'Original OpenDRG implementation, not an independent clinical gold standard',
    readable_equivalence_cases:cases.length,reverse_order_replays:cases.length,
    exceptions:observations.filter(o=>o.error).map(o=>({id:o.id,error:o.error})),observations};
  fs.writeFileSync(path.join(outputDir,'probes.json'),JSON.stringify(report,null,2)+'\n');
  console.log(JSON.stringify({equivalent:cases.length,replayed:cases.length,exceptions:report.exceptions,
    examples:observations.slice(0,19).map(o=>({id:o.id,drg:o.value?.[1].drg,status:o.value?.[1].status,
      cc:o.value?.[0].ccList,mcc:o.value?.[0].mccList,error:o.error}))},null,2));
}
if(require.main===module){
  const [flag,input,output]=process.argv.slice(2);
  if(flag!=='--execute-local-engine'||!input||!output) throw new Error('Usage: node probe.cjs --execute-local-engine INPUT_DIRECTORY OUTPUT_DIRECTORY');
  main(path.resolve(input),path.resolve(output));
}
module.exports={load,csv,probes};
