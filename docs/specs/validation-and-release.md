# 验证与发布治理

## 当前完成与未完成

已经完成：全量源行审计、源语法解析与基础类型检查、静态引用检查、Schema 和合成测试；正式规则源、版本、生效区间、源文件哈希及项目方确认的再分发范围已记录在 [source-release-metadata.json](../rule-analysis/source-release-metadata.json)，代码许可证为 Apache-2.0。独立分组金标准和全部业务语义仍未闭合，所以没有生产规则包。

## 金标准来源与数据契约

金标准不得由待验证的 Engine 自己生成。接受来源包括：发布方示例、经授权的参考分组器对照、临床/编码/医保业务专家复核。每条记录至少包含：case、期望 system/group/status、固定包哈希与字典版本、依据出处、审核记录、脱敏状态和允许使用范围。没有独立依据的期望值标为 pending，不能纳入通过率分母。

`tests/fixtures/golden-case-plan.json` 是待补证的病例计划，不是已通过金标准。`synthetic-*` 仅验证结构；不会伪造正式分组编号。

| 类别 | 样例要求 |
|---|---|
| DRG | 每个条件正反例；年龄/日龄/体重临界值；CC/MCC 排除；MDC 回退；常量和默认规则 |
| DIP | 先期全部操作；混合运算优先级反例；并项与基础冲突；肿瘤联合治疗；结核资料不完整；烧伤范围边界；三类操作资格；基层 profile |
| 确定性 | 同包/同病例重复结果和完整 trace 一致；并发无共享状态污染 |
| 变形 | 列表重排不影响成员规则；重复仅在 count_mode 允许时影响计数；修改 DRG 包不改变 DIP |
| 来源覆盖 | 每条规则/说明均有处理决定；金标准覆盖统计区分语法、条件、最终分组 |

## 版本与修订流程

引擎版本、DSL 版本、Case Schema 版本、规则版本和 package_revision 独立。任何语义、字典、适用范围变更都创建新 artifact_hash，不覆盖既有包。

1. 固定源文件哈希与来源；保留原文。
2. Compiler 输出静态诊断及源行覆盖；E/S 未清零不能标记 ready。
3. 业务审核批准 semantic_profile，运行独立金标准。
4. 比较旧/新包：规则增删改、集合成员变更、顺序变化、字典变化和病例结果变化。每项非预期差异必须处理。
5. 发布记录保存制品哈希、审核证据、许可证及适用范围；registry 原子切换至明确修订。
6. 回滚切换到仍适用的旧制品，保留本次请求实际解析的包哈希；历史结果不重写。

Schema 的 production_ready 条件要求各 gate 为 true；实际发布还必须核验审核证据和测试报告，不能只相信布尔字段。当前审计命令的 `--require-production-ready` 会返回 2，明确阻止把审计结果当生产包。

生产证据检查使用独立目录，避免报告引用包哈希、又进入包哈希的循环：

```text
<evidence-dir>/verification.json
<evidence-dir>/golden-cases.jsonl
<evidence-dir>/validation-report.json
```

运行 `PYTHONPATH=scripts python scripts/production_admission.py <package> --evidence-dir <evidence-dir>`。
HTTP 服务也支持 `--evidence-dir`，启动时对同一次加载的执行包快照检查，生产未获准时在
病例执行前返回 409。研究模式不受准入结论影响。旧包内 verification.json 不再作为准入
证据，包哈希算法不变；CLI/批处理执行入口尚未强制这项检查。

verification.json 的字段为 status（approved）、system、package_revision、artifact_hash、
independent_golden_cases、reviewer_ids、approved_at（ISO 日期）、golden_cases_sha256、
verification_sha256（validation-report.json 的实际字节哈希）。不得添加其他字段。
病例文件使用现有 validation-case Schema；报告使用 validate_cases 在 research 模式生成的
完整输出，必须绑定精确包哈希、病例字节哈希和当前 execution_identity。

检查会核对实际证据文件哈希、每条 reviewed 病例的包/字典/审核人声明、非 synthetic 来源、
病例去重、病例数、报告总数及每一物理行的通过结果。空集、pending、invalid、synthetic、
失败记录、跨包或跨执行版本报告均不通过。所有证据使用有界单次读取；错误不回显病例内容。

结构与身份检查通过后，会使用同一内存包及证据快照，以 research 模式逐病例重放，比较
system/status/group/candidates/reason_codes/missing_paths。集合字段按无序比较，输出
replay.complete/passed/failed/errors 汇总；异常不包含病例或异常原文。重放失败或出错时
evidence_consistent=false。最多 1,000 条病例，尚未增加重放进程的总 CPU/时间限制。

**evidence_consistent=true 表示内容一致且重放通过，不证明来源真实或已经批准。**
仍没有可信审核人/签名验证器；按本引擎结果编造期望的证据无法据此鉴别其独立性。
因此 admitted 始终为 false，CLI 返回 2，HTTP 生产请求保持 409。下一步需接入可信发布
审批；不得通过手改 reviewer_ids、approved 或报告真实性标志解除门控。
实际独立临床金标准数量不因测试夹具中的模拟 reviewed 元数据增加。

## DIP 生产材料（2026-09-19）

`scripts/build_dip_golden_packet.py` 已从四个本地 XLSX 生成 1,775 条脱敏病例输入，输出在
`docs/rule-analysis/dip-independent-golden-intake/`。这些记录全部是
`pending_independent_review`，没有自动填入 DIP 分组，因此当前独立金标准计数仍为 0。
只有授权临床/编码/医保审核人补齐 expected、依据和审核身份后，记录才可进入生产证据目录。

`docs/rule-analysis/dip-semantic-approval.json` 和
`docs/rule-analysis/dip-deployment-authorization.json` 是显式待批准记录；
`docs/rule-analysis/dip-release-registry.json` 是未激活候选 registry。生产 registry 的
Ed25519 签名和门禁由 `scripts/dip_release_registry.py` 实现。没有可信私钥、正式语义批准、
独立 golden outcomes 和部署授权时，`production_gate` 必须返回阻塞原因，不能通过手工修改
`production_ready` 放行。

### 测试签署演练

`tests/test_unicare_dip_sdk_integration.py` 在显式 loopback 测试中生成临时 Ed25519
密钥，签署绑定合成 DIP 包的 `environment=test/status=test_active` registry。
测试门禁从独立传入的可信公钥列表验签，并检查包哈希、修订、测试语义批准和测试部署授权，
通过后启动本机服务并经 SDK 调用 `/v1/dip/group`。签名篡改、错误/未知公钥和跨包
绑定由 `tests/test_dip_release_artifacts.py` 拒绝。生产 HTTP 请求仍验证返回 409。

指定 `DIP_SIGNING_TEST_OUTPUT` 为不存在的目录，可保留签名 registry、公钥及 report.json；
私钥仅在测试进程内生成，不写磁盘。此入口是测试演练门禁，尚未接入部署控制器或 HTTP
生产 admission；已有 `production_gate(signature_valid=...)` 只是字段检查，不是可信生产
准入实现。1,775 条待审核输入不参与本合成演练，也不因此变为已审核金标准。

## 代码与规则资料授权边界

代码采用 Apache-2.0，完整文本见仓库根目录 [LICENSE](../../LICENSE)。官方工作簿、PDF、字典和病例资料仍按 [source-release-metadata.json](../rule-analysis/source-release-metadata.json) 单独记录来源、哈希和项目方确认的再分发范围，不能自动套用代码许可证。

目前不删除用户原文件，也不执行对外发布。大型逐单元格/逐行导出可由脚本再生，因此加入 .gitignore，紧凑报告、Schema 和代码仍可版本化。

## 可复现检查

现有包差异、病例重放和外部期望验证命令见[离线审核工具](offline-workflows.md)。
这补齐了审核执行机制，不替代独立病例、审核证据真实性或生产 registry。

```sh
python3 scripts/inspect_workbooks.py
python3 scripts/audit_rules.py
python3 scripts/profile_rules.py
UNICARE_ENV=<python-env>
$UNICARE_ENV/bin/python -m pip install -r requirements-dev.txt
$UNICARE_ENV/bin/python -m unittest discover -s tests -v
```

审计和结构画像仅依赖标准库；Schema 测试在 `unicare_env`（当前 Python 3.12.14）中运行，依赖由 requirements-dev.txt 声明。不要在仓库内创建 `.venv` 覆盖该环境。未来生产服务另行确定受支持的 Python 和依赖版本；依赖文件固定直接测试依赖，尚未提供传递依赖及哈希锁定文件。
