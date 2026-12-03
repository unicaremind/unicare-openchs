#!/usr/bin/env node
'use strict';
// Offline analysis only: never evaluate input JavaScript in this extractor.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const parser = require('@babel/parser');
const traverse = require('@babel/traverse').default;
const generate = require('@babel/generator').default;
const t = require('@babel/types');

const sha = value => crypto.createHash('sha256').update(value).digest('hex');
const parse = source => parser.parse(source, { sourceType: 'script' });
const code = node => generate(node, { comments: false, jsescOption: { minimal: true } }).code;
function walk(node, visit) {
  if (!node || !node.type) return;
  visit(node);
  for (const key of t.VISITOR_KEYS[node.type] || []) {
    const value = node[key];
    for (const child of Array.isArray(value) ? value : [value]) walk(child, visit);
  }
}
function arithmetic(node, decode) {
  if (t.isNumericLiteral(node)) return node.value;
  if (t.isUnaryExpression(node) && ['+', '-'].includes(node.operator)) {
    const value = arithmetic(node.argument, decode);
    return node.operator === '-' ? -value : +value;
  }
  if (t.isBinaryExpression(node)) {
    const a = arithmetic(node.left, decode), b = arithmetic(node.right, decode);
    switch (node.operator) {
      case '+': return a + b;
      case '-': return a - b;
      case '*': return a * b;
      case '/': return a / b;
      case '%': return a % b;
    }
  }
  if (t.isCallExpression(node) && t.isIdentifier(node.callee) && node.arguments.length === 1) {
    if (node.callee.name === 'parseInt') return parseInt(arithmetic(node.arguments[0], decode));
    return decode(node.callee.name, arithmetic(node.arguments[0], decode));
  }
  throw new Error('Unsupported static arithmetic: ' + node.type);
}
function deobfuscate(source) {
  const ast = parse(source), body = ast.program.body;
  const decoder = body[0], tableFunction = body[2];
  if (!t.isFunctionDeclaration(decoder) || !t.isFunctionDeclaration(tableFunction)) {
    throw new Error('Unrecognized string-table bootstrap');
  }
  const sequence = body[3]?.expression;
  const rotationCall = t.isSequenceExpression(sequence) ? sequence.expressions[0] : null;
  if (!t.isCallExpression(rotationCall) || !t.isFunctionExpression(rotationCall.callee) ||
      !t.isIdentifier(rotationCall.arguments[0], { name: tableFunction.id.name }) ||
      !t.isNumericLiteral(rotationCall.arguments[1])) throw new Error('Unrecognized rotation bootstrap');
  let table, offset, checksum;
  walk(tableFunction, n => {
    if (t.isArrayExpression(n) && n.elements.every(t.isStringLiteral) && (!table || n.elements.length > table.length)) {
      table = n.elements.map(e => e.value);
    }
  });
  walk(decoder, n => {
    if (t.isAssignmentExpression(n) && t.isBinaryExpression(n.right, { operator: '-' }) &&
        t.isIdentifier(n.right.left, { name: decoder.params[0].name }) && t.isNumericLiteral(n.right.right)) offset = n.right.right.value;
  });
  const aliases = new Set([decoder.id.name]);
  walk(rotationCall.callee, n => {
    if (t.isVariableDeclarator(n) && t.isIdentifier(n.init, { name: decoder.id.name })) aliases.add(n.id.name);
    if (t.isVariableDeclarator(n) && t.isBinaryExpression(n.init)) checksum = n.init;
  });
  if (!table || offset === undefined || !checksum) throw new Error('Incomplete decoder pattern');
  const steps = decoder.body.body;
  const tableRead = steps[1]?.declarations?.[0], itemRead = steps[2]?.declarations?.[0];
  if (steps.length !== 4 || !t.isExpressionStatement(steps[0]) ||
      !t.isCallExpression(tableRead?.init) || !t.isIdentifier(tableRead.init.callee, {name: tableFunction.id.name}) ||
      tableRead.init.arguments.length || !t.isMemberExpression(itemRead?.init) || !itemRead.init.computed ||
      !t.isIdentifier(itemRead.init.object, {name: tableRead.id.name}) ||
      !t.isIdentifier(itemRead.init.property, {name: decoder.params[0].name}) ||
      !t.isReturnStatement(steps[3]) || !t.isIdentifier(steps[3].argument, {name: itemRead.id.name})) {
    throw new Error('Decoder is not a direct string-table lookup');
  }
  let rotation = -1;
  for (let i = 0; i < table.length; i++) {
    const value = arithmetic(checksum, (name, index) => {
      if (!aliases.has(name)) throw new Error('Unknown checksum function: ' + name);
      const slot = index - offset;
      return slot < 0 || slot >= table.length ? undefined : table[(slot + i) % table.length];
    });
    if (value === rotationCall.arguments[1].value) { rotation = i; break; }
  }
  if (rotation < 0) throw new Error('String table rotation could not be verified');
  const resolved = table.map((_, i) => table[(i + rotation) % table.length]);
  const bootstrapEnd = rotationCall.end;
  function isDecoderBinding(binding, seen = new Set()) {
    if (!binding || seen.has(binding)) return false;
    seen.add(binding);
    if (binding.path.node === decoder) return true;
    if (!binding.constant || !binding.path.isVariableDeclarator() || !t.isIdentifier(binding.path.node.init)) return false;
    return isDecoderBinding(binding.path.scope.getBinding(binding.path.node.init.name), seen);
  }
  let replaced = 0;
  traverse(ast, {
    CallExpression(p) {
      if (p.node.start <= bootstrapEnd || !t.isIdentifier(p.node.callee) || p.node.arguments.length !== 1 ||
          !isDecoderBinding(p.scope.getBinding(p.node.callee.name))) return;
      let index;
      try { index = arithmetic(p.node.arguments[0], () => { throw new Error('dynamic'); }); }
      catch { return; }
      const value = resolved[index - offset];
      if (typeof value !== 'string') throw new Error('Decoder index outside table');
      p.replaceWith(t.stringLiteral(value));
      replaced++;
    },
  });
  // Only a presentation rewrite; preserve bootstrap and all executable branches.
  traverse(ast, { MemberExpression(p) {
    if (p.node.computed && t.isStringLiteral(p.node.property) && t.isValidIdentifier(p.node.property.value)) {
      p.node.property = t.identifier(p.node.property.value); p.node.computed = false;
    }
  }});
  return { source: code(ast), stats: { table_entries: table.length, rotation, replaced_calls: replaced,
    method: 'static bounded checksum search and scope-aware constant replacement', bootstrap_retained: true } };
}

function analyzeEngine(source, file) {
  const ast = parse(source), digest = sha(Buffer.from(source)), functions = [], arrays = new Map(), functionPaths = new Map();
  const sourceRef = n => ({ file, sha256: digest, start: n.start, end: n.end, offset_unit: 'utf16_code_unit',
    start_line: n.loc.start.line, start_column: n.loc.start.column });
  const functionId = n => 'fn:' + n.start;
  let exports = {}, exportScope;
  traverse(ast, { ObjectExpression(p) {
    const keys = p.node.properties.map(x => x.key?.name || x.key?.value);
    if (keys.includes('group_record') && keys.includes('group_record_str')) {
      for (const prop of p.node.properties) {
        if (t.isArrowFunctionExpression(prop.value) && t.isIdentifier(prop.value.body)) exports[prop.key.name || prop.key.value] = prop.value.body.name;
      }
      exportScope = p.scope;
    }
  }});
  if (!exports.group_record || !exportScope) throw new Error('Engine exports not found');
  traverse(ast, { Function(p) { functionPaths.set(p.node, p); }, ArrayExpression(p) {
    if (p.node.elements.length && p.node.elements.every(t.isStringLiteral)) {
      const values = p.node.elements.map(x => x.value), id = 'set:' + sha(JSON.stringify(values));
      if (!arrays.has(id)) arrays.set(id, { id, values, sources: [] });
      arrays.get(id).sources.push(sourceRef(p.node));
    }
  }});
  const setsAt = new Map();
  for (const entry of arrays.values()) for (const ref of entry.sources) setsAt.set(ref.start, entry.id);
  const calls = [];
  const propertyName = n => n?.name || n?.value;
  function ownWalk(node, visit, root = node) {
    if (node !== root && t.isFunction(node)) return;
    if (!node || !node.type) return;
    visit(node);
    for (const k of t.VISITOR_KEYS[node.type] || []) for (const c of Array.isArray(node[k]) ? node[k] : [node[k]]) ownWalk(c, visit, root);
  }
  // This is a compact JavaScript control-flow IR, not OpenCHS clinical RuleIR.
  function normalize(node, root) {
    if (!node || !node.type) return node;
    if (setsAt.has(node.start) && t.isArrayExpression(node)) return { type: 'CodeArrayRef', ref: setsAt.get(node.start), source: sourceRef(node) };
    if (node !== root && t.isFunction(node)) return { type: 'FunctionRef', ref: functionId(node) };
    const result = { type: node.type };
    for (const key of ['name', 'value', 'pattern', 'flags', 'operator', 'kind', 'computed', 'prefix', 'optional', 'async', 'generator', 'method', 'shorthand']) {
      if (Object.hasOwn(node, key)) result[key] = node[key];
    }
    for (const key of t.VISITOR_KEYS[node.type] || []) {
      const value = node[key];
      result[key] = Array.isArray(value) ? value.map(n => normalize(n, root)) : normalize(value, root);
    }
    return result;
  }
  function compactCode(node) {
    function elide(n) {
      if (!n || !n.type) return n;
      if (t.isFunction(n)) return t.identifier('fn_' + n.start);
      if (t.isArrayExpression(n) && setsAt.has(n.start)) return t.identifier('codes_' + setsAt.get(n.start).slice(4,16));
      const copy = {...n};
      for (const key of t.VISITOR_KEYS[n.type] || []) copy[key] = Array.isArray(n[key]) ? n[key].map(elide) : elide(n[key]);
      return copy;
    }
    return code(elide(node));
  }
  function outputLiterals(node, result=[]) {
    if (t.isStringLiteral(node) && /^(?:[A-Z][A-Z0-9]{2,3}|0000)$/.test(node.value)) result.push({value:node.value,source:sourceRef(node)});
    else if (t.isConditionalExpression(node)) {outputLiterals(node.consequent,result);outputLiterals(node.alternate,result);}
    else if (t.isSequenceExpression(node)) outputLiterals(node.expressions.at(-1),result);
    else if (t.isLogicalExpression(node)) {outputLiterals(node.left,result);outputLiterals(node.right,result);}
    else if (t.isAssignmentExpression(node)) outputLiterals(node.right,result);
    return result;
  }
  for (const [node, p] of functionPaths) {
    const id = functionId(node), labels = [], conditions = [], returns = [], bindings = {}, identifierBindings = [], outputs = [];
    let name = node.id?.name || propertyName(node.key) || (p.parentPath.isVariableDeclarator() ? p.parentPath.node.id.name : null);
    ownWalk(node, n => {
      if (t.isStringLiteral(n) && /符合|不符合|入组条件|无法入组/.test(n.value)) labels.push(n.value);
      if (t.isIfStatement(n) || t.isConditionalExpression(n)) conditions.push({ expression: compactCode(n.test), source: sourceRef(n.test) });
      if (t.isReturnStatement(n)) {
        returns.push({ expression: n.argument ? compactCode(n.argument) : null, source: sourceRef(n) });
        outputs.push(...outputLiterals(n.argument));
      }
    });
    p.traverse({ Function(child) { child.skip(); }, ReferencedIdentifier(child) {
      const binding = child.scope.getBinding(child.node.name);
      if (binding) {
        const offsets = bindings[child.node.name] ||= [];
        if (!offsets.includes(binding.path.node.start)) offsets.push(binding.path.node.start);
        identifierBindings.push({reference_offset:child.node.start,name:child.node.name,binding_offset:binding.path.node.start});
      }
    }});
    const ownLabel = labels.find(s => /^符合MDC[A-Z]入组条件/.test(s)) ||
      labels.find(s => /^符合[A-Z][A-Z0-9]{2,3}(?:_\d+|[ab])?入组条件/.test(s));
    const group = ownLabel?.match(/^符合(.+?)入组条件/)?.[1];
    const isTerminal = /_group$/.test(name || '');
    const kind = isTerminal ? 'drg' : group?.startsWith('MDC') ? 'mdc' :
      group && /^[A-Z][A-Z0-9]{3}(?:[ab])?$/.test(group) ? 'drg_inline' : group ? 'adrg' : 'helper';
    functions.push({ id, kind, group: isTerminal ? name.replace(/_group$/, '') : group || null,
      name, source: sourceRef(node), labels, conditions, returns, outputs, bindings,
      identifier_bindings:identifierBindings, control: normalize(node, node) });
  }
  traverse(ast, { CallExpression(p) {
    const owner = p.getFunctionParent();
    if (!owner) return;
    const callee = p.node.callee;
    let target = null, resolution = 'unresolved';
    if (t.isFunction(callee)) { target = functionId(callee); resolution = 'inline_function'; }
    else if (t.isIdentifier(callee)) {
      const binding = p.scope.getBinding(callee.name);
      const n = binding?.path.node;
      const fn = t.isFunction(n) ? n : t.isVariableDeclarator(n) && t.isFunction(n.init) ? n.init : null;
      if (fn) { target = functionId(fn); resolution = 'lexical_binding'; }
    } else if (t.isMemberExpression(callee) && t.isNewExpression(callee.object) && t.isIdentifier(callee.object.callee)) {
      const binding = p.scope.getBinding(callee.object.callee.name), n = binding?.path.node;
      const cls = t.isClass(n) ? n : t.isVariableDeclarator(n) && t.isClass(n.init) ? n.init : null;
      const method = cls?.body.body.find(m => propertyName(m.key) === propertyName(callee.property));
      if (method) { target = functionId(method); resolution = 'new_instance_method'; }
    }
    calls.push({ from: functionId(owner.node), to: target, resolution, callee: code(callee).slice(0,160), source: sourceRef(p.node) });
  }});
  const tables = {};
  for (const key of ['CC', 'CCE', 'MCC', 'SS_VALID']) {
    const binding = exportScope.getBinding(exports[key]);
    const init = binding?.path.node.init;
    let literal = init;
    if (t.isCallExpression(init) && t.isMemberExpression(init.callee) &&
        t.isIdentifier(init.callee.object, { name: 'JSON' }) && t.isIdentifier(init.callee.property, { name: 'parse' }) &&
        init.arguments.length === 1 && t.isStringLiteral(init.arguments[0])) {
      JSON.parse(init.arguments[0].value); // Validate JSON grammar without executing source.
      literal = parser.parseExpression(init.arguments[0].value);
    }
    if (t.isObjectExpression(literal) && literal.properties.every(p => t.isObjectProperty(p) && t.isStringLiteral(p.value))) {
      const pairs = literal.properties.map(p => [propertyName(p.key), p.value.value]);
      tables[key] = { entries: pairs, source: sourceRef(init), duplicate_keys: pairs.length - new Set(pairs.map(p => p[0])).size };
    } else if (t.isArrayExpression(literal) && literal.elements.every(t.isStringLiteral)) {
      tables[key] = { entries: literal.elements.map(n => n.value), source: sourceRef(init) };
    } else throw new Error('Unsupported exported table: ' + key);
  }
  const exportBindings = Object.fromEntries(Object.entries(exports).map(([key, name]) => [key, exportScope.getBinding(name)?.path.node.start]));
  const mdcNodes = new Map(functions.filter(f => f.kind === 'mdc').map(f => [f.id,f.group]));
  const mdcCalls = calls.filter(c => mdcNodes.has(c.to)).sort((a,b)=>a.source.start-b.source.start);
  const flow = {representation:'lexical call order; use functions.control for conditional and return semantics',
    dispatcher_ids:[...new Set(mdcCalls.map(c=>c.from))],
    mdc_calls:mdcCalls.map(c=>({...c,group:mdcNodes.get(c.to)})),
    returned_targets:[...new Set(functions.flatMap(f=>f.outputs.map(o=>o.value)))].sort()};
  // Scope-aware readable export names. No global find/replace of short identifiers.
  for (const [key, name] of Object.entries(exports)) if (key !== name) exportScope.rename(name, 'OpenDRG_' + key);
  return { readable: code(ast), functions, calls, flow, sets: [...arrays.values()], tables,
    summary: { file, sha256: digest, exports, export_bindings: exportBindings,
      function_count: functions.length, classified: Object.fromEntries(['mdc','adrg','drg','drg_inline','helper'].map(k => [k, functions.filter(f => f.kind === k).length])),
      code_arrays: arrays.size, calls: calls.length, resolved_calls: calls.filter(c => c.to).length,
      table_counts: Object.fromEntries(Object.entries(tables).map(([k,v]) => [k,v.entries.length])),
      production_ready: false, representation: 'JavaScript control-flow IR; clinical predicates not automatically certified' } };
}
function writeJson(file, value) { fs.writeFileSync(file, JSON.stringify(value, null, 2) + '\n'); }
function writeJsonl(file, values) { fs.writeFileSync(file, values.map(v => JSON.stringify(v)).join('\n') + '\n'); }
function main(input, output) {
  fs.mkdirSync(output, { recursive: true });
  const filenames = fs.readdirSync(input).filter(n => n.endsWith('.js')).sort();
  const entry = filenames.find(n => /^index\./.test(n));
  if (!entry) throw new Error('Entry chunk not found');
  const entrySource = fs.readFileSync(path.join(input, entry), 'utf8');
  const decoded = deobfuscate(entrySource);
  fs.writeFileSync(path.join(output, 'entry.readable.js'), decoded.source + '\n');
  const entryAst = parse(entrySource), modules = {};
  walk(entryAst, n => {
    if (t.isObjectProperty(n) && t.isStringLiteral(n.key) && n.key.value.endsWith('.js') &&
        t.isArrayExpression(n.value) && t.isNumericLiteral(n.value.elements[0])) modules[n.key.value] = n.value.elements[0].value;
  });
  const inventory = [];
  for (const file of filenames) {
    const bytes = fs.readFileSync(path.join(input, file)), text = bytes.toString('utf8');
    if (!text.includes('group_record:')) continue;
    const module = Number(file.split('.')[0]);
    inventory.push({ file, module, logical_names: Object.keys(modules).filter(k => modules[k] === module), sha256: sha(bytes), bytes: bytes.length });
  }
  const target = modules['./chs_drg_30.js'];
  const engineFile = inventory.find(x => x.module === target)?.file;
  if (!engineFile) throw new Error('CHS-DRG 3.0 chunk missing');
  const analysis = analyzeEngine(fs.readFileSync(path.join(input, engineFile), 'utf8'), engineFile);
  fs.writeFileSync(path.join(output, 'engine.readable.js'), analysis.readable + '\n');
  writeJsonl(path.join(output, 'functions.jsonl'), analysis.functions);
  writeJsonl(path.join(output, 'code-arrays.jsonl'), analysis.sets);
  writeJson(path.join(output, 'exported-tables.json'), analysis.tables);
  writeJson(path.join(output, 'call-graph.json'), analysis.calls);
  writeJson(path.join(output, 'decision-flow.json'), analysis.flow);
  const csv = [['kind','group','function_id','start','end','conditions','return_count'], ...analysis.functions.filter(f => f.kind !== 'helper').map(f =>
    [f.kind,f.group,f.id,f.source.start,f.source.end,f.conditions.map(c => c.expression).join('\n'),f.returns.length])];
  fs.writeFileSync(path.join(output, 'rule-table.csv'), csv.map(row => row.map(v => '"' + String(v ?? '').replaceAll('"','""') + '"').join(',')).join('\n') + '\n');
  const summary = { entry: { file: entry, sha256: sha(Buffer.from(entrySource)), ...decoded.stats }, engines: inventory,
    selected_engine: analysis.summary, attribution: 'OpenDRG local distribution; version labels are vendor claims',
    limitations: ['No permission or feature flags changed', 'Only CHS-DRG 3.0 engine fully traversed; other engines inventoried',
      'Call graph resolves direct functions and new-instance methods; callbacks and arbitrary dynamic dispatch remain explicit unresolved calls',
      'Rule table is an index; ordered control IR and referenced helpers are required to interpret decisions'] };
  writeJson(path.join(output, 'summary.json'), summary);
  console.log(JSON.stringify({ entry: summary.entry, engine: summary.selected_engine }, null, 2));
}
if (require.main === module) {
  const [input, output] = process.argv.slice(2);
  if (!input || !output) throw new Error('Usage: node analyze.cjs INPUT_DIRECTORY OUTPUT_DIRECTORY');
  main(path.resolve(input), path.resolve(output));
}
module.exports = { deobfuscate, analyzeEngine, arithmetic, sha };
