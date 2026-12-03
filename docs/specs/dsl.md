# DSL 与 Compiler 契约 0.1

本规格定义 OpenCHS 的工程契约，不将源工作簿中未解释的业务语义当作事实。审计脚本已实现 DRG 源语法解析、基础类型检查、DIP 组件识别；生产 IR 的编译和执行尚未实现。

## 源语法与生产 IR 分离

DRG 源语法（`scripts/rule_syntax.py`）：

```ebnf
rule        = "0" | "1" | disjunction ;
disjunction = conjunction, { "or", conjunction } ;
conjunction = predicate, { "and", predicate } ;
predicate   = "not", predicate | "(", disjunction, ")" | value, comparator, value ;
comparator  = "in" | "not in" | "=" | "==" | "!=" | "<" | "<=" | ">" | ">=" ;
value       = atom, { "∩", atom } ;
atom        = symbol | number | "{", value, { ",", value }, "}" | "length(", value, ")" ;
```

逻辑关键字不区分大小写，符号名保持大小写。`and` 优先于 `or`，括号显式控制结合；比较不允许链式书写。单独 0/1 只记录为源常量，必须确认分支含义后才能转换成生产 literal。实际源存在 `ADRG!C539=1`。

词法只清理语法副本中的空白与 `_x000D_`，保留 raw。未知字符、函数、剩余 token 均拒绝。不得使用 eval/exec，解析 AST 也不能直接获得代码执行能力。

DIP 按诊断/操作字段使用不同方言：

- 单诊断允许尾随 `+`/`*`；`M47.000+G99.2*` 识别为 paired_diagnosis，不能解释成两个操作的交集。
- `|` 识别 alternatives，操作 `+` 识别 conjunction；混用 `+` 与 `|` 的 23 处表达式拒绝确定 AST，输出 E_MIXED_PRECEDENCE。文法不可自行选择数学或编程语言优先级。
- `A15-A16` 等只记录 range 上下界。固定版本编码字典负责层级展开，不能按词典序扩展。
- `所有诊断`、空操作、天龄、体重各有组件类型。空操作为 blank，不等于 true。
- 自然语言原文逐行保留；当前仅抽取字段范围及操作限制类别，没有通用自然语言规则编译器。

## 生产 IR

唯一机器结构以 [rule-ir.schema.json](../../schemas/rule-ir.schema.json) 为准。技术设计早期的候选示例已由此契约替代。审计 AST 的 `symbol/collection/source_note` 不能作为生产 IR。

| 操作符 | 输入类型 | 输出及规则 |
|---|---|---|
| literal | boolean | 明确真/假；来源空白不能隐式转换 |
| all / any / not | 谓词 | Kleene 三值逻辑 |
| eq | 同类型标量 | 比较前类型检查；不做数字字符串转换 |
| lt/lte/gt/gte | 数字字段 + 数字常量 | 缺字段为 unknown |
| in_set | 标量编码 + 同类型集合 | 精确成员判断 |
| any_in_set | 编码列表 + 同类型集合 | 已知任一命中为 true；未命中且列表不完整为 unknown |
| all_codes_present | 编码列表 + 非空去重编码列表 | 已知全部存在为 true；缺项且列表不完整为 unknown |
| code_descendant_of | 编码/编码视图 + 固定字典节点 | 标量判断节点自身或后代，列表采用存在量词；字典不存在阻止编译 |
| count_intersection | 编码列表 + 集合 + count_mode | 明确 unique_codes/occurrences；资料不完整且不能证明比较结果时 unknown |

JSON Schema 检查结构；Compiler 还必须检查字段类型、引擎命名空间、集合类型、语义 profile 与代码字典。Schema 合法不代表 IR 可执行。DRG CC/MCC 是病例派生事实，不能由客户端直接提供或伪装成全局集合。

本操作符定义的是目标 IR 语义，源字段应采用精确还是层级匹配仍需业务审核。计数区间、完整性传播、动作绑定和制品规范见[分组器实现契约](grouper-implementation.md)。

## 三值逻辑与决策

| A | B | all(A,B) | any(A,B) |
|---|---|---|---|
| true | unknown | unknown | true |
| false | unknown | false | unknown |
| unknown | unknown | unknown | unknown |

not(unknown)=unknown。skipped 是追踪状态，不是谓词值。较高优先级规则 unknown 时不能放行低优先级结果；未配置优先级不是病例资料缺失，应阻止生产包加载。

## Compiler 校验顺序

1. 核对源哈希、Sheet 和分段表头；每个非空源行必须有审计记录。
2. 解析表格/文本方言；不确定规则收集诊断而不生成生产动作。
3. 绑定字段、字典、集合、父子组及排除关系，检查重复标识和排序。
4. 检查动作所处阶段、业务优先级图、回退策略与依赖闭环。
5. 对全部源行进行 coverage reconciliation；说明须有处理决定，不得无声丢弃。
6. 运行金标准与修订差异检查，再生成不可变包。

诊断格式：record_id、workbook SHA-256、Sheet、row/cell、code、severity、detail。E 表示结构/语法错误；S 表示语义尚未确认；W 保留修正或重复证据。详见 [当前报告](../rule-analysis/audit/README.md)。
