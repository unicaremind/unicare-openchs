# CC/MCC 事实提供器

`scripts/cc_mcc.py` 分开实现源表提取与病例计算。提取不决定业务策略：正式源表输出 7,918 条 CC/MCC 记录、148 个排除集合、21,036 条排除成员；14 条“无”保留为 exclusion=null，原文及坐标仍在 source 中。数据绑定同一工作簿 SHA-256。

`drg_compiler.py` 将终末规则中的 `QTZD in MCC/CC` 转成 `eq(drg.mcc/cc, true)`；not in 对应 not。它不是全局 MCC 集合匹配。IR 标记依赖 drg.cc_mcc 提供器和 cc_mcc_policy_review；审计阻塞不自动消除。含其他未支持表达式的整条规则仍拒绝部分编译。

## 显式策略

可执行包必须同时包含 `cc-mcc-data.json` 与 `cc-mcc-policy.json`，两者参与 artifact_hash。数据源哈希必须属于 manifest.source_sha256，Profile 必须声明 drg.cc_mcc。策略必须声明 status=draft 和 source_sha256，且策略与数据源哈希一致。当前没有已实现的策略审批机制，verified 值被 Schema 拒绝；生产入口拒绝含草案 CC/MCC 策略的包，即使 manifest 的发布标志为 verified。没有 CC/MCC 依赖或配置的包不受此项门禁影响。缺数据、缺策略、悬空排除集合、错误类别或源哈希不一致时报错。

下面只是机制测试策略，不是正式业务审核结论：

```json
{
  "status": "draft",
  "source_sha256": "0000000000000000000000000000000000000000000000000000000000000000",
  "exclusion_subject": "principal_diagnosis",
  "principal_duplicate": "exclude",
  "no_exclusion": "retain",
  "matching": "exact"
}
```

当前只实现“主要诊断是否属于该次要诊断的排除集合”这一显式选择；主要诊断重复可选 exclude/allow，“无”可选 retain。未支持的策略值会被 Schema 拒绝。正式包采用什么策略仍须绑定具体业务证据；草案导出只生成数据文件，不替正式包选择策略。

2026-09-16：研究构建器已显式写入策略状态和实际源哈希。旧策略缺少这两个字段
时拒绝加载，须按实际来源重建包和 artifact_hash；历史研究对照不能直接移用到新包。
源哈希绑定只标识策略所针对的数据快照，不证明排除方向、重复诊断处理或官方字典
语义正确。策略版本目前通过包 artifact_hash 固定，尚未建立独立审批/发布版本。

## 执行与证据

DRG 执行器在选定 ADRG 后、评估其 DRG 子组前按需计算事实。CC/MCC 字段在 MDC/ADRG 入口中暂不支持，配置此依赖会被拒绝。CC 和 MCC 独立计算：已知未排除诊断能证明对应事实为 true；完整其他诊断列表无符合条目为 false；资料不完整且无阳性证据为 null，由谓词运行时解释为 unknown。

外部病例现在可通过 diagnoses_complete=false 声明部分诊断。包入口保留该信息，
例如只有已知 CC 而尚不能排除 MCC 时，优先 MCC 终末会返回 insufficient_data，
不会落入 CC 或默认组；已知未排除 MCC 仍能证明 MCC 阳性。缺失路径来自病例
adapter，明确指向 diagnoses_complete 或缺失的 secondary_diagnoses。

每个符合 CC 表的诊断条目均记录病例索引、类别、retained/excluded、原因、CC 行来源、排除引用和命中的排除成员来源。重复输入保留不同索引，但不改变存在事实。默认不把病例诊断代码额外复制进证据正文。结果存于 details.cc_mcc；源元数据可能包含代码表位置，仍应按服务的日志策略处理。

未知的 MCC 事实会阻止进入后续 CC/默认组。最终严重度分支按显式 DRG 执行计划的规则顺序选择，FactProvider 不自行把两类事实折叠为单一标签。结果证据与策略为调用副本，不允许调用方修改后污染后续病例。

## 已验证与开放项

`tests/test_cc_mcc.py` 覆盖 CC/MCC 同时存在、主诊断排除、无标记、重复诊断策略、未知/完整/部分已知、默认组阻断、源表统计、真实 BB21 表达式转换、包入口及策略篡改拒绝。这是机制测试与源结构核验，不是官方金标准认证。

当前输入字典合法性、正式排除方向审核、正式默认分支、人口学映射、完整阳性规则 trace、生产发布门禁仍未闭合。`details.cc_mcc` 当前由实现输出，尚未有独立结果 Schema 对其内部字段施加强约束。
