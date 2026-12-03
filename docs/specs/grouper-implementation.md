# 开源分组器实现契约与交付计划

状态：实现设计，尚无可运行的正式分组服务。以[技术设计](../technical-design.md)、现有 Schema 和[原始资料复核](../rule-analysis/design-findings.md)为基础。本文明确工程行为；涉及官方业务的参数均由经审核的规则 profile 提供，不在代码里预设结论。

## 1. 产品形态与模块边界

首版交付一个可离线嵌入的 Python 分组库和 CLI，然后提供调用同一库的无状态 HTTP 服务。以两个独立引擎实现 DRG 与 DIP，共享类型化谓词运行时。生产请求只读取不可变规则包，Excel 解析与审核发生在离线构建阶段。

| 模块 | 输入 → 输出 | 职责 |
|---|---|---|
| SourceLoader | Excel → SourceRow/SourceCell | 原文、类型、坐标、分段表头和文件哈希 |
| DRGCompiler / DIPCompiler | SourceRow + Dictionary + SemanticProfile → RulePackage | 分别处理文本 DSL、关系表与备注，输出诊断和处理台账 |
| PackageLoader | 固定制品 → LoadedPackage | 哈希、版本、类型、引用、业务审核证据和适用范围校验 |
| CaseAdapter | 医院字段 → MedicalCase | 字段与代码表版本映射，保存完整性及输入来源 |
| FactProvider | MedicalCase + 包 → CaseFacts | CC/MCC、耐药、操作资格和派生视图；按引擎隔离 |
| PredicateRuntime | TypedIR + CaseFacts → Evaluation | true/false/unknown、证据及缺失依赖 |
| DRGEngine | 病例 + DRG 包 → 层级决策 | MDC/ADRG/DRG 路径、回退和默认分支 |
| DIPEngine | 病例 + DIP 包 → 组合决策 | 多阶段候选、视图作用域和覆盖关系 |
| ResultBuilder | 决策 + 包 → GroupResult | 组标识合法性、原因、可复现 trace |

建议目录继续采用现有技术设计的 core/drg/dip/api 分层；在 core 下补充 `package/`，在两个引擎内各增加 `facts/` 和 `resolution/`。首版不要求外部数据库、消息队列或分布式规则服务；集合与包元数据随进程只读加载，病例上下文为每次调用独立对象。

```mermaid
flowchart LR
  X[原 Excel] --> L[分段表头与源单元格]
  D[固定代码字典] --> C[分引擎编译器]
  L --> C
  S[经审核语义决定] --> C
  C --> A[审计与覆盖台账]
  C --> P[不可变规则包]
  P --> V[加载校验与索引]
  I[统一病例] --> F[隔离的病例事实]
  V --> F
  F --> E[DRG / DIP 执行器]
  E --> R[结果与源坐标解释]
```

## 2. 数据模型和完整性

外部输入保持 [MedicalCase Schema](../../schemas/medical-case.schema.json)。运行时内部另有两个只读类型，不接受客户端直接传入：

```text
ScalarFact<T> = {value: T | null, knowledge: known | absent | unknown, evidence[]}
CodeView = {known_items: [{code, case_path}], complete: bool, view_id, derivation[]}
Evaluation = {value: true | false | unknown, evidence[], missing_paths[]}
```

`absent` 表示明确无主要操作，区别于尚未提供。完整操作资料且 principal_procedure=null 时，正向成员判断为 false；数据缺失时为 unknown。复合视图保留已知成员，只有所有组成部分完整时才标 complete。`sex=unknown` 在值比较时是未知；`other` 是不同的已知枚举。

采用现有 API 约定：非 null 的其他诊断数组是完整列表；`[]` 是确认无其他诊断。医院只拿到部分其他诊断时，现有 Schema 无法同时表达“已知子集”和“不完整”，adapter 应拒绝将其作为完整数组静默提交，或在下一版 Case Schema 增加显式诊断完整性字段。不能在 v1 中自行发明含义不同的扩展字段。

所有规范化操作都通过固定版本 adapter；原始字段到 canonical case 的来源映射保留在调用上下文，trace 使用 canonical JSON Pointer，可由 adapter 反向定位。不能静默截短 ICD 编码、去掉 `x`、把诊断 `+/*` 当操作符或跨版本自动映射。

## 3. 三值谓词的可执行规则

Kleene 逻辑沿用 [DSL 规格](dsl.md)。`missing_paths` 只收集可能改变该谓词或最终决策的缺失字段，不能把整包字段依赖全部要求为必填。

| 谓词 | 可确定 true | 可确定 false | 其他 |
|---|---|---|---|
| any_in_set | 已知成员有匹配 | 视图完整且无匹配 | unknown |
| all_codes_present | 所需代码均在已知成员中 | 视图完整且缺至少一个 | unknown |
| not(any_in_set) | 完整且无匹配 | 已知有匹配 | unknown |
| 数值比较 | 已知值满足 | 已知值不满足 | unknown |

`code_descendant_of` 在标量字段上检查指定节点自身或后代；列表字段上固定为存在量词，沿用 any_in_set 的完整性规则。编译器将节点闭包展开为固定字典集合，并使用显式诊断/操作类型；不通过字符串 startswith 实现。需要“所有成员均属于”的未来规则，应增加显式操作符及 DSL 版本，不能改变现有 IR 含义。生产开放仍需业务审核确认源字段应使用何种匹配方式。

不完整集合的计数用区间 `[L,U]` 表示可能结果。L 是已知匹配数；unique_codes 模式可用目标有限集合大小作为 U；occurrences 模式在没有额外上界时 U 为无穷。只有所有可能值都满足比较才返回 true，所有都不满足才 false，否则 unknown。例如 L=2 时 `>=2` 为 true；`==2` 在 U>2 时为 unknown；L=3 时 `==2` 为 false。客户端列表出现次数能否代表实际操作次数需另行确认。

## 4. 规则包与 SemanticProfile

当前 manifest Schema 不足以表示包内全部制品。下列文件是拟实现的包格式；`semantic_profile` 仍为 manifest 中的 ID，加载时必须在包内解析到同 ID 内容。

```text
manifest.json             # 现有 schema 字段；artifact_hash 在哈希投影中排除
semantic-profile.json     # 入口、回退、量词、视图作用域、覆盖图、计数口径
rules.jsonl               # 生产 TypedIR；不含未解析文本动作
groups.json               # 终末标识及父子映射；DIP 组合定义
sets.json                 # 类型化集合、排除集合、字典闭包
dictionaries.json         # 字典 ID、版本、内容哈希、编码层级及匹配策略
source-map.jsonl          # rule / AST 节点 / 集合成员 → 原工作簿单元格
coverage.jsonl            # 每行与每个有值单元格的处理决定
semantic-decisions.json   # 带证据和验证用例的业务解释/源修订
verification.json        # 验证范围、金标准结果及证据内容哈希
```

制品哈希算法固定版本：对除 artifact_hash 外的 manifest 和上述文件作规范化序列化，按相对路径排序形成 `{path, sha256}` 清单，计算清单 SHA-256。JSON 对象键排序、UTF-8、禁止 NaN、禁止非规范浮点语义，JSONL 行顺序固定；整数规则阈值保存为整数。ZIP 时间戳、压缩方式、构建时间及包外签名不进入内容哈希。哈希自引用字段必须排除，其他语义、字典和验证内容均纳入。

加载流程必须重新计算哈希并验证实际证据内容，不只读取 `gates=true`。代码字典不能仅凭版本字符串信任；实际加载字典哈希必须匹配包声明。有效期采用 `[effective_from, effective_until)`，null 结束日期表示无上界；开始晚于结束、空区间或重叠修订无法唯一选择时拒绝加载/解析。

SemanticProfile 至少定义：

| 公共项 | DRG 项 | DIP 项 |
|---|---|---|
| ID、引擎、绑定源哈希、字段映射、字典匹配、决定引用 | MDC 入口、同级顺序、跨 MDC 回退 | 资格与先期的覆盖关系 |
| 缺失值规则、允许动作和事实提供器 | 各层空规则策略、占位状态映射 | 阶段及同阶段候选覆盖图 |
| 计数模式、范围展开、代码后缀处理 | CC 排除方向、重复诊断处理 | 主要/相关/全部操作作用域 |
| 适用地区、机构场景 | 默认子组的启用依据 | 保守视图适用阶段、空操作含义、基层 profile |

这些字段需要独立 Schema 和语义 validator，属于实施阶段 M1/M2 交付；本轮不声称它们已经有机器验证。任何条目未决都阻止完整生产包构建。研发可以运行显式 synthetic 包来验证机制，其组标识、字典和结果必须标明为合成。

## 5. 编译、修订和覆盖

Compiler 不自动修复业务规则。以 `(workbook_hash, sheet, cell, raw_hash)` 定位人工语义决定；决定包含解释后的 AST/处理类型、证据、审核记录、验证 case ID。源哈希或原文变化时旧决定失效。23 处混合表达式逐条处理，即使最终解释相同也要明确覆盖范围。

Loader 保留合并区域、原单元格和继承关系，仅在 adapter 明确许可的字段上展开合并值。空白条件不做普通向下填充。未知 Sheet、分段表头变化和未覆盖备注均产生编译诊断。

处理台账分三层：

1. 源行：标题、表头、规则、集合成员、说明或拒绝；每行唯一归类。
2. 有值单元格：参与谓词、名称、输出元数据、排序、父引用、已解释说明或拒绝；说明不能只标“已保存”。合并继承值指向原单元格。
3. 语义决定：绑定哪个规则/AST 节点、适用 profile、证据与验证用例；一个决定可以覆盖多行，但必须列出集合或查询结果哈希。

不得将解析 AST 直接序列化成生产 IR：先完成标量/列表类型检查、集合并集/交集降级、CC 事实绑定、范围展开、动作阶段检查与未知符号拒绝。`derive_fact.target` 只能是当前引擎注册的事实提供器 ID，不能是模块路径、任意字段名或动态 Python。事实依赖有环时编译失败；不执行运行时 LLM 或 eval。

## 6. DRG 决策算法

Engine 遍历的是已编译的控制流计划，不在请求时推断 Excel 空白含义。建议以明确状态表示 `enter_mdc → select_adrg → compute_cc_if_needed → select_drg → terminal`；每条失败转移、unknown 阻断和继续下个 MDC 的边都由 profile 定义。

对于审核为 first-match 的同级列表：

```text
按 profile 定义的源顺序遍历候选：
  false   → 继续
  unknown → 保留为阻断候选；禁止直接选择后续默认组
  true    → 若更早阻断候选能改变终末结果，返回 insufficient_data
            否则沿当前节点继续执行
全部 false → 沿 profile 的 no-match 边执行
```

只有控制流静态证明所有可能路径到同一个终末组，才能认定更早 unknown 不影响结果；首版可以保守返回 insufficient_data，不能无证明忽略 unknown。节点命中与最终分组成功分开：MDC 命中但无 ADRG 时，按该节点的回退策略执行，不自动结束也不自动继续。

默认 DRG 是依赖“所有前序分支不成立”的显式动作。314 个单子组 ADRG 可编译为直达终末边，224 个多子组 ADRG 可编译为有序分支加默认边，前提是对应语义决定已审核。000/0000 和 B00—Y00 等节点的状态映射逐类定义，不向输出组表添加未经确认的成功组。

### CC/MCC 事实提供器

对每个已知次要诊断查 CC 索引，记录类别和排除引用。按经确认的排除策略检查指定病例诊断视图；不把排除表倒置关系写死在公共 Runtime。每个候选得到 retained/excluded/unknown 和证据；“无”引用需要显式 no-exclusion 策略。

分别生成 `drg.cc`、`drg.mcc` 的三值存在事实，而不是过早合并为 NONE/CC/MCC。已知未排除 MCC 可以证明 mcc=true；未发现 MCC 但次要诊断不完整则 mcc=unknown。最终类别优先由 DRG 规则及源排序决定。每个事实能回溯到次要诊断索引、CC 行、排除集合和排除匹配证据。

## 7. DIP 状态机、视图和冲突消解

先生成资格事实及命名操作视图，再按 profile 依赖图调度先期、并项、烧伤、肿瘤、结核、基础候选。基层 profile 单独选择。这里的“先生成”仅指依赖计算，绝不表示资格结果必定覆盖先期结果。

`original` 视图始终保留原主要/其他操作。`conservative` 是带派生证据的视图，其可见主要操作、其他操作和适用阶段由包决定。每条规则绑定 view_id：禁止在全局变量中清空手术列表，也禁止把“不可作为主要操作”自动解释为从其他操作选一个替换。

候选结构：

```text
Candidate = {
  rule_id, phase, target, result: true|false|unknown,
  diagnosis_evidence[], procedure_evidence[], view_id,
  missing_paths[], source_refs[]
}
```

优先级表示为有向无环图 `A dominates B`，每条边附审核依据与适用条件；存在条件的边也要作为三值谓词执行。以下算法适用于当前病例上已确定的覆盖边：

1. 收集 T（true 候选）和 U（unknown 候选）。
2. 在 T 中移除被其他 T 候选覆盖的项，得到最大候选集合 W。
3. W 恰有一个候选 w，且每个 U 都被 w 确定覆盖时，w 可成为胜者。
4. 若 U 或未确定的覆盖边仍能改变胜者或业务状态，返回 insufficient_data。
5. 若冲突无法通过补齐缺失数据消解，且 W 有多个不可比较候选，返回 ambiguous。
6. T/U 均空且资格没有阻断时为 ungrouped；是否 excluded 由资格动作及其覆盖关系确定。

对“多个已命中候选 + 未知候选可能同时覆盖它们”的情况，先返回 insufficient_data；不能在仍可能产生唯一胜者时提前固定 ambiguous。未定义的业务优先级属于包编译缺口，不属于病例字段缺失。

一个原始行可能展开为多个谓词分支，内部仍归属同一规则输出；只有包声明同一目标及同一组合语义时才能合并证据。不同 DIP 源行即使诊断/操作相同也不能任意去重。输出组合键由确认过的分组规范决定，保留 source_sequence，禁止把它冒充全国统一组码。

## 8. 解释、版本和失败契约

沿用 [API 规格](case-and-api.md) 的 HTTP/业务状态。缺包、包不适用、包未审核发生在执行前；运行故障不会产生“未入组”结果。`grouped` 必须对应包终末组表中合法 target，并在 DRG 下满足父子关系，在 DIP 下满足组合定义。

解释至少能回答：用了哪个包和字典；哪些条件成立；更优先的规则为什么没选；哪些字段缺失；是否应用了操作视图；每个结论对应哪个 Excel 单元格。因默认分支入组时必须记录前序排除证据。

现有 trace Schema 只有规则级事件，因此 loader/version 事件单独进入调用诊断；不能伪造一个 Excel source 塞入 trace。拟在 `details` 下规范化 `candidates`、`missing_paths`、`conflicts`、`combination`、`mdc/adrg`，并在下一次 Schema 修订中按 system 分支验证。现有开放 details 不等于已经有这些字段的强契约。

group/explain 调用同一次决策实现。trace 大小时按完整事件截断，保留决策路径与 `trace_truncated`；原始病例不默认写入日志。引擎返回值的确定性比较排除外层请求 ID 和耗时。

## 9. 索引与运行方式

先实现无索引解释执行器作为行为基准，再加入只影响候选召回的索引。DRG 用 `(MDC → ADRG → DRG)` 有序数组与类型化集合；CC 用诊断到候选条目的映射；DIP 用诊断层级闭包、操作成员到规则的倒排索引。

候选召回必须覆盖未知和负向条件。含 `not`、空操作默认、未知诊断/操作、先期全诊断的规则放入适当保守候选桶；不能因未知字段没有索引键就丢弃规则。优化验收要求逐病例比较扫描版与索引版的 status/group/缺失字段/决策依据，差异为零后才能替换。

规则包只读共享，FactProvider 和谓词缓存均为单病例作用域。热更新先完成加载校验，再原子切换 registry 指针；每次请求持有入口时解析出的包对象直至结束。首版不缓存跨病例的完整结果。性能目标先测量包加载、内存、单例 p50/p95/p99、批量吞吐与 trace 开销，再设固定硬件基线。

拟议 CLI：`inspect`、`audit`、`compile`、`validate-package`、`group`、`explain`、`diff`。当前仅有 scripts 下的提取/审计/profile 脚本，这些 CLI 命令尚未实现。批量 group 采用逐行 JSONL，保留请求行号；单病例错误不得中断其他行，包级错误使整个批次启动失败。

## 10. 开源交付与实施验收

代码许可建议 Apache-2.0，正式 LICENSE 与贡献署名在项目发布时确定。源 Excel、导出规则、代码字典各有独立来源及许可记录；代码开源不自动授予这些数据的分发权。公开代码包可以先包含编译器、合成规则包、格式说明和测试工具，使社区在规则资料未能打包分发时仍可导入其有权使用的文件。

| 里程碑 | 交付 | 验收 |
|---|---|---|
| M0 资料理解（本轮） | 全量复核、结构画像、执行契约和已知缺口 | 16 Sheet 行数/哈希复现，设计示例符合现有 Schema |
| M1 公共运行时 | CaseAdapter、三值 Runtime、内存包、扫描执行器、synthetic CLI | 缺失/完整/重复/计数区间测试；没有真实病例即可验证 |
| M2 编译及规则治理 | 两个 Compiler、profile Schema、源决定/单元格覆盖台账、包哈希 | 23 处歧义逐条处理；未决项清单完整；草案不进生产注册 |
| M3 DRG 闭环 | 层级状态机、CC/MCC、默认及回退、独立金标准 | 每个分支正反/边界；默认组与 unknown、排除方向专项对照 |
| M4 DIP 闭环 | 资格/视图/候选图、各辅助模块、基层包 | 先期 16/17 重叠、联合治疗、耐药阴性、三类操作限制对照 |
| M5 服务与发布 | SDK/HTTP、扫描与索引对照、包 diff、原子切换/回滚 | API 契约通过、完整金标准、许可和适用范围证据齐备 |

M1 可立即独立实现；M2 的完整生产编译、M3/M4 的业务正确性验收依赖正式语义证据和参考分组结果。开发进度与业务认证进度分别记录，不因证据缺失阻止合成机制测试，也不把机制测试报告包装成正式分组正确率。

金标准沿用现有 pending 计划，并增加实际可区分算法的对照：

- DRG：BB2 的 MCC/CC/无并发症；其他诊断 unknown；排除命中前后；IC2 两个不同代码与重复同代码；单子组/默认子组/跨 MDC 回退。
- DIP：96.7201 和 39.9500x007 均在其他操作时的先期冲突；并项 G34 仅有某个 OR 备选项；肿瘤单项与多个联合项同时满足；耐药资料缺失；保守转换前后各阶段结果。
- 边界：新生儿日龄 28/29、体重 999/1000/1499/1500/1999/2000/2499/2500；年龄参考时点；编码范围两端及扩展码；空列表与未知列表。
- 变形：其他诊断/操作重排、重复存在性证据、无关资料添加；保留所有能影响计数与优先级的例外。候选行正例不等于最终分组正例，必须分别统计。

每个期望组由独立依据确定后才纳入金标准；本轮没有添加猜测的正式组号或声称任何真实病例已经通过。
