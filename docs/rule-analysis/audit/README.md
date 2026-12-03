# 逐行规则审计与编译诊断

本报告是静态语法、引用和结构审计，不是经认证的业务编译结果。每个非空源行都有记录；标题、表头、二次表头与规则分开。

共 151,411 个源行；所有规则的业务语义仍为 unverified，生产发布闸门关闭。

## Sheet 覆盖

| Sheet | 源行 | 行类别 | 语法状态 | 有错误的行 |
|---|---:|---|---|---:|
| 一、先期分组 | 23 | {'title': 2, 'header': 1, 'rule': 19, 'section_header': 1} | {'not_applicable': 4, 'parsed': 19} | 0 |
| 二、并项规则下的核心病种 | 1727 | {'title': 1, 'header': 1, 'rule': 1725} | {'not_applicable': 2, 'parsed': 1702, 'rejected': 23} | 23 |
| 三、诊断辅助细分-烧伤类病种 | 28 | {'title': 2, 'header': 1, 'rule': 25} | {'not_applicable': 3, 'parsed': 25} | 0 |
| 三、诊断辅助细分-肿瘤类病种 | 44 | {'title': 1, 'header': 1, 'rule': 42} | {'not_applicable': 2, 'parsed': 42} | 0 |
| 三、诊断辅助细分-结核类病种 | 48 | {'title': 1, 'header': 1, 'rule': 46} | {'not_applicable': 2, 'parsed': 46} | 0 |
| 附表—结核耐药诊断 | 50 | {'title': 1, 'header': 1, 'set_member': 48} | {'not_applicable': 2, 'parsed': 48} | 0 |
| 四、基础规则下的核心病种 | 3270 | {'title': 1, 'header': 1, 'rule': 3268} | {'not_applicable': 2, 'parsed': 3268} | 0 |
| 五、不纳入分组的主要诊断 | 4745 | {'title': 2, 'header': 1, 'eligibility_rule': 4742} | {'not_applicable': 3, 'parsed': 4742} | 0 |
| 五、不纳入分组的主要手术操作 | 4113 | {'title': 1, 'header': 1, 'eligibility_rule': 4111} | {'not_applicable': 2, 'parsed': 4111} | 0 |
| 六、基层病种 | 129 | {'title': 1, 'header': 1, 'rule': 127} | {'not_applicable': 2, 'parsed': 127} | 0 |
| MDC | 29 | {'title': 1, 'header': 1, 'rule': 27} | {'not_applicable': 2, 'empty': 2, 'parsed': 25} | 0 |
| ADRG | 539 | {'header': 1, 'rule': 538} | {'not_applicable': 1, 'empty': 25, 'parsed': 513} | 0 |
| DRG | 872 | {'header': 1, 'rule': 871} | {'not_applicable': 1, 'empty': 538, 'parsed': 333} | 0 |
| 集合 | 106838 | {'header': 1, 'set_member': 106837} | {'not_applicable': 1, 'structured': 106837} | 0 |
| CC | 7919 | {'header': 1, 'cc_entry': 7918} | {'not_applicable': 1, 'structured': 7918} | 0 |
| 排除表 | 21037 | {'header': 1, 'set_member': 21036} | {'not_applicable': 1, 'structured': 21036} | 0 |

## 诊断汇总

| 代码 | 次数 | 含义 | 首个来源 |
|---|---:|---|---|
| E_MIXED_PRECEDENCE | 23 | 操作 + 与 | 混用，禁止推断优先级 | 二、并项规则下的核心病种!G34 |
| S_BLANK_PROCEDURE | 3371 | 空操作条件不能默认任意操作或无操作 | 二、并项规则下的核心病种!G3 |
| S_CC_EXCLUSION | 8181 | CC/MCC 排除计算方向与条件待确认 | DRG!C18 |
| S_CODE_MATCH | 10109 | 编码精确/层级匹配及字典版本待确认 | 一、先期分组!D4 |
| S_COMBINATION | 1865 | 组合析取/合取的业务解释需审核 | 一、先期分组!F5 |
| S_COUNT | 1 | length 的去重及计数口径待确认 | ADRG!C260 |
| S_ELIGIBILITY | 8853 | 资格判定与先期覆盖关系待确认 | 五、不纳入分组的主要诊断!A4 |
| S_EMPTY_RULE | 565 | 空规则是否默认分支尚待确认 | MDC!C3 |
| S_FIELD_MAPPING | 102 | 人口学变量映射和取值口径待确认 | MDC!C4 |
| S_LIST_MEMBERSHIP | 322 | 列表成员关系的量词及合并语义待确认 | MDC!C5 |
| S_LITERAL_RULE | 1 | 源规则为数字常量，默认分支语义待确认 | ADRG!C539 |
| S_NOTE | 53 | 文字规则已保留，尚无经验证的语义适配器 | 一、先期分组!H14 |
| S_NO_EXCLUSION | 14 | 排除表的无标记已识别，免排除的业务语义待确认 | CC!C7906 |
| S_PAIRED_DIAGNOSIS | 4 | 双重诊断编码表示已识别，匹配口径待确认 | 五、不纳入分组的主要诊断!A155 |
| S_PRIMARY_CARE | 127 | 基层病种适用范围待确认 | 六、基层病种!3 |
| S_RANGE | 61 | 编码范围须按固定字典展开 | 三、诊断辅助细分-肿瘤类病种!E3 |
| S_RELATED_SCOPE | 471 | 相关操作是否含主要操作及量词待确认 | 二、并项规则下的核心病种!G44 |
| S_SENTINEL | 3 | 占位组语义待确认 | MDC!A29 |
| W_NORMALIZED | 1 | 仅语法副本清理空白/换行，原值保留 | ADRG!C452 |

## 使用与限制

- `rows.jsonl`：完整原始行、类型、字段依赖、引用、语法 AST/组件、诊断与坐标。行 ID 仅用于此源快照，不能当正式分组编码。
- `diagnostics.jsonl`：逐条诊断，E 为结构/语法错误，S 为业务语义阻断，W 为保留信息。错误计数不是病例失败数。
- 同级排序、父子关系、集合存在性、CC 排除引用均静态检查；语法 AST 是审计格式，不是生产 IR。
- DIP 混合 +/| 不猜优先级；诊断尾随 +/* 保留；先期二次表头与天龄/体重单独解析。
- 字典合法性、临床含义、所有候选重叠和官方顺序没有被此脚本证明；不能因没有 E 级错误就发布。
- 重建：`python3 scripts/inspect_workbooks.py`，然后 `python3 scripts/audit_rules.py`。
- `python3 scripts/audit_rules.py --require-production-ready` 会在发布阻断存在时返回非零；普通审计成功只表示报告生成成功。
