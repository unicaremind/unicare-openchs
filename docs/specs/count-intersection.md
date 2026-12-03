# DRG 交集计数编译及区间执行

`compile_rules.py --count-policy` 支持显式草案计数配置，包含 source_sha256、status=draft、count_mode=unique_codes 或 occurrences。未提供配置时，正式 `ADRG!C260` 的 length 条件保持不转换。配置哈希及内容保留在候选中，原 S_COUNT 阻塞不自动消除。

当前支持命名操作集合与 `{ZYSS, QTSS}` 的交集计数，比较非负整数阈值；支持左右交换、比较方向反转和 !=。其他字段、任意嵌套交集、非整数阈值或悬空集合拒绝整条转换。正式 IC2 的另一条件 `ZYSS in OP_IC2` 保留，不能因其他操作数量足够而忽略主要操作要求。

运行时 `count_intersection` 接受明确的编码列表及完整性标记：

- unique_codes 对已知匹配编码去重；不完整时上界为目标集合的不同编码总数。
- occurrences 按输入记录次数计数；不完整时上界无穷，空目标集合除外。
- 完整资料的上下界均为实际计数；空目标集合上下界均为 0。
- 比较在所有可能计数上成立才 true，全部不成立才 false，其他情况为 unknown。

例如已知两次匹配、不完整资料：>=2 为 true，occurrences 模式 ==2 为 unknown；已知三次匹配时 ==2 为 false。集合缺失属于配置错误，不返回业务未匹配。

occurrences 仅表示输入记录出现次数，尚未证明重复编码等价于独立手术次数。正式计数口径、时间和事件去重依据仍须验证；本轮未批准任何一种模式用于正式结算。

结合测试人口学、列表策略及 unique_codes 配置，可转换 DRG 741 条和 DIP 19 条候选；相比前一轮新增 IC2 一条。无配置默认编译仍为 DRG 599 条。测试见 `tests/test_count_intersection.py`：正式条件转换、主操作要求、重复编码差异、缺失资料、所有有限计数区间与五种比较的交叉验证、无穷上界、空集合、缺集合和反向比较。
