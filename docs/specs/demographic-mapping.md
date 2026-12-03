# DRG 人口学条件编译

`demographic_mapping.py` 校验显式配置，`compile_rules.py --demographic-mapping` 消费它，`drg_compiler.py` 输出数值/性别条件及其逻辑组合的真实候选 IR。未提供配置时，含此类表达式的整条规则仍不转换；不会仅编译其中能理解的子表达式。

配置为 JSON 对象，包含 source_sha256、status=draft、bindings。每个绑定目前支持：

| 源符号 | 目标字段 | 配置要求 |
|---|---|---|
| NL | age | unit=completed_years，显式 reference_point |
| XSRTL | age_days | unit=days，显式 reference_point |
| XSRTZ | birth_weight | unit=grams，reference_point=birth |
| XB | sex | values 为源整数代码字符串到 male/female/other 的映射 |

数值支持 =、==、!=、<、<=、>、>=；常量写左边时反转比较方向。性别只支持相等/不等，未知代码和有序比较拒绝。sex=unknown 与缺失值在运行时均传播为 unknown，不会因“不等于 male”而默认满足条件。

2026-09-16：共享 IR 的比较谓词按字段类型约束常量，包加载 Schema 与直接运行时
均检查。age/age_days/birth_weight 使用数值常量，拒绝布尔值、字符串和非有限浮点；
drg.cc/drg.mcc 只允许布尔相等；sex 只允许 male/female/other 相等，标量诊断/操作
只允许完整编码字符串相等。列表字段不能使用标量比较，大小比较只适用于数值字段。
运行时同时检查非空病例值，避免 Python 的 True==1 导致类型混用。not 包装不会
隐藏错误配置；缺失字段以及病例 sex=unknown 仍返回 unknown。数值阈值可为小数，
此类型校验不自动批准阈值、单位、参考时点或任何正式业务解释。

每条使用映射的候选输出 demographic_bindings 和完整配置的 demographic_mapping_sha256。源哈希不一致、单位错误、缺字段、不支持的映射状态均拒绝；配置只支持草案审核，不能用 approved 字符串替代证据。新增配置不自动消除原 S_FIELD_MAPPING 诊断。

reference_point 是审核契约，当前病例 Schema 未携带对应日期证据，所以此编译器不会声称已经核验其参考时点。候选保留 demographic_mapping_review 和 case_reference_point_validation 要求；生效规则包与病例参考时点的加载绑定仍待实现。未经绑定的 IR 不应注册为正式包。

2026-09-16 补齐包加载边界：DRG 规则引用 age、age_days、birth_weight 或 sex 时，
必须提供 `demographic-mapping.json`，研究模式也不豁免。加载器遍历嵌套谓词，检查
字段覆盖、配置结构和状态；映射源哈希必须在 manifest 中声明，并与每条相关规则
的源哈希一致。当前单文件格式只支持一个来源；跨来源映射不能静默合并。DIP 包
不能携带此 DRG 专用映射文件。

映射文件参与 artifact_hash，`mdce.py build` 将实际编译使用的配置写入包。缺少
映射的旧人口学研究包须重新构建，历史路径/对照报告仍只适用于其原包哈希。
目前映射只允许 draft，生产入口拒绝使用，即使 manifest 发布标志已设为 verified。

此检查保证配置存在、字段覆盖及来源一致，不证明 IR 与原表达式逐项等价，也不
证明病例年龄采用了所声明的入院/出院参考时点；这些仍需要编译溯源、日期证据与
业务审核。包入口回归 `tests/test_demographic_package.py` 覆盖年龄 69/70、日龄
28/29、体重 999/1000，以及缺失/null/sex=unknown 阻断默认分支和真实零值处理。

`tests/test_demographic_mapping.py` 使用显式标注的测试配置验证阈值、倒置比较、性别 unknown、源绑定、配置变更哈希以及正式 MDC!C4 源表达式。出生体重字段的比较机制已验证，但正式 ADRG 中含诊断列表集合量词的完整表达式仍不能仅凭本映射转换。测试不是人口学定义的官方认证。
