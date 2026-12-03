# DIP 基础与并项表的草稿编译

`scripts/dip_table_compiler.py` 经 `compile_report()` 接入编译 CLI 和草稿审核导出。
处理“四、基础规则下的核心病种”和“二、并项规则下的核心病种”，分别输出 basic、merge
阶段候选。先期编译器保持独立；本阶段不生成辅助细分、资格排除或基层规则。

## 策略和支持范围

必须显式提供符合 `schemas/dip-table-policy.schema.json` 的策略，策略源哈希须与行来源一致。
策略仅允许 draft；源码中的所有原有语义阻断继续保留。示例配置见
`docs/rule-analysis/dip-table-policy.draft.json`：诊断使用显式字典闭包，操作精确匹配，
相关操作取 secondary_procedures，`|` 解释为 any，单独的 `+` 解释为 all。
这是待审核的研究解释，不是官方语义批准。

- C 列始终约束主要诊断；E 列始终约束主要操作，不能由相关操作中的同码代替。
- 并项 G 列作用域须显式选择 secondary_procedures 或 all_procedures。选择 all 时包含主操作，
  因而可能改变结果；不能在运行时静默切换。
- exact 保留大小写，以包内集合匹配；descendant 引用 diagnosis/procedure 的字典闭包，
  缺闭包属于配置错误，不能按编码前缀猜测。
- `A+B` 要求各项均出现；重复 A 不能代替 B。存在性条件可由已知成员证明，资料不完整且
  无法证明时返回 unknown。操作计数仍由独立谓词负责。
- 混合 `+`/`|` 默认拒绝整行；仅允许[绑定具体源行的显式研究策略](dip-mixed-study.md)
  选择括号结构，不推断全局优先级。诊断范围、双重编码和诊断 `+/*` 后缀继续拒绝整行。
- 额外有值列、错误分类或序号拒绝编译，避免新表结构被旧适配器静默消费。

## 空操作条件

默认示例策略对空 E、空 G 都选择 reject。实现提供以下显式研究选项，不能从空白自动推断：

| 策略 | 含义 |
|---|---|
| unrestricted | 此列不限制操作 |
| no_principal_procedure | 确认没有主要操作，其他操作可以存在 |
| no_procedures | 确认主次操作都没有 |
| no_related_procedures | 确认所选 related_scope 为空 |
| conservative_treatment | 仅基础空 E：依赖来源绑定的[保守治疗研究事实](dip-conservative-study.md) |

三个 no_* 选项降低为类型化 `is_empty` 谓词。存在任何对应操作即可证明 false；空列表或主操作 null
只有在 procedures_complete=true 时才能证明 true，否则为 unknown。已确认无主要操作时，
主要操作的 exact/descendant 成员判断均为 false。

## 覆盖与复现

保守示例策略的源表覆盖为：

| 表 | 源规则 | 已降低候选 | 空条件待裁定 | 混合表达式待裁定 |
|---|---:|---:|---:|---:|
| 基础 | 3,268 | 1,308 | 1,960 | 0 |
| 并项 | 1,725 | 427 | 1,275 | 23 |
| 合计 | 4,993 | 1,735 | 3,235 | 23 |

这些是行级编译计数，不是可结算病种数、可达性覆盖或临床准确率。匹配策略、字典、
候选覆盖、资格和正式组合标识尚待闭合；独立金标准为 0。

2026-09-17：新增独立的[空相关操作研究策略](dip-blank-study.md)，在显式
`related_blank=unrestricted` 假设下可增加 1,275 个并项候选，总计 3,010 个。
上表默认策略保持不变；新增候选不代表最终分组完成，143 条精确键重叠空白行中
仍有 10 条受未编译具体规则阻断。基础 1,960 条空条件继续拒绝。

进一步显式启用 `principal_blank=conservative_treatment` 时，可生成上述 1,960 条基础
空白候选，总计 4,970 个研究候选；依赖包内来源数据、草案策略和实际 provider。
默认与空相关操作策略不变，23 条混合表达式及完整业务解释仍未关闭。

```sh
python scripts/profile_dip_tables.py docs/304d49bda67940e89dd9e401b01ae672.xlsx docs/rule-analysis/audit/rows.jsonl --policy docs/rule-analysis/dip-table-policy.draft.json --ledger docs/rule-analysis/dip-table-coverage.jsonl --output docs/rule-analysis/dip-table-compile-summary.json
python scripts/compile_rules.py docs/rule-analysis/audit --dip-table-policy docs/rule-analysis/dip-table-policy.draft.json --output docs/rule-analysis/compile-report.json
```

第一条命令重新读取 XLSX，核对逐行原始值、坐标、重复和遗漏，不能只信审计行自报的哈希。
机器摘要固定工作簿、审计输入、策略、实现与逐行台账的哈希。大型台账保持本地生成。
第二条命令仍会因原有语义阻断返回退出码 2；生成报告不代表发布通过。

审核导出可使用 `build_draft_package.py ... --dip-table-policy ...`，保存策略、逐行覆盖和
源单元格映射。该导出仍是混合系统的 candidate_review_bundle，不是可直接运行的正式包。

`tests/test_dip_tables.py` 使用真实基础和并项谓词、显式合成字典，经统一包入口执行，
验证主次操作、OR/AND、大小写、缺失、空操作策略及字典绑定。未知条件和拒绝行全部保留；
没有为官方表写入候选覆盖边或升级生产状态。
