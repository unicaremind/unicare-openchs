# 离线批处理、差异重放与外部期望验证

这一层用于可复现研究与审核，不签发生产许可。所有命令默认 production，草稿包
必须显式 `--mode research`；生产模式仍要求现有包闸门与 `--context`。
`--fact-provider` 与单病例入口含义相同。输入输出应放在包目录之外。

## 命令

```sh
python scripts/research_cli.py batch PACKAGE cases.jsonl --mode research --trace-limit 100
python scripts/research_cli.py compare OLD_PACKAGE NEW_PACKAGE --cases cases.jsonl --mode research
python scripts/research_cli.py validate PACKAGE evidence.jsonl --mode research
```

统一使用 `unicare_env`。批处理与重放的每个非空行是一个 MedicalCase；空行跳过，
物理行号保留。compare 可省略 `--cases`，只做静态差异。

## 批量边界

批处理每行返回 `type=case`、line 和 result 或固定 error_code。格式错误、重复
JSON 键、无效 UTF-8 和病例校验失败逐行隔离，不输出输入全文或异常消息。
分组 result 仍可能含 CC/MCC 等病例推导信息，须按病例数据管理。

包、生产适用性、引擎故障和批量资源超限中止整批，不转成 ungrouped。只有正常
结束才输出 `type=summary, complete=true`，含总数、成功/失败数、业务状态及原因码
计数。消费方必须检查最后摘要及退出码，中途输出不代表整批成功。

文件最多 32 MiB、非空记录最多 1,000 条、物理行最多 1 MiB（含换行）；每行最多
100,000 JSON 结构项、深度 32。符号链接和特殊文件拒绝。病例继续受既有对象资源
限制。包只加载一次，批次持有内部快照；磁盘变化不影响本批，下一批重新校验。
这不是生产热切换 registry。DRG 在加载时为私有快照预校验一次计划，复用同一
执行核心；DIP 仍逐病例验证覆盖图。整体吞吐和内存预算尚未完成压力认证。

## trace 截断

单病例默认最多 1,000 事件，批量默认 100；`--trace-limit` 可调低至 0，不能放宽
全局上限。优先选命中/unknown，补充其他事件后按原序输出，sequence 允许不连续。
截断不改变分组、候选、缺失字段及原因码。

截断时 trace_truncated=true，details.trace_summary 披露 total/returned/omitted、
TRACE_EVENT_LIMIT 和 decision_events_complete。后者为 false 表示命中/unknown
也有省略，不能声称解释完整。仅限制输出事件数量，不限制内部 trace、details
总大小、单事件字节或进程内存；超时和进程隔离仍待实现。

## 差异与重放

两个包必须同系统，各自通过加载和适用性校验。报告包括规则增删改、规则文件
顺序变化、集合/字典变化、manifest/profile 变化、DRG 计划以及所有文件摘要差异，
因此 CC/MCC 和附属文件也可定位。字节差异不自动解释为业务差异。

字典差异还会按命名空间报告体系／版本是否变化、闭包节点的增删改，以及每个保留
节点新增或移除的闭包成员。该明细只提供升级审核定位，不推断编码合法性、废止替代
关系或业务语义；任何变化仍需独立审核后才能形成新制品。

重放比较 system/status/group/reason_codes 和全部决定 details，忽略包身份、
研究/生产声明、截断元数据和 trace。统计 unchanged/changed/invalid，一侧病例
字典绑定失败也算 invalid。变化行只披露变化字段名，不复制病例值。
结果相同不是独立正确性证明，报告固定 independent_validation=false。

## 外部期望与审核分母

evidence.jsonl 每行遵守 [validation-case.schema.json](../../schemas/validation-case.schema.json)。
review_status 为 pending/synthetic/reviewed；pending 可仅提交状态，不进入分母。
其余须提供 case、精确 artifact_hash、code_dictionary_systems、code_dictionary_versions、expected、provenance、
deidentified=true、allowed_use。reviewed 还要求非空 reviewer 和 evidence，provenance
限 publisher_example/authorized_reference/expert_review，不能是 synthetic。

审核记录中的代码体系必须完整声明 diagnosis/procedure，并与当前包 manifest 一致，
不从病例或包自动补齐。缺失、空白或多余命名空间声明记为 VALIDATION_RECORD_INVALID；
完整但与包不符记为 EVIDENCE_PACKAGE_BINDING_MISMATCH，均在执行前拒绝且不进入
通过率分母。病例本身的体系/版本错误仍由执行入口记为 CASE_INVALID。旧审核记录
需核对原审核依据后补充体系声明，不能仅为通过 Schema 自动填入当前包的值。

expected 必须显式包含 system/status/group/candidates/reason_codes/missing_paths；后三项
按集合比较。期望值由外部提供，工具不从当前引擎生成答案。候选、最终结果和
unknown 路径分别报告不一致；不自动补充执行器尚未实现的资格规则。

同类别相同 canonical case 重复出现记为无效，不能靠更换 reviewer 或期望值抬高
通过率。synthetic 独立统计，reviewed_pass_rate 只以实际执行的 reviewed 为分母；
无此记录时为 null。pending/invalid 单独披露，不能隐去后声称语料全通过。
审核声明不能证明真实性，报告固定 evidence_authenticity_verified=false 和
release_authorized=false。测试中的 reviewer/evidence 均是合成机制夹具。

## 可追溯性与退出码

报告记录实际读取的 JSONL 字节哈希（含空行）、包哈希、scripts/Schema 内容摘要、
Python 和 jsonschema 版本。执行期间代码/Schema 也须只读。哈希用于复现，不是
签名，不能证明审核真实性。报告不复制病例全文或审核人身份。

| 命令 | 0 | 1 | 2 |
|---|---|---|---|
| batch | 完成且无行错误 | 完成但有行错误 | 中止，无完成摘要 |
| compare | 重放无差异/无无效行，或仅静态 diff | 重放变化或无效行 | 中止 |
| validate | 有 reviewed 且无 pending/invalid/任何失败 | 其他完整报告，包括仅合成通过 | 中止 |

validate 退出 0 不是发布授权。静态 compare 退出 0 不表示包相同，应读取 package_diff。

`tests/test_offline_workflows.py` 覆盖真实 CLI、DRG/DIP 执行、失败隔离、快照固定、
超限不产生完成摘要、审核绑定与分母、隐私和不同 hash seed 进程一致性。
跨 Python/引擎版本一致性、官方病例正确率仍未验证。
