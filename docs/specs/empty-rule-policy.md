# 空规则的显式终末默认配置

`compile_rules.py --empty-rule-policy` 接受源文件哈希绑定的草案配置。没有配置时，空规则仍不生成 IR。以下仅为机制测试配置，不能作为正式业务确认：

```json
{
  "source_sha256": "aae8c10f7a5bb5317898c5ef763b7beeec1d7f863da286269d4dc4dd186e2e1f",
  "status": "draft",
  "default_drg_rule_ids": ["DRG:DRG:3", "DRG:DRG:20"]
}
```

这两行分别对应 AA19、BB25。编译器逐项验证源哈希、行 ID、DRG 终末层、空 C 单元格、父节点和同父排序。只接受没有其他 error/semantic_blocker 的空规则；占位组、MDC/ADRG 空入口、常量 1 和非空条件不在此策略范围内。源兄弟排序必须有效且唯一，默认项必须排在所有源兄弟最后。

默认项的每个前序兄弟必须已编译并保留源哈希、目标、父节点与排序；缺少任何一个时，该默认项不生成，并写入 `default_rejections`，列出缺失 ID。此检查避免把不支持或漏编的条件当作 false。单子组允许空前序列表，但父层级是否完整仍由执行计划校验。

输出候选保留空 C 单元格坐标、策略内容及哈希、按源排序的 `default_predecessor_rule_ids`。报告顶层同时提供 `default_drg_rule_ids` 和 `default_predecessor_rule_ids`，应将两者一起复制到显式 DRG 执行计划；还需独立配置 `selection` 与 `no_adrg_match`。这些字段不是完整执行计划，也不补齐未编译的 MDC/ADRG。

执行器在提供前序清单时要求其覆盖所有默认项，且与实际兄弟规则及排序一致；删掉前序规则后不能直接执行。旧合成计划可省略该字段，因此这仍不是强制的生产包来源完整性证明。实际路径按 first-match 执行：前序 true 选中前序组，全部 false 才进入默认组，任何更高优先级 unknown 都返回 insufficient_data，默认项 trace 为 skipped。

配置只支持 draft，不清除源审计的 S_EMPTY_RULE，不修改 semantic-decisions，不代表业务批准。正式策略绑定、MDC/ADRG 空入口、常量与占位节点的独立处理、真实分组金标准仍待完成。测试见 `tests/test_empty_rule_policy.py`。
