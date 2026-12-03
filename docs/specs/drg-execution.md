# DRG 显式层级执行

`scripts/drg_engine.py` 实现 MDC → ADRG → DRG 控制流；仅 DRG 终末节点可进入结果 group。它接受已编译的 IR，不读取 Excel 空白并自动推断业务语义。

包内 `drg-execution-plan.json` 参与现有 artifact_hash。机器结构由 `schemas/drg-execution-plan.schema.json` 约束。下面是合成策略示例：

```json
{
  "selection": "ordered_first_match",
  "no_adrg_match": "stop",
  "default_drg_rule_ids": ["synthetic-default-rule"]
}
```

调用者须明确选择按源 priority 的 first-match 行为；默认子组须显式列出 rule ID，谓词为 literal true，且是对应 ADRG 中排序最后的子组。未声明的 literal-true DRG、重复同层目标/规则 ID/同父排序、悬空父节点和其他引擎规则均拒绝。默认策略本身仍需真实业务依据，Schema 合法不证明该策略适用于正式文件。

规则按父节点隔离。高优先级 unknown 返回 insufficient_data，不进入后续兄弟分支或默认组。MDC 已命中但没有 ADRG 命中时，仅在 no_adrg_match=continue_mdc 下继续下一个 MDC；stop 返回 NO_ADRG_MATCH。ADRG unknown 不能触发回退。已选择 ADRG 后没有 DRG 命中返回 NO_DRG_MATCH，不擅自跨层回退。

trace 先记录实际执行路径，之后按层级和排序附上未执行规则，标记 skipped/matched=null。默认组入选前的未命中事件保留；details.mdc/adrg 表示本次选择的层级。重复执行应产生相同决策和 trace。尚未实现每个阳性集合匹配的完整证据明细。

`group_package()` 对 DRG 强制使用此执行器；缺执行计划时报错，不能继续通过平面 group_rules 把 ADRG 当病组。load_package 仍允许只读检查没有计划的草案，但不能执行它。DIP 已接入[显式候选覆盖执行器](dip-execution.md)，支持无条件覆盖，尚未完成全部业务阶段。

加载有计划的 DRG 包时，`prepare_drg` 校验并保存私有快照，批量调用复用该计划。
直接 `group_drg` 保留逐次校验；两条入口共享同一控制流。返回 trace 不暴露快照
可变对象，准备后的执行器不受原始规则/计划修改影响。

验证范围：合成层级规则的条件终末组/默认组、unknown 阻断、显式跨 MDC 回退、父引用/排序检查、结果 Schema、包入口执行与缺计划拒绝。见 `tests/test_drg_engine.py` 和 `tests/test_schemas.py`。现有 473 条正式 DRG 候选尚不构成完整层级包：空入口/默认分支、人口学语义、CC/MCC 事实计算及独立金标准仍未完成。本轮没有为正式包签发执行计划，后续 CC/MCC 接入及机制测试见 [CC/MCC 契约](cc-mcc.md)；正式策略仍未自动启用。

上述 473 条是早期编译子集。后续全源研究构建已达 1,385 条规则，并完成
[513 ADRG/846 终末实际命中](../rule-analysis/drg-path-coverage.md)。研究假设与生产
语义批准仍严格区分，不以该覆盖结果签发正式包。

终末空规则可通过[显式空规则策略](empty-rule-policy.md)生成审核候选。新计划字段 `default_predecessor_rule_ids` 将默认组 ID 映射到按源排序的前序兄弟 ID 列表；提供时必须覆盖全部默认项，并与实际 IR 一致。缺失或重排前序规则会在执行前被拒绝。该字段兼容旧合成计划，尚不能替代生产包完整来源校验。

## 非成功终末的显式状态

可选 `terminal_outcomes` 将 DRG **规则 ID** 映射到 `{status, reason_code}`，status 只允许 ambiguous 或 ungrouped。它用于表达规则已命中但不应报告普通成功分组的终末，例如经过审核的歧义/未入组标识；不能通过目标名称或后缀自动推断。

该映射必须指向当前计划中存在的 DRG 层规则，不能指向 MDC/ADRG。规则真正 matched 后才应用；unknown 保持 insufficient_data。结果 group=null、candidates=[]，原终末目标存于 details.terminal_target，保留命中 trace 和层级。未声明映射的终末维持 grouped；正式包仍需要完整的终末分类审核。

计划文件原已纳入 artifact_hash，因此修改该映射也改变包哈希。此机制来自 [OpenDRG 对照分析](../rule-analysis/opendrg-implementation-analysis.md)，仅用合成计划验证，未为正式规则包自动配置任何状态。
