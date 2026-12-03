# OpenDRG 本地实现分析

离线分析用户持有的 OpenDRG 网页分发包。工具不修改输入、不解锁功能、不向 OpenCHS 注册规则包。静态提取器不执行输入 JavaScript；行为探针另行显式运行，只使用合成数据。

## 重现

需要 Node.js 20+、Python 3.9+。依赖只属于本工具，固定版本和 npm lockfile 不影响 Python 分组运行时。

```sh
npm ci --prefix tools/opendrg-analysis --ignore-scripts --no-audit --no-fund
node tools/opendrg-analysis/analyze.cjs '/path/to/OpenDRG分组器免费版' tools/opendrg-analysis/output
python3 tools/opendrg-analysis/compare.py docs/rule-analysis/audit/rows.jsonl tools/opendrg-analysis/output
node tools/opendrg-analysis/probe.cjs --execute-local-engine '/path/to/OpenDRG分组器免费版' tools/opendrg-analysis/output
npm test --prefix tools/opendrg-analysis
```

`rows.jsonl` 若不存在，先按项目文档运行 `inspect_workbooks.py` 和 `audit_rules.py`。每次重新提取后应重新运行比较和探针，不复用旧分析报告。探针核对输入引擎 SHA-256，输入变化时拒绝复用旧提取。

## 输出

| 文件 | 内容 |
|---|---|
| entry.readable.js | 通过有限次数的静态校验和搜索恢复旋转字符串表；按词法绑定替换常量解码调用，保留引导代码、变量别名和功能分支 |
| engine.readable.js | CHS-DRG 3.0 模块的格式化代码；按词法作用域重命名六个导出绑定，不伪造原作者变量名 |
| summary.json | 输入哈希、30 个引擎的清单、入口解码统计、所选引擎覆盖边界 |
| functions.jsonl | 每个函数的标签、条件、返回值、词法绑定位置，以及保留分支/短路/顺序的 JavaScript 控制流 AST |
| code-arrays.jsonl | 纯字符串数组及全部出处，按有序数组内容哈希归并 |
| exported-tables.json | CC、MCC、CCE、有效操作表；重复对象键保留为键值对供审计 |
| call-graph.json | 调用边、词法或直接实例方法的解析结果，以及显式未解析调用 |
| decision-flow.json | MDC 调用顺序、调度函数引用、静态返回标识目录 |
| rule-table.csv | 按函数索引的规则表，包含条件、原位置；不是独立可执行规则包 |
| workbook-comparison.json | 与 OpenCHS 原始审计行比较的集合、CC、排除关系和返回标识差异 |
| probes.json | 合成病例原始输入、引擎输出、整理前后对照和逆序重放结果 |

`functions.jsonl` 中的 `fn_<offset>` 引用 `fn:<offset>`；`codes_<hash前12位>` 是完整 `set:<sha256>` 的展示名。机器解析使用完整 ref，不能以短展示名识别集合。源位置是原文件 **UTF-16 code unit 的半开区间**，与 JavaScript `slice(start,end)` 一致；不是 UTF-8 字节偏移。原始 SHA-256 按 UTF-8 文件内容计算。

函数分类依赖方法名和函数自身的日志标签，仅用来导航。ADRG 可被拆成多个函数，终末逻辑也可能内联；分类数量不能当作临床分组数量。真假语义必须读取控制流，不从“符合”日志反推。

静态调用图只解析词法函数和 `new Class().method()`；变量接收者、回调及一般动态分派保留为 unresolved。因此它不是完整可达性证明。`functions.control` 是 JavaScript 分析表示，未声明为 OpenCHS RuleIR，也未自动处理 JS 类型转换、派生事实和临床语义。

## 执行与来源边界

`probe.cjs` 会执行传入的本地模块，适用于已检查的参考实现。Node VM 用于隔离原型改动与病例状态，**不是运行不可信代码的安全边界**。生产分组 API 不导入本工具、不执行这些 JavaScript 文件。169 个测试样本只能验证已测行为；原引擎自身不是独立临床金标准。

`output/` 被本目录 `.gitignore` 排除：用户本地可查看完整反混淆文件、规则数据和行为结果；可提交部分包含分析工具、合成测试与事实摘要。来源为 OpenDRG，当前分发包中的 3.0 代码许可未单独确认，不能因旧版本仓库使用 Apache-2.0 就把所有分发文件视为同一授权。

分析结论及已经吸收进 OpenCHS 的改动见 [实现分析报告](../../docs/rule-analysis/opendrg-implementation-analysis.md)。

## MDCE 工作簿闭环（研究包）

Python 还需要项目测试依赖 `jsonschema`。先完成上面的静态提取，再运行：

```sh
python3 tools/opendrg-analysis/mdce.py build docs/rule-analysis/audit/rows.jsonl tools/opendrg-analysis/output/mdce/package
python3 tools/opendrg-analysis/mdce-cases.py docs/rule-analysis/audit/rows.jsonl tools/opendrg-analysis/output/mdce/cases.jsonl
node tools/opendrg-analysis/mdce-reference.cjs --execute-local-engine '/path/to/OpenDRG分组器免费版' tools/opendrg-analysis/output tools/opendrg-analysis/output/mdce/cases.jsonl tools/opendrg-analysis/output/mdce/reference-results.jsonl
python3 tools/opendrg-analysis/mdce.py run tools/opendrg-analysis/output/mdce/package tools/opendrg-analysis/output/mdce/cases.jsonl tools/opendrg-analysis/output/mdce/openchs-results.jsonl
python3 tools/opendrg-analysis/mdce-diff.py tools/opendrg-analysis/output/mdce
```

包构建必须使用空输出目录；重复研究请统一替换以上 `output/mdce` 为新目录。构建只接受固定工作簿哈希，逐条记录 100 个源规则的处理结果，98 条编译、2 条具名排除；不跳过未知编译失败。规则来自工作簿，通过 OpenCHS 自身编译器和运行时执行。`research-assumptions.json` 记录人口学、集合、默认组、CC 和 QY 的研究假设；全部发布闸门保持 false。

参考运行包含原始 CSV 入口和“次要诊断派生 CC/MCC 后调用核心”的第二适配路径。后者只是重建观察到的网页事实口径，并非浏览器 UI/QC 端到端测试。两个适配器仅接受此处生成的简单合成输入；缺失值和无效类型另行标记，不计入可比样本。差分器拒绝重复/缺失病例 ID 和混用包结果，输出完整差异、实际命中分支以及输入文件哈希。未经过官方金标准认证。

## 全 MDC、集合表示和计数对照

`--all-mdc` 构建覆盖全 26 个 MDC 的研究包，保持源优先级。研究假设明确包括 MDCA 空入口、ZZ1 常量兜底、未命中 ADRG 时继续 MDC、QY 状态，以及可切换的计数口径；51 个源占位项排除，不能据此声称所有临床语义已获确认。

```sh
python3 tools/opendrg-analysis/set-audit.py docs/rule-analysis/audit/rows.jsonl tools/opendrg-analysis/output
python3 tools/opendrg-analysis/mdce.py build docs/rule-analysis/audit/rows.jsonl tools/opendrg-analysis/output/all-mdc/package --all-mdc
python3 tools/opendrg-analysis/routing-cases.py tools/opendrg-analysis/output
node tools/opendrg-analysis/mdce-reference.cjs --execute-local-engine '/path/to/OpenDRG分组器免费版' tools/opendrg-analysis/output tools/opendrg-analysis/output/all-mdc/cases.jsonl tools/opendrg-analysis/output/all-mdc/reference-results.jsonl
python3 tools/opendrg-analysis/mdce.py run tools/opendrg-analysis/output/all-mdc/package tools/opendrg-analysis/output/all-mdc/cases.jsonl tools/opendrg-analysis/output/all-mdc/openchs-results.jsonl
python3 tools/opendrg-analysis/mdce-diff.py tools/opendrg-analysis/output/all-mdc --all-mdc
```

第二计数包在 build 时另加 `--count-mode occurrences`，输出到另一个空目录，同样调用 run 对照。研究中原工作簿集合交集使用 `unique_codes`，没有为了匹配重复操作结果默默更改。

`hierarchy-cases.py PACKAGE OUTPUT` 为每个 ADRG 寻找同时满足其 MDC 和本级谓词的合成输入，再添加 CC/MCC 变体；它不宣称该 ADRG 能在完整路由中胜出。实际前序截获和未命中目录由运行后的 trace 统计。生成器不是完备求解器，找不到样例必须写入 `witness-gaps.json`，不能判定规则不可达。

```sh
python3 tools/opendrg-analysis/hierarchy-cases.py tools/opendrg-analysis/output/all-mdc/package tools/opendrg-analysis/output/hierarchy
node tools/opendrg-analysis/mdce-reference.cjs --execute-local-engine '/path/to/OpenDRG分组器免费版' tools/opendrg-analysis/output tools/opendrg-analysis/output/hierarchy/cases.jsonl tools/opendrg-analysis/output/hierarchy/reference-results.jsonl
python3 tools/opendrg-analysis/mdce.py run tools/opendrg-analysis/output/all-mdc/package tools/opendrg-analysis/output/hierarchy/cases.jsonl tools/opendrg-analysis/output/hierarchy/openchs-results.jsonl
```

差分器默认在病例目录的 `package/` 读取包；全层级对照可使用 `--package` 指定共享研究包。`set-audit.py` 根据源码的创伤类别标头还原集合，OP_ALL 对比导出的 SS_VALID，并为其余集合列出最近数组和实际函数出处。最近数组相似不等于语义等价；FL2 合并数组恰好说明还要核对调用条件。

## 完整研究路由的节点见证

`path-coverage.py PACKAGE EMPTY_OUTPUT` 复用已验证包，为全 ADRG 生成种子，
扩展终末属性边界和 CC/MCC，再对前序截获执行有界源编码搜索。全部输入经过
MedicalCase adapter 和正式包执行核心；不会修改规则来提高覆盖。

输出病例、逐次观察、逐节点台账和哈希摘要。没有见证只能标记未找到，
不能证明不可达；命中计数也不是临床正确率。此次测得 513 ADRG 和 846 终末
均有至少一个实际命中，见[研究报告](../../docs/rule-analysis/drg-path-coverage.md)。
该命令不调用 OpenDRG，也不产生独立期望值。
