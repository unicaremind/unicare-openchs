# DRG 全层级研究包的实际路径覆盖

本轮在固定 XLSX 源哈希与既有研究假设下，补齐完整路由中的节点命中见证。
没有更改源规则、覆盖顺序、计数政策或任何生产发布闸门，也未执行 OpenDRG。

## 实测结果

研究包哈希：`614a09834a1e98819169591a46bb4e113a652d3e39eec87be90eea026dca3e95`。
1,436 条源规则仍是 1,385 条编译、51 条具名占位排除。节点数包含 QY 配置节点，
不能直接当作官方临床组数。

| 层级 | 编译节点 | 初始 ADRG 合成样本实际命中 | 完成终末变体及修复后 |
|---|---:|---:|---:|
| MDC | 26 | 26 | 26 |
| ADRG | 513 | 508 | 513 |
| 终末 | 846 | 746 | 846 |

最终共执行 **1,645 个去重合成病例**：1,582 grouped、63 ambiguous。26 个 MDC
不仅存在 matched 事件，也分别出现在最终选定层级中。终末 ambiguous 的命中也
计入路径覆盖，但不会伪装成 grouped。完整机器计数和源/执行/输出哈希见
[覆盖摘要](drg-path-coverage-summary.json)。

这表示每个已编译节点至少有一个完整路由中的阳性见证；不表示每个谓词的
正反例、边界组合、全部编码或业务解释已穷尽。合成输入按被测规则构造，
不能作为独立正确性金标准，更不能将本轮结果当作 OpenDRG 一致率。

## 被前序截获的见证如何处理

原 ADRG 生成器能为 513 个 ADRG 找到父级与本级条件同时为真的输入，但 5 个
首选输入在完整路由中被截获：

| 目标 ADRG | 首个见证实际终末 | 替换源编码后 |
|---|---|---|
| FQY | FN29 | 命中 FQY，保留 ambiguous |
| RM1 | RA15 | 命中 RM19 |
| RM2 | RA15 | 命中 RM29 |
| RQ1 | RL55 | 命中 RQ1，再生成其终末变体 |
| WB2 | WB19 | 命中 WB29 |

另有 OB15、OB25 的首选输入被前面的 OB11、OB21 截获；替换源表中的诊断组合
后找到默认终末见证。这里只修复合成样本选择，没有修改分组规则以追求覆盖。
上述 7 项的源坐标、首次截获、尝试次数及成功合成输入保存在
[修复见证](drg-path-coverage-repairs.json)。

## 实现与完整性

`path-coverage.py` 通过包加载、MedicalCase adapter、CC/MCC provider 和同一 DRG
执行核心验证实际路径。节点身份使用 rule_id，避免同名 ADRG 与终末混淆。
覆盖取自真实 matched 事件；只满足局部谓词不计为实际命中。记录同时保存
最终 MDC/ADRG、终末、状态及阻断节点，不根据日志文字猜测分组。

固定包现在只预校验一次 DRG 计划；执行器持有私有规则、集合、字典和 provider
副本，每例独立产生决定，返回值也不暴露内部 source 对象供修改。直接
`group_drg` 仍执行原来的逐次校验，二者共用未改变的控制流。
测试对照了完整源表两种计数模式的原扫描结果，以及并发、输入/返回值修改隔离。

搜索有硬上限：每个未命中终末最多 3,000 个属性变体，每个修复节点最多
100,000 次源编码组合尝试及 16 次完整路由验证。有限搜索未找到见证只能报告
no_witness_found；不能据此证明不可达。运行故障中止，不写 complete 摘要。
trace 决定事件若被截断也拒绝出具覆盖报告。

## 重现与产物

使用 `unicare_env`，输出目录须为空：

```sh
python tools/opendrg-analysis/mdce.py build docs/rule-analysis/audit/rows.jsonl /tmp/drg-study-package --all-mdc
python tools/opendrg-analysis/path-coverage.py /tmp/drg-study-package tools/opendrg-analysis/output/drg-path-coverage
```

本地 ignored `output/drg-path-coverage/` 保留 cases.jsonl、observations.jsonl、
node-coverage.json 和 summary.json；逐节点台账包含全部 1,385 个节点及成功见证 ID。
紧凑摘要和 7 条关键修复见证纳入版本管理；完整病例与台账可重新生成。

两次完整运行（第二次设 `PYTHONHASHSEED=17`）的 summary 及三个输出文件哈希
完全一致。另逐项核验全部 1,385 个节点的 witness_id，均能在对应实际观察的
matched_rule_ids 中找到该节点；没有用 intended_rule_id 替代实际命中。

现有高龄/CC 优先级、IC2、FL2、MDC 顺序及集合成员差异仍待来源裁定；
正式字典、独立审核病例和生产发布设施也未因此完成。

当 OpenDRG 3.0 参考包可用时，可将本报告的 `cases.jsonl` 作为输入运行参考适配器，
再用 `mdce-diff.py --all-mdc --package PACKAGE` 对 1,645 例逐例比较。差异器会
绑定 OpenCHS artifact hash、参考引擎 SHA-256，并按 grouped/ambiguous/ungrouped
状态和终末标识分类。没有参考结果时不生成“零差异”结论；比较结果也不构成独立金标准。
