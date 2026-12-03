# OpenDRG 3.0 对照差异处理记录

2026 年 9 月 15 日使用本地 OpenDRG 3.0 引擎对 1,645 个全 MDC 合成见证执行真实对照：1,639 一致、6 个差异。

3 个 MDCC 病例中，当前 XLSX 同时有 `DRG!A110:F110` 的 CD19 和 `DRG!A116:F116` 的 CQY；OpenCHS 选择 CD19，OpenDRG 选择 CQY 并返回歧义。需要审核 CD1/CQY 的优先级、操作集合和歧义终末定义，不能直接覆盖 XLSX 顺序。

3 个 MDCW 烧伤病例中，当前研究包选择 `ADRG!A516:E516` 的 WQY 并应用研究 QY ambiguous 假设；OpenDRG 继续进入 WR2，并依据 CC/MCC 返回 WR25 或 WR23。官方表同时列出 `DRG!A825:F828` 的 WQY、WR23、WR25，说明这里至少存在“WQY 是终末状态还是路由占位”的语义问题。

两类差异均记录为 `pending_business_review`，`safe_change=false`。不能为了提高合成一致率把所有 QY 改为 grouped/ambiguous，也不能隐式启用 QY fall-through。若业务审核批准，应新增源绑定的 profile/执行计划字段，并补独立预期病例后重跑全量对照。

机器记录见 [opendrg-difference-review.json](opendrg-difference-review.json)。
