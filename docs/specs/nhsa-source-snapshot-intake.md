# NHSA 来源快照接入

状态：离线接入工具，以及自生成签名来源的 test 自动生产者接线；`production_ready=false`。

## 已定位的来源缺口

UniCareOS 的 `domain/data_api/orchestrator/workflows/nhsa/nhsa_bronze_load_workflow.py`
在 `_dispatch_materialize` 中只发送 groups、租户、批次、operation_id。
`kernel/data_plane/semantics/consumers/nhsa_ingest_trigger_consumer.py` 同样没有 DIP
来源元数据，且按单表事件读取 Bronze。两者均不能提供一次就诊的诊断及手术列表完整性证明。
`registry_version`、`mapping_version` 是平台注册/转换版本，不能当作临床编码字典版本。

现有 `/api/v1/data/nhsa/materialize` 接受显式 `dip_source` 和 `dip_request_id`。
离线工具生成该接口的请求体。test 环境另有签名快照自动生产者，见下文；上述 Bronze/
SeaTunnel 生产者的生产来源改造不属于这套测试身份的授权范围。

## 来源方交付契约

来源系统集成方应从同一不可变就诊快照导出下面的字段。实际机构、系统身份和签名验证配置
仍未确定；`provider_id` 是待认证的声明，不能代替认证。

| 字段 | 应由谁提供 | 不接受的推断 |
| --- | --- | --- |
| `dictionary_systems` / `dictionary_versions` | 来源编码系统的字典发布管理方，并在快照中冻结 | 从运行包、当前日期或平台映射版本选择 |
| 每行 `coding_system` / `coding_version` | 来源编码记录，须与快照字典身份一致 | 给无版本行补标当前版本 |
| `diagnoses_complete` / `procedures_complete` | 能证明该就诊全量导出完成的来源接口 | 查询成功、结果为空、行数未达到 limit |
| `source_revision` | 来源系统的不可变快照/导出修订标识 | 临时生成时间戳冒充上游修订 |
| 预期 SHA-256 | 来源交付清单，覆盖完整快照文件原始字节 | 接收端自行计算后当作独立来源证明 |
| `dip_request_id` | 来源提交记录中的 UUID，相同提交重试保持不变 | 每次 HTTP/Temporal 重试重新生成 |
| tenant、encounter、groups | 来源导出方声明同一租户、同一就诊快照关联 | 从多租户/多就诊查询结果拼接 |

快照顶层字段严格为 `schema_version="nhsa-dip-source-snapshot/v1"`、`provider_id`、
`tenant_id`、`source_batch_id`、`dip_request_id`、`groups`、`dip_source`。
`groups` 使用现有 API 的 `[{"source_table": "...", "rows": [...]}]` 格式。
`dip_source` 必须显式包含 `encounter_id`、`diagnoses`、`procedures`、
`diagnoses_complete`、`procedures_complete`、`dictionary_systems`、
`dictionary_versions`、`source_revision`。每行包含 code、coding_system、coding_version、
is_primary，可选 rank/performed_at；工具不会从 Bronze 行推导这些字段。

快照中不放 `source_content_hash`，避免自引用。工具验证清单给出的原始字节 SHA-256 后，
将其填入请求的 `dip_source.source_content_hash`。编码、空白、数组顺序的变化也会改变哈希。
重复 JSON 键、非有限数字、超出 16 MiB 的输入、缺失字段、来源/租户不匹配、版本冲突、
无效或零 UUID 都会拒绝。UUID 必须使用小写规范形式。

```bash
python scripts/prepare_nhsa_source_snapshot.py \
  --sdk-root /path/to/unicare-os/shared/sdk \
  --snapshot /private/source-snapshot.json \
  --expected-sha256 "$SOURCE_DELIVERY_SHA256" \
  --tenant "$TENANT_ID" --provider "$SOURCE_PROVIDER_ID" \
  --output /private/new-intake
```

输出目录必须不存在。目录权限 0700，`request.json`、`receipt.json` 权限 0600。
工具不发 HTTP、不读部署凭据、不打印病例；调用方将 request.json 提交给已有接口，
并使用与 receipt 中租户一致的已认证租户上下文。receipt 记录请求文件 SHA-256，
但始终保留 `provider_authenticated=false`、
`source_completeness_independently_verified=false` 和 `production_ready=false`。

## 验收边界

单元测试验证哈希篡改、严格输入、显式身份与元数据、重试身份、文件权限及禁止覆盖。
HTTP 恢复验收使用本工具构造合成快照，并核对 source Outbox 中的修订、快照哈希及
JetStream 原文；持久审计通过 causation_id 与该 Outbox 事件关联。
审计负载本身不复制来源快照哈希或病例；不能描述为“审计行含来源哈希”。

这些检查只证明完整性和传输接线，不能验证来源方的真实性、完整性声明是否属实，或
groups 与 DIP 列表在业务上是否来自同一就诊。真实来源签名/交付清单、全量导出语义、
自动生产者接入、独立 golden、临床/语义审批及目标环境部署授权仍是放行前置条件。

## 自生成 test 来源身份、完整清单与自动生产者

`scripts/nhsa_test_source.py` 由现有 `run_nhsa_recovery_rehearsal.py` 自动调用，
每个场景生成临时 Ed25519 密钥，来源身份为 `synthetic-rehearsal-provider`。
私钥只留在签发进程内存中，签发后释放引用；证据目录保留公钥、快照、签名 manifest。
验收宿主在读取交付文件之前配置公钥，不接受交付文件自行携带的公钥作为信任根。

签名清单绑定 test 环境、提供方、租户、UUID、来源修订、批次、快照哈希、请求哈希、
15 分钟有效期，以及诊断/手术清单的行数、内容哈希和 closed 状态。
空手术列表必须对应签名清单中的明确零行与 complete=true。
提供方身份和完整性在本测试信任域内可验证，均不是对真实医院导出的认证。

自动生产者从持久化交付文件读取快照与清单，验证后调用真实
`/api/v1/data/nhsa/materialize`。隔离 HTTP 宿主在原路由前增加 test-only 来源验签门禁；
无签名、错误签名、过期、跨租户、请求篡改、清单缺行/哈希不一致均不能进入路由发布 command。
该门禁明确拒绝在非 test 环境安装或验证，不替换生产鉴权中间件。

签名接入 receipt 设置 `provider_authenticated=true`、
`source_completeness_verified_against_test_inventory=true`，并记录 environment=test、
manifest 哈希和返回的 command_id。离线工具的默认未认证 receipt 保持原语义。
`source_completeness_independently_verified=false` 表示未获得独立真实临床来源证据，
不影响本 test 清单核验通过；`production_ready=false` 始终保留。

运行命令（复用已初始化的隔离 PostgreSQL、NATS、Temporal 和测试 HTTP 服务）：

```bash
PYTHONPATH=scripts:tests python scripts/run_nhsa_recovery_rehearsal.py \
  --output /tmp/openchs-nhsa-chain-20260920 \
  --unicare <unicare-os-dir>
```

脚本自行续签测试 DIP 发布、生成来源身份及交付清单、启动生产者与 workers，完成正常、
回滚、超时、提交后崩溃恢复四项检查后停止本轮 workers。无需人工提供 test 来源凭据。

本次签名来源自动接入验收报告：
`/tmp/openchs-nhsa-chain-20260920/recovery-20260920T132301Z-4f648e/report.json`，
SHA-256 `57a080834e2fcaac4ba29555691164ca330d878b77df5bb2fa33a7425db62de7`。
四项均通过，源 PubAck seq 29–32，各一条持久审计。各项报告均记录
`test_source_authenticated=true`、`test_source_inventory_verified=true`、
`automatic_source_producer=true`；三个恢复场景 attempts=[1,2]，UUID/payload 不变、
真实 OTEL span 变化。每项 HTTP 都拒绝无签名、跨租户及篡改请求。
包含新 `test_nhsa_test_source` 在内的六个针对性测试模块共 39 项通过。

## 2026-09-20 隔离环境证据

本次报告：
`/tmp/openchs-nhsa-chain-20260920/recovery-20260920T131323Z-2d7728/report.json`，
SHA-256 `a47191005dfb9cae96b6e5ba58522e081d53fe39d45a1caacb5f306e80c2501f`。
签名测试发布有效期截止 `2026-09-20T14:13:23Z`；四项均在有效期内完成。

| 场景 | Activity attempts | 源 PubAck seq | 持久审计行数 |
| --- | --- | --- | --- |
| baseline | 1 | 25 | 1 |
| rollback | 1, 2 | 26 | 1 |
| timeout | 1, 2 | 27 | 1 |
| crash after commit | 1, 2 | 28 | 1 |

每项均保存原始 snapshot、intake receipt、HTTP 请求、Temporal history 和链路报告。
重试 UUID、payload、工作流身份保持稳定；真实 OTEL span 变化不覆盖首次 Outbox 信封。
测试环境为合成来源、最小 HTTP 宿主、Policy off，仍不等于生产鉴权和治理链验收。

回归 34 项通过：`test_nhsa_source_snapshot`、`test_dip_shadow_submit`、
`test_dip_submission_relay`、`test_dip_business_input`、`test_dip_worker_signing`。
