# DIP 混合表达式：逐行研究解释与差异病例

2026-09-17。本次推进空相关操作研究中关联 10 条空白回退的混合表达式，同时覆盖全部 23 条混合行。XLSX 仍是规则基准，默认策略继续拒绝混合表达式。

## 已核验的范围

- 23 条 XLSX 行（19 个不同表达式）均与 PDF 对应行的归一化完整文本一致；代码列 G 和名称列 H 的运算符序列也全部相同。
- PDF 表格没有补出不同的运算结构，不能仅凭文本一致批准优先级。
- 对这 23 行的相关操作精确成员组合，共枚举 4,472 个完整子集。每行都找到最小差异病例；这证明两种解释会产生不同结果，不证明其中任何一种符合正式业务语义。
- 其中 12 条混合规则关联 10 条空白回退：BX51、BX53、BX139、BX140、BX196、BX199、BX219、BX371、BX474、BX1040、BX1344、BX1345。

来源哈希、XLSX 坐标、PDF 阅读器页码、两种谓词树、最小差异病例及不完整输入观察值见 [dip-mixed-study-summary.json](../rule-analysis/dip-mixed-study-summary.json)。所有记录保持 `pending_business_review`、`approved=false`，独立金标准数为 0。

## 歧义的具体影响

BX139（XLSX 并项 G122，PDF 阅读器第 8 页）的相关操作表达式为：

```text
32.2001+40.5905|40.5906
```

固定主要诊断和主要操作满足该行后：

| 研究解释 | 括号含义 | 仅有 40.5906、操作资料完整 | 仅有 40.5906、操作资料不完整 |
|---|---|---|---|
| and_first | (32.2001 AND 40.5905) OR 40.5906 | true | true |
| or_first | 32.2001 AND (40.5905 OR 40.5906) | false | unknown |

用真实源行 BX139/BX143 构造局部研究包，并显式声明 BX139 覆盖 BX143：完整病例在两种解释下分别选择 BX139 与 BX143；资料不完整时，or_first 解释阻断回退，返回 insufficient_data。两种解释都在已知具备 32.2001 和 40.5906 时命中 BX139。

这个包只用于测试该局部关系，不能代表包含 BX140 等其他规则的完整分组结果。测试字典仅含合成的自身成员闭包，不是正式 ICD 字典。

其他需要审核的最小差异例：

| 源序号 | PDF 阅读器页 | 单独出现的相关操作 | 需要审核的区别 |
|---|---:|---|---|
| BX51/BX53 | 5 | 40.5900x011 | 是否仍须满足 25.5905 |
| BX196 | 9 | 65.6100 | 是否仍须满足 40.5910 |
| BX199 | 10 | 65.6300 | 是否仍须满足 40.5912 |
| BX219 | 10 | 56.5102 | 是否仍须满足 40.5912 |
| BX371 | 16 | 65.6300 | 是否仍须满足 54.5100x009 |
| BX474 | 20 | 14.2402 | 是否仍须满足加号右侧任一操作 |
| BX1040 | 38 | 51.2300 | 是否仍须满足加号右侧任一操作 |
| BX1344/BX1345 | 50 | 54.5100x009 | 是否仍须满足 65.6300／66.5102 |

## 显式、逐行、来源绑定的研究能力

`dip-table-policy.schema.json` 新增可选 `mixed_expression_policies`。全局 `mixed_precedence` 仍只能为 `reject`，不能设全局默认优先级。每个显式条目必须绑定：

- 完整源规则 ID；只作用于该并项行的 G 列。
- 原始整行规范 JSON 的 SHA-256，包括诊断、主要操作、相关操作及名称原文。
- `and_first` 或 `or_first`，以及 `status=draft` 和研究证据说明。

未列入策略的行仍拒绝；来源工作簿哈希或整行哈希不符、非混合行、非法操作数、非 G 列或非草案状态均拒绝。解析保留原始操作码及顺序，仅改变括号结构；不支持自定义代码、范围、函数或隐式执行。表达式限制为 8 KiB、64 个操作数，每份策略最多 100 个条目。

`lower_table()`、`compile_report()` 和审核导出均可消费该显式策略；每个降低后的子谓词仍映射到原 G 单元格，解释配置随策略参与包哈希，原语义审核记录保持 pending。研究比较器不会选择、批准或发布其中一种解释。

包加载新增 DIP 表策略 Schema 与 manifest 来源绑定校验；生产模式拒绝携带草案 `dip-table-policy.json` 的包，即使其 manifest/profile 被标为 verified。此门禁不证明删掉附件后的 IR 来源，也不是签名或审核身份认证；正式来源完整性与审批发布仍未完成。

## 验证与复现

测试覆盖默认拒绝、逐行策略不外溢、源内容变化、非草案策略、资源限额、真实编译报告和审核导出、包入口的分组差异及 unknown 阻断，以及伪造 verified 标志仍被草案策略门禁拒绝。

本次相关回归结果：86 项测试、188 个子测试通过；有两条既有的 jsonschema RefResolver 弃用警告。未将相关回归报告为全仓库测试通过。

```sh
python -m pytest -q tests/test_dip_mixed_study.py tests/test_dip_blank_study.py tests/test_dip_tables.py tests/test_dip_engine.py tests/test_execution_boundary.py tests/test_schemas.py tests/test_dip_source_isolation.py
```

PDF 对照命令需额外可导入 `pypdf`（本次使用 6.19.0，临时安装于 `/tmp/openchs-pdf-review-deps`），常规编译和运行时不依赖该库：

```sh
PYTHONPATH=/tmp/openchs-pdf-review-deps python scripts/profile_dip_mixed_study.py docs/304d49bda67940e89dd9e401b01ae672.xlsx docs/rule-analysis/audit/rows.jsonl --policy docs/rule-analysis/dip-related-blank-policy.draft.json --pdf 'docs/DIP3.0分组方案更新 2.pdf' --output docs/rule-analysis/dip-mixed-study-summary.json
```

比较器重核全部核心 XLSX 行。PDF 使用同一字节快照计算哈希和提取，页码来自页树；限制文件 8 MiB、页数 400、提取文本 4 MiB、研究行 100、每行真值表 12 个不同操作码。PDF 解析及研究枚举在调用方进程内，未提供完整进程 CPU／内存隔离；不能视为生产上传接口。

## 当前仍未关闭

本次完成了混合表达式的显式研究转换、来源绑定、差异见证和局部执行验证。**23 条表达式的正式优先级仍未裁定，原空白研究默认结果仍是 3,010 个候选；关联的 10 条回退不算完成。**基础 1,960 条空主要操作、保守治疗三类动作、跨阶段覆盖及独立病例审核也继续保留。
