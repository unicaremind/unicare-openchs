# OpenCHS Rule Engine 技术设计

状态：架构草案，基于仓库内两份工作簿完成结构及原始规则提取；尚未完成官方业务语义认证或实现分组引擎。目标首批规则包为 CHS-DRG 3.0 与 DIP 3.0。

详细阅读路径：[原始资料复核与设计依据](rule-analysis/design-findings.md) → [分组器实现契约与交付计划](specs/grouper-implementation.md) → [Case/API](specs/case-and-api.md)、[DSL](specs/dsl.md)、[决策表](specs/decision-tables.md)、[验证发布](specs/validation-and-release.md)。本文给出总览，实现契约补充算法、制品格式、候选消解与验收标准；业务未决项仍须补证。

## 1. 定位与边界

OpenCHS — 开源中国医保支付分组引擎（China Healthcare Payment Engine）。共享规则执行基础设施，独立维护 DRG 与 DIP 的编译器、执行顺序及业务算法。未来医保审核、结算清单质控、编码校验、地方规则以独立插件扩展；本期不实现支付金额计算或 UnicareOS 产品功能。

本文件中的工作簿事实以 Sheet 和坐标为依据；执行策略属于设计提案，凡原文件不足以确定的语义必须关闭发布闸门，不能用猜测替代官方规则。文件标题含“3.0”并不等同于已核实发布来源、生效范围或完整性。

```mermaid
flowchart TD
    API[REST API / Python SDK] --> CASE[Unified MedicalCase / 标准化]
    CASE --> DRG[CHS-DRG Engine]
    CASE --> DIP[DIP Engine]
    DRGX[DRG Excel] --> DRGC[DRG Compiler]
    DIPX[DIP Excel] --> DIPC[DIP Compiler]
    DRGC --> DRGP[DRG Rule Package]
    DIPC --> DIPP[DIP Rule Package]
    DRGP --> DRG
    DIPP --> DIP
    DRG --> CORE[Rule Runtime / Sets / Version / Trace]
    DIP --> CORE
    CORE --> RESULT[统一结果与解释]
```

## 2. 规则源解析成果

完整字段、行数、合并区域、可见状态及文件 SHA-256 见 [解析清单](rule-analysis/README.md) 与 [机器清单](rule-analysis/inventory.json)。两个 `.cells.jsonl` 文件逐单元格保留原始值、类型、坐标和公式信息；空白样式单元格不输出。解析不修改原 Excel，不自动填充合并单元格，不把说明行当病种。

- DRG：`e8b3d9e98f0a43b0823fe5d31758c891.xlsx`，6 个 Sheet，529,521 个有值单元格；MDC、ADRG、DRG、集合、CC、排除表。
- DIP：`304d49bda67940e89dd9e401b01ae672.xlsx`，10 个 Sheet，53,621 个有值单元格；先期、并项、烧伤、肿瘤、结核、耐药附表、基础规则、诊断排除、操作限制、基层病种。
- 全部 16 个 Sheet 的 Excel `<f>` 公式数为 0。DRG 的规则列是文本 DSL；DIP 包含编码列表、范围、组合和自然语言说明，不能直接查表替代编译。

### 2.1 DRG 映射

| Sheet | 编译目标 | 关键约束 |
|---|---|---|
| MDC | MDC 节点与排序 | 第 2 行表头；规则可为空，不能默认真 |
| ADRG | ADRG 节点及父 MDC | 第 1 行表头；MDC 内排序 |
| DRG | 终末分组及父 ADRG/MDC | 第 1 行表头；空规则需要显式默认分支解释 |
| 集合 | 类型化诊断/操作集合 | 编码按字符串保存；集合名不能仅匹配 `DI_`/`OP_`，还存在 `OP1_`、`DI3_` 等 |
| CC | 并发症类别及排除关系 | 区分 MCC、CC，保留排除表引用 |
| 排除表 | 排除集合 | 校验 CC 引用完整性 |

例如 `MDC!C4` 含 NL、XSRTL、ZYZD、ZYSS 和 `not in`；`ADRG!C3` 为 `ZYSS in OP_AA1`。全量规则中还出现 QTZD、QTSS、XSRTZ、XB、大小写不同的 OR、`length`、花括号集合以及 `_x000D_` 转义残留。必须由词法分析处理，禁止直接 `eval`。

`ADRG!A2=000` 与 `DRG!A2=0000` 是实际源记录，但是否代表兜底、错误组及返回条件尚待核实，不能直接解释为成功分组。

### 2.2 DIP 映射与例外

| Sheet | 编译目标 | 关键语义 |
|---|---|---|
| 一、先期分组 | early rules | H14/H16/H17 扩展到全部操作；H20:H23 扩展到全部诊断 |
| 二、并项规则下的核心病种 | merge candidates | 主要操作与相关操作分开建模，不能简单合并字符串 |
| 三、诊断辅助细分-烧伤类病种 | burn predicates | 程度、面积和其他诊断证据 |
| 三、诊断辅助细分-肿瘤类病种 | tumor predicates | 范围、联合操作及主/相关操作范围 |
| 三、诊断辅助细分-结核类病种 | tuberculosis predicates | 耐药阳性与阴性条件不同 |
| 附表—结核耐药诊断 | resistance set | 供结核规则引用 |
| 四、基础规则下的核心病种 | base candidates | 空操作字段不能未经核实解释为任意操作 |
| 五、不纳入分组的主要诊断 | diagnosis eligibility | 诊断匹配粒度及与先期的关系待核实 |
| 五、不纳入分组的主要手术操作 | procedure eligibility/transform | 不是统一排除病例 |
| 六、基层病种 | primary-care profile | 独立适用范围，不默认混入核心病种 |

操作限制表 C 列实际有 4,017 行“按保守治疗入组”、87 行“不可作为主要手术操作”、7 行条件允许的说明。三种动作分别编译，不删除原始病例操作；是否及如何继续分组由经验证的策略决定。

肿瘤表 `G4=99.2503+99.2800x005` 需表达联合操作；`E3=C00-C75` 是编码层级范围。结核表 H3/H4 明确以主要诊断耐药扩展码及其他诊断 U84.300 判断耐药。先期 H16 明确“同时包含”两个操作；这些文字必须编译为可追踪谓词，而不是丢弃备注。

## 3. 模块布局与依赖

```text
openchs/
  core/
    model/          # MedicalCase、结果、错误
    loader/         # Excel 解码、表头适配、来源坐标
    rule_engine/    # 类型化谓词执行，无病种流程
    expression/    # AST、类型检查、三值逻辑
    sets/           # 编码集合、索引、字典层级
    compiler/       # 通用 IR、校验、包序列化
    trace/          # 结构化事件与证据
    version/        # manifest、哈希、规则注册
  drg/
    compiler/
    mdc/
    adrg/
    cc_mcc/
    exclusion/
    grouper/
  dip/
    compiler/
    disease/
    procedure/
    combination/
    merge_rules/
    auxiliary/
    exclusion/
    grouper/
  api/
```

建议首版 Python：标准库 XML/ZIP 完成当前盘点，业务解析可使用 openpyxl，模型与 API 拟采用 Pydantic/FastAPI，具体依赖版本在实现时固定。core 不得导入 drg/dip；drg 与 dip 不互相导入。API 通过 Engine 协议调用 `group(case, package, trace_level)`。同一个病例可交给两个引擎，运行上下文和派生事实完全隔离。

## 4. Unified Case Schema v1

| 字段 | 类型 | 约束/含义 |
|---|---|---|
| principal_diagnosis | string | 必填，原始编码保留 |
| secondary_diagnoses | list[string] 或 null | 空列表表示确认无；null/省略表示未知 |
| principal_procedure | string 或 null | 配合 procedures_complete 区分无操作与资料缺失 |
| secondary_procedures | list[string] 或 null | 不将主要操作混入其中 |
| procedures_complete | boolean | 操作资料是否完整；省略按 false |
| age | integer 或 null | 已满周岁，非负，不以缺失代替 0 |
| age_days | integer 或 null | 日龄，NL/XSRTL 映射须经语义确认 |
| sex | enum 或 null | male/female/other/unknown；XB 源值映射单独维护 |
| birth_weight | integer 或 null | 克；XSRTZ 映射待核实 |
| discharge_status | string 或 null | 带代码表版本，不能自由推断 |
| diagnosis_code_system/version | string | 必须由病例或接口配置明确提供 |
| procedure_code_system/version | string | 同上 |
| discharge_date | date 或 null | 生效版本选择依据之一 |
| extensions | object | 命名空间化扩展；规则读取前需注册类型 |

`all_diagnoses`、`all_procedures` 是只读派生视图；保留原始顺序和索引供追踪，成员判断可去重。编码不得数值化，不擅自改动 `x`、小数点、扩展码，不把父类编码当作精确编码。年龄字段冲突返回 invalid_input；缺少某条决策所需字段返回 insufficient_data，不能默认为不匹配。

## 5. 公共 DSL 与 IR

Excel 方言属于各引擎 Compiler；core 只接受版本化、类型化 JSON AST。共享操作符包括 `all/any/not`、`eq/lt/lte/gt/gte`、`in_set`、`any_in_set`、`all_codes_present`、`count`、显式 `code_descendant_of`。`length` 的参数及计数对象由 DRG 方言适配，禁止隐式把字符串长度当操作数量。

```json
{
  "dsl_version": "0.1.0",
  "id": "drg.3.0.adrg.AA1",
  "system": "DRG",
  "phase": "adrg",
  "parent": "MDCA",
  "priority": 1,
  "when": {"op": "in_set", "field": "principal_procedure", "set": "OP_AA1"},
  "action": {"type": "candidate", "target": "AA1"},
  "source": {
    "sha256": "aae8c10f7a5bb5317898c5ef763b7beeec1d7f863da286269d4dc4dd186e2e1f",
    "workbook": "e8b3d9e98f0a43b0823fe5d31758c891.xlsx",
    "sheet": "ADRG",
    "cells": ["A3", "C3", "D3", "E3"]
  }
}
```

源引用还须包含 workbook SHA-256。`QTZD in MCC` 应指向本病例经排除处理后的并发症事实，不应直接检查全局 MCC 集合。列表 `in` 的“任一”语义需在方言规格中确认；集合并集、交集不得混淆。

DIP 的 `|`、`+`、`C00-C75` 分别作为候选析取、同时满足、层级范围的待验证方言；每类 Sheet 显式配置文法与操作范围，不做全表字符替换。范围按固定版本 ICD 字典展开，不能按字符串大小比较。自然语言使用有限的、经过审核的适配规则；不识别的句子产生编译错误并带坐标，不能运行时调用 LLM 猜测。

谓词结果为 true/false/unknown。只有不影响最终决策的 unknown 才能被逻辑短路；较高优先级候选为 unknown 时，不得落入低优先级组。运行时不访问网络、时钟或随机数。

## 6. Compiler 与规则包

流水线：源哈希与文件元数据 → 所有 Sheet 原始单元格 → Sheet adapter/合并区域解析 → 类型化中间表 → DRG/DIP 方言 AST → 引用及业务约束校验 → 不可变规则包。

表头变化、未知 Sheet、空规则、重复 ID、排序冲突、悬空集合/父组引用、非法编码、无法解释的说明均形成诊断。每条源数据行必须归类为规则、集合、说明或拒绝记录；没有静默丢弃。重复集合成员可去重但保留所有出处，冲突记录不可覆盖。

manifest 至少包含 system、rule_version、package_revision、region、care_setting、effective_period、source_sha256、compiler_version、dsl_version、case_schema_version、code_dictionary_versions、semantic_profile、artifact_hash。DRG/DIP 的版本命名空间独立，3.0 不唯一确定制品。生效范围未确定的包只允许草案模式，不注册生产 API。

相同输入文件及编译配置必须生成相同 artifact_hash；固定排序、稳定 JSON 序列化，构建时间放外部构建记录。地方扩展以显式覆盖清单引用基础包哈希，检查冲突；禁止直接改国家包。

## 7. DRG 执行顺序（待业务验证的实现契约）

1. 校验输入、锁定包、标准化编码及派生事实。
2. 按 MDC 排序评估入口，先期与新生儿等分支使用专门语义；不能将空 MDC 规则当无条件命中。
3. 在当前 MDC 内按 ADRG 排序评估。是否在无 ADRG 命中时继续后续 MDC 必须写入 semantic_profile；未确认不得发布。
4. 对其他诊断计算 CC/MCC：读取类别和排除引用，以主要诊断等已确认条件过滤，保留每条被排除的证据。排除方向与重复诊断处理需要权威样例验证。
5. 在选定 ADRG 内评估 DRG 条件及明确的默认分支，使用源排序。空规则仅在被编译器确认为默认分支时有效。
6. 唯一决策返回 grouped；没有候选返回 ungrouped；无法按已确认优先级消解的多个候选返回 ambiguous；unknown 阻碍决策返回 insufficient_data。

MDC/ADRG/DRG 的排序列提供显式顺序证据，但单靠工作簿不能证明所有跨分支回退规则。禁止用代码字典排序代替源顺序。

## 8. DIP 执行顺序（独立状态机）

1. 校验病例与 DIP 包适用范围，保留全部诊断/操作证据。
2. 计算诊断资格、操作限制与保守治疗视图，不修改原始病例；资格规则与先期规则谁可覆盖谁由 semantic_profile 明确。
3. 评估先期候选，逐条落实备注规定的全部诊断/全部操作范围及“同时包含”。
4. 分别生成并项、烧伤、肿瘤、结核、基础候选；基础索引可预计算以加速，但预匹配不能抢先决定最终结果。
5. 根据审核过的优先级图处理先期、并项、辅助细分、基础之间的覆盖；来源 Sheet 次序仅是线索，不能直接视为官方执行优先级。
6. 独立 primary-care profile 处理基层病种；输出最终组合、候选和消解证据。

首版建议候选优先级假设为先期 → 并项 → 辅助细分 → 基础，但必须以来源说明和金标准验证后才能启用。存在循环覆盖或未定义冲突时编译失败；运行时无可确定胜者返回 ambiguous。

内部 rule_id 使用 system + Sheet + 稳定源标识，序号保留为 source_sequence。正式 group 编码及组合键需核实，不把 Excel 行号/序号自称为官方 DIP 编码。没有分值表就不返回推测分值或支付额。

## 9. API 与 SDK 契约

提供 `POST /v1/drg/group`、`/v1/drg/explain`、`/v1/dip/group`、`/v1/dip/explain`、`/v1/group`。专属接口 system 可省略，若提供必须与路由一致。统一接口 system 必填；explain 与 group 使用同一次执行逻辑，仅 trace 粒度不同。

```json
{
  "system": "DIP",
  "version": "3.0",
  "package_revision": "<固定制品修订号>",
  "case": {
    "principal_diagnosis": "<诊断编码>",
    "secondary_diagnoses": [],
    "principal_procedure": null,
    "secondary_procedures": [],
    "procedures_complete": true,
    "diagnosis_code_system": "<字典标识>",
    "diagnosis_code_system_version": "<版本>",
    "procedure_code_system": "<字典标识>",
    "procedure_code_system_version": "<版本>"
  }
}
```

版本解析返回唯一 immutable package；指定版本不可用返回 404，多个适用修订无法消解返回 409，不静默选择最新。JSON 类型和字段错误返回 422；合法病例的业务状态返回 200。

统一结果包含 system、version、package_revision、artifact_hash、case_schema_version、group（非 grouped 时 null）、status、reason_codes、trace。status 枚举：grouped、ungrouped、excluded、invalid_input、insufficient_data、ambiguous。运行故障用 5xx，不伪装成 ungrouped。DIP 组合详情放 `details.combination`，DRG 层级放 `details.mdc/adrg`。

Trace 事件包含 sequence、rule_id、phase、outcome（matched/not_matched/unknown/skipped）、source、evidence、reason；matched 兼容字段仅 true/false/null。未知和未执行不得记录为 false。证据定位病例字段索引及源单元格。API 默认返回决策路径，explain 可返回所有已评估规则；大追踪标记截断，不静默省略。日志不默认落病例全文。

SDK 目标：`DRGGrouper.group(case)`、`DIPGrouper.group(case)` 和 `OpenCHS.group(case, payment="DIP", version="3.0")`，共享模型且返回固定包标识。

## 10. 测试与发布闸门

| 层次 | 必测内容 |
|---|---|
| Loader | 16 Sheet 全覆盖，字段/合并区域、哈希及单元格计数；编码字符串和换行保真 |
| Compiler | 每条源行有归宿；语法正反例、未知符号、集合引用、父级引用、重复/冲突排序、自然语言未覆盖项 |
| Runtime | 三值逻辑、量词、集合并交、短路、范围边界、同包同病例结果可重复 |
| DRG | 新生儿日龄/体重边界、年龄阈值、CC/MCC 排除、先期/普通冲突、默认组和无候选 |
| DIP | 联合与可选操作、先期备注、并项冲突、烧伤面积、肿瘤范围、结核耐药正反例、三类操作限制、基层隔离 |
| API | 路由一致性、缺字段/未知版本、固定包、group/explain 结果一致、并发上下文隔离 |
| 回归 | 经授权的金标准病例及官方对照；每条规则至少命中/未命中样例与边界样例 |

变形测试：次要诊断/操作顺序不应影响成员谓词，重复条目不应影响存在性匹配；涉及计数的规则必须先明确是否按唯一编码或实际操作次数计数。切换 DRG 包不得改变 DIP 结果。规则修订输出新增/删除/语义变化及病例分组差异报告。

性能基线记录规则包加载时间、常驻内存、单例 p50/p95/p99、批量吞吐量及解释开销；在固定硬件与样本集后设阈值，不预先宣称性能。

发布闸门：没有未解析规则、没有悬空引用、没有未经确认的执行语义；所有金标准通过，来源与适用范围可追溯。解析覆盖率不等于业务正确率。

## 11. 实施顺序与未决项

1. 已完成：两工作簿全量值提取、结构清单、哈希、逐行语法/引用审计、Case/IR/包/结果 Schema、结构复核及详细实现设计。覆盖 16 Sheet；尚未完成逐单元格业务解释。
2. 下一阶段：先以合成规则包实现公共三值 Runtime、PackageLoader 和扫描执行器；同步建立独立金标准来源及 SemanticProfile 机器契约。
3. 分别实现 DRG 与 DIP Compiler、业务状态机和语义决定台账，完成最小闭环；使用合成用例验证实现，但不把合成用例称为官方认证。
4. 确认下面语义、完成全部金标准和差异验证后，开放正式规则包 API 与版本发布。具体 M0—M5 验收见[实现契约](specs/grouper-implementation.md)。

待补证：原始发布渠道与版本生效范围；NL/XSRTL/XSRTZ/XB 定义及单位；空规则/占位组含义；CC 排除方向；跨 MDC 回退；DIP 编码层级匹配方式、`+`/`|` 文法、相关操作量词、空操作字段含义、候选优先级、诊断排除与先期覆盖关系、保守治疗转换范围、基层适用条件及正式 DIP 组合标识。每项必须记录来源、决定、负责审核人及验证用例。

当前交付是规则源盘点和技术设计，不是可用于实际结算的分组服务。
