# ICD-11 外部交叉核验：CIEL 导出

同目录的 `CIEL_v2025-12-24_export.zip` 是 CIEL 接口术语导出，不是中文版 ICD-11
层级工作簿。导出文件 SHA-256 为
`10ab966ba16f832aacb6538f607b353aebd9e4392867eff23b4af6c4ea3ec26a`，其中
`export.json` 的 SHA-256 为
`314960f8cf83a9912f07a7aa04f0e0e7c29ab37872e0543d89862856e2bfeec1`。

只读扫描得到：58,479 个 concept 记录、297,222 个 mapping 记录、26,111 个目标为
`ICD-11-WHO` 的映射；编码字符串 `1A00` 出现 3 次。CIEL 元数据显示版本
`v2025-12-24`，许可文本属于 CIEL 导出本身。

这份资料可以证明外部映射目标存在，并帮助发现编码拼写或映射差异；它不能证明中文
工作簿的父子关系、版本适用期或中文再分发许可，也不能把 mapping 记录转换成
`dictionary-source.json` 的 `parents`。因此交叉核验状态固定为 `evidence_only`，不改变
ICD-11 候选层级审核和 `production_ready=false` 状态。

机器摘要见 [icd11-ciel-crosscheck.json](icd11-ciel-crosscheck.json)。
