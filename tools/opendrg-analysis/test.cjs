'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { deobfuscate, analyzeEngine } = require('./analyze.cjs');

const bootstrap = `function decode(index, unused) {
  index = index - 1; const values = table(); let item = values[index]; return item;
}
const alias = decode;
function table() {const values = ['10','20']; table = function(){return values;}; return table();}
(function(factory,target){const read=decode, values=factory();while(true){try {
  const checksum=parseInt(read(1))/1; if(checksum===target)break;else values.push(values.shift());
}catch(error){values.push(values.shift());}}})(table,20),
globalThis.result = alias(1),
globalThis.shadow = (function(alias){return alias(1);})(x=>'local'+x),
globalThis.dynamic = (x=>alias(x));`;

test('static rotation, lexical shadowing and dynamic arguments preserve behavior', () => {
  const result = deobfuscate(bootstrap);
  assert.equal(result.stats.rotation, 1);
  assert.equal(result.stats.replaced_calls, 1);
  for (const source of [bootstrap, result.source]) {
    const context = vm.createContext({});
    vm.runInContext(source, context, {timeout:100});
    assert.equal(context.result, '20');
    assert.equal(context.shadow, 'local1');
    assert.equal(context.dynamic(2), '10');
  }
});
test('unsupported decoder transformations fail instead of guessing', () => {
  assert.throws(()=>deobfuscate(bootstrap.replace('return item;', 'return item + "suffix";')), /direct string-table lookup/);
  assert.throws(()=>deobfuscate(bootstrap.replace('})(table,20)', '})(table,99)')), /could not be verified/);
});
test('static extraction does not execute application side effects', () => {
  delete globalThis.analysisSideEffect;
  deobfuscate(bootstrap + '\nglobalThis.analysisSideEffect = true;');
  assert.equal(globalThis.analysisSideEffect,undefined);
});

const engine = `(self.webpackChunkdrg_group=self.webpackChunkdrg_group||[]).push([[1],{1(module){
 const cc=JSON.parse('{"D":"1"}'), cce={D:"1"}, mcc={}, valid=["OP-A"];
 class Rules {AA19_group(record){return true;}}
 function record(input){return new Rules().AA19_group(input) ? "AA19" : "0000";}
 function csv(line){return record(line);}
 const exports={CC:()=>cc,CCE:()=>cce,MCC:()=>mcc,SS_VALID:()=>valid,group_record:()=>record,group_record_str:()=>csv};
 module.exports=exports;
}}]);`;
test('engine extraction resolves lexical and new-instance calls and retains return order', () => {
  const result = analyzeEngine(engine,'synthetic.js');
  assert.deepEqual(result.tables.CC.entries,[['D','1']]);
  assert.deepEqual(result.tables.SS_VALID.entries,['OP-A']);
  assert.deepEqual(result.flow.returned_targets,['0000','AA19']);
  assert.ok(result.calls.some(c=>c.resolution==='new_instance_method'&&c.to));
  const record = result.functions.find(f=>f.name==='record');
  assert.equal(record.control.body.body[0].argument.type,'ConditionalExpression');
  assert.deepEqual(record.outputs.map(o=>o.value),['AA19','0000']);
  for(const fn of result.functions) assert.ok(engine.slice(fn.source.start,fn.source.end).length>0);
});
test('extraction is deterministic and does not lose duplicate literal keys', () => {
  const source = engine.replace('{"D":"1"}','{"D":"1","D":"2"}');
  const a=analyzeEngine(source,'synthetic.js'),b=analyzeEngine(source,'synthetic.js');
  assert.deepEqual(a,b);
  assert.equal(a.tables.CC.duplicate_keys,1);
  assert.deepEqual(a.tables.CC.entries,[['D','1'],['D','2']]);
});
test('nonliteral exported tables are rejected rather than evaluated', () => {
  assert.throws(()=>analyzeEngine(engine.replace('mcc={}', 'mcc=fetch("https://example.invalid")'),'synthetic.js'), /Unsupported exported table/);
});
