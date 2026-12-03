# DRG 列表成员条件：显式草案策略

`compile_rules.py --list-policy` 接受一个源哈希绑定的 JSON 配置，必须具备 source_sha256、status=draft、list_quantifier=any、field_collection=union、set_collection=union。这里只实现该解释的编译机制，不认定它已获正式业务审核批准。未提供配置时，列表规则保持原先阻塞状态。

转换规则：

- QTZD/QTSS 对命名集合的成员关系转换为 any_in_set。
- `{ZYZD, QTZD}` / `{ZYSS, QTSS}` 转换为 all_diagnoses / all_procedures；使用病例 adapter 保留的完整性。
- 对右侧 `{集合A, 集合B}` 的匹配转换为两个集合谓词的 any，保留各集合成员和来源，避免合并后丢失出处。
- not in 包装为 not(成员谓词)，因此未知资料不能被解释为“不包含”。

已知部分中任一阳性可证明存在；完整列表无匹配为 false；不完整且无匹配为 unknown。策略不授权把列表“任一”改成“所有”，也不允许把诊断和操作混合。CC/MCC 保持独立病例事实提供器，不能作为普通全局集合被加入右侧集合列表。

2026-09-16：共享 IR 与运行时新增成员谓词字段形状约束，适用于 DRG/DIP。
in_set 只接受 principal_diagnosis/principal_procedure；any_in_set 和
all_codes_present 只接受 secondary_diagnoses/all_diagnoses/secondary_procedures/all_procedures。
年龄、日龄、体重、性别和 CC/MCC 事实不能用于这些编码成员谓词。错误组合属于
规则配置错误，在 Schema 或运行时抛错，不以 unknown 或阴性结果代替；not 也不能
将错误反转成命中。合法匹配仍按完整编码比较，P.long 不匹配 P，部分列表无阳性
仍保留 unknown。该检查不证明命名集合的诊断/操作来源类型，后者仍依赖编译来源
校验；不补齐业务策略审批。

交集、length、缺失集合、不兼容类型、不受支持的字段组合和无配置规则继续拒绝整条编译；不输出部分条件。每条使用策略的候选保留 list_policy 及其 SHA-256，并新增 list_membership_policy_review 要求。

使用现有测试人口学配置与此草案列表策略，全量审计可转换 DRG 740 条、DIP 19 条候选，其中 58 条使用列表策略；默认无配置编译仍为 DRG 599 条。该差异是测试解释下的可转换数量，不是新增正式病组或已获认证的覆盖率。

验证见 `tests/test_list_membership.py`：主次集合阳性、未知阴性、集合并集择一、源哈希/类型拒绝、正式 MDCZ 和 RN4 条件的完整 IR 转换。正式策略到生产包的绑定和独立金标准尚未完成；现有审核输出不能直接注册为生产包。
