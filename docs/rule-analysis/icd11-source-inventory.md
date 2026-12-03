# ICD-11 中文版正式来源编码目录

项目所有者在本次会话明确确认此工作簿为正式来源。该确认绑定文件 SHA-256，
来源状态现为 `official_source_owner_confirmed`，不再要求重新证明来源是否正式。

文件：`<data-dir>/国际疾病分类第十一次修订本（ICD-11）中文版.xlsx`

- SHA-256：`a085793294b8c321c069d3767b24e85b70d4374c1892c22ed92a5c9e27e274a8`
- 大小：1,011,902 bytes；工作表：`ICD-11 MMS 简明编码列表`
- 表头后 32,197 行；非空编码／标记 31,705；标记为有效码的条目 27,502；重复编码 0。
- 章节 28 行，层级标记 749 行，普通编码 30,928 行。此前仅计 L1/L2 得到的 571 条层级标记、31,106 条普通编码已更正；L3 等标记也须单独分类。
- 其余 4,695 行包含章节、类目及空白说明行，不能统称为无效疾病编码。

## 可复现导入

```sh
python scripts/import_icd11_xlsx.py \
  '<data-dir>/国际疾病分类第十一次修订本（ICD-11）中文版.xlsx' \
  /tmp/openchs-icd11/catalog.json
```

目录保留全部数据行的原值、中文名称、有效码标志、类型及 A:C 源坐标。
字节快照同时用于解析和哈希，沿用 XLSX 解压/XML 预算，拒绝公式、重复编码、
异常有效码标志；输出受 32 MiB 限制并原子替换。直接调用仍无独立进程 CPU/耗时限额。
只有与已确认哈希一致的文件才带 `official_source_owner_confirmed=true`。

目录使用内容哈希作为内部快照标识，不将文件编辑日期冒充官方版次。
官方版次、适用日期、哈希和项目方确认的再分发范围已记录在 [source-release-metadata.json](source-release-metadata.json)；代码许可证见仓库根目录 `LICENSE`。
本轮真实文件重复转换一致；相关回归 24 项测试、86 个子测试通过。

## 层级审核包

已从正式目录生成 30,901 条候选父边审核记录：12,740 条点号基码候选、505 条层级
标记嵌套候选、17,656 条有序标记作用域候选。每条记录都保留子节点源坐标和候选依据，
状态固定为 `pending_business_review`；审核包的 `executable=false`，不能直接交给闭包
编译器。完整边清单按需由以下命令生成到临时目录：

```sh
python scripts/review_icd11_hierarchy.py \
  /tmp/openchs-icd11/catalog.json \
  /tmp/openchs-icd11/hierarchy-review.json \
  /tmp/openchs-icd11/hierarchy-edges.jsonl
```

候选关系是审核工作量的结构化入口，不是对 ICD-11 层级语义的批准；正式闭包仍需逐项
确认来源依据后，才能转换为 `dictionary-source.json` 的显式 `parents`。

对候选图做了结构审计：30,901 条边覆盖 18,405 个节点，图无环，12,740 个节点有两个
候选父节点，最大父节点数为 2。无环只说明候选关系在结构上可排序，不说明多父关系或
任何候选边的业务语义正确。审计命令为：

```sh
python scripts/audit_icd11_hierarchy.py \
  /tmp/openchs-icd11/catalog.json \
  /tmp/openchs-icd11/hierarchy-edges.jsonl \
  /tmp/openchs-icd11/hierarchy-structure-audit.json
```

## 层级与规则包边界

该产物是 `icd11_code_catalog`，保留有效码与名称，不输出父边或闭包，也不作为
`dictionary-source.json` 交给现有闭包编译器。正式来源确认不等于批准通过前缀、
行序或位置推导父子关系。初次试跑产生的前缀推断产物已标记作废，仅修正后的
`catalog.json` 可使用。

ICD-11 作为独立诊断体系保存，不自动替换现有 DRG/DIP 包的代码体系与版本，
也不提供手术字典或跨体系映射。后续需要显式层级依据、适用版本和规则包兼容性审核。
`production_ready=false` 继续表示规则包生产链尚未闭合，不否认本文件的正式来源身份。

机器摘要见 [icd11-source-inventory.json](icd11-source-inventory.json)。
所有 12,740 个多父节点都属于同一种候选冲突：`dotted_base_candidate` 与
`ordered_marker_scope` 同时指向该编码。没有发现第三种父边组合；这只是候选生成规则
的一致性结果，不代表 ICD-11 规定这两类关系都应保留。

按作用域标记分批时，L1 有 5,755 条、L2 有 5,143 条、L3 有 1,689 条、L4 有 74 条、
L5 有 79 条；全部冲突子编码都是两段点号深度。建议先审核 L1/L2 批次，再处理较少的
L3–L5 批次，但该顺序只是工作安排，不是语义优先级。

L1/L2 已进一步划分为 571 个批次，最多每批 500 条，共覆盖 14,855 条候选边。批次
只记录稳定的父标记、子编码、偏移量和待审核状态，不复制为可执行父边。生成命令：

```sh
python scripts/partition_icd11_review.py \
  /tmp/openchs-icd11/hierarchy-edges.jsonl \
  /tmp/openchs-icd11/l1-l2-review-batches.json
```

审核决定遵守 `schemas/icd11-hierarchy-decision.schema.json`。`approved`、`rejected` 和
`needs_evidence` 必须提供审核人、证据和理由，并且绑定原始工作簿 SHA-256；缺失、重复、
未知父边或哈希不一致会被拒绝。决定校验工具只生成审核报告，不改变规则包或生产闸门：

```sh
python scripts/validate_icd11_decisions.py \
  /tmp/openchs-icd11/hierarchy-edges.jsonl decisions.jsonl \
  a085793294b8c321c069d3767b24e85b70d4374c1892c22ed92a5c9e27e274a8
```

可用 `scripts/init_icd11_decisions.py` 为全部 30,901 条候选边生成初始模板；当前真实
目录会生成 30,901 条 `pending` 记录。点号基码候选会复用同一子编码的层级标记批次，
避免出现无法分派到 L1–L5 审核批次的决定记录。默认 500 条分批规则下，全部 L1–L5
候选共生成 751 个决定批次；校验器会拒绝批次编号与稳定排序不一致的记录。

项目所有者确认上述政策后，已将候选边物化为显式字典来源并通过闭包编译：31,677 个
节点、30,901 条父边、77,009 个闭包成员关系。输出版本固定为
`snapshot:a085793294b8c321c069d3767b24e85b70d4374c1892c22ed92a5c9e27e274a8`，
`dictionaries.json` SHA-256 为
`20864718493e6be9a83410752a7435a3e9c54bd1906a7e9195666f89cc00ed06`。这是项目所有者
确认政策下的研究/候选制品，不等同于生产批准；许可文本、官方版次和 DRG/DIP 兼容性
仍需独立闭合。

## 政策批准的内容绑定

构建器现在从仓库 `approval-record.json` 读取唯一匹配的 ICD-11 政策确认，核对工作簿
SHA-256、完整目录规范 JSON 哈希、完整候选边列表规范 JSON 哈希。后两项使用
`artifact_hash.canonical_json` 序列化；数组顺序也参与哈希。不能仅填写原文件哈希便
沿用批准，修改目录内容、边、依据或坐标都会在输出前失败。批准记录缺失或重复也拒绝。

这些绑定是既有政策确认的工程约束，不是数字签名或外部身份认证；批准文件本身仍由
仓库变更治理保护。本次由真实 XLSX 重新生成目录和候选边，公开 CLI 构建及闭包编译
得到相同的字典哈希和 31,677/30,901/77,009 计数；删除一条候选边后 CLI 拒绝且保留
旧输出。相关回归 15 项测试、26 个子测试通过，未改变已确认政策或生产闸门。

## 已批准目录的精确查询

`scripts/query_icd11_catalog.py` 是离线目录消费入口。先验证批准记录中的完整目录内容
哈希，再核对调用方声明的 `ICD-11-MMS-CN` 和完整 `snapshot:` 版本。输入 JSON 使用
32 MiB 字节预算及已有严格 JSON 结构预算，拒绝符号链接、重复键；每次最多 1,000 个
长度不超过 128 的查询字符串。查询不改大小写、不去除空白、不拆后协调表达式。

```sh
python scripts/query_icd11_catalog.py \
  /tmp/openchs-icd11/catalog.json 1A00 1A03 '第1章' '1A00&XN62R' \
  --code-system ICD-11-MMS-CN \
  --version snapshot:a085793294b8c321c069d3767b24e85b70d4374c1892c22ed92a5c9e27e274a8
```

结果区分 `valid_code`（本表有效码）、`non_coding_node`（本表非直接编码节点）和
`not_in_catalog`（本表未收录）；命中时保留中文名、条目类型和源坐标。真实目录中
`1A00` 为有效码，`1A03` 与“第1章”为非直接编码节点，`1A00&XN62R` 未收录。
“未收录”不等于 ICD-11 全体系中的无效表达式，也不触发分组或诊疗决定。

现有闭包制品没有名称或有效码标志，且排除了 28 个章节节点；查询入口使用保留完整
记录的目录，所以章节仍可查。此增量未改变闭包节点数、父边或现有 DRG/DIP 病例入口，
不能宣称运行时已强制排除所有非有效码。相关回归 18 项测试、37 个子测试通过。

后续增量（2026-09-18）：已接入声明 `ICD-11-MMS-CN` 的研究包共用病例入口，必须
提供包内 `icd11-catalog.json` 并匹配批准目录及 snapshot 版本。主次诊断中非有效类目、
章节及本目录未收录字符串会在规则执行前拒绝。批处理固定目录快照并隔离无效病例；
完整真实目录已通过包加载预算及合成 DIP 规则调用。此项取代上段“尚未接入”限制，
不改变既有闭包或业务规则，详细契约见 [字典绑定](../specs/dictionary-closures.md)。
