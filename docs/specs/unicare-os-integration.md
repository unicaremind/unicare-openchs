# OpenCHS → UniCareOS Grouper 接入契约

## 当前边界

OpenCHS 的 DRG/DIP 研究引擎不直接导入 `unicare-os` Python 进程。UniCareOS
通过一个内部 HTTP adapter 调用 OpenCHS，保持 `shared/sdk` 的 backend 协议边界。
OpenDRG 继续作为当前生产后端，OpenCHS 先以 shadow 模式运行。

请求和响应 Schema 分别见 `schemas/unicare-grouper-api.schema.json` 和
`schemas/unicare-grouper-result.schema.json`。请求必须携带系统、包修订、artifact
hash、诊断/操作字典身份和完整 Case；响应必须回显包身份、实际执行模式
(`execution_mode=research|production`) 并固定 `backend=openchs`。该字段用于服务端执行模式追踪；UniCareOS SDK 的 raw_result.execution_mode 仍由客户端实际
请求配置固定，不能让服务端响应把研究请求升级为生产请求。

## UniCareOS 迁移步骤

1. 在 `shared/sdk/.../drg_graph` 新增 `OpenCHSBackend`，实现现有
   `DRGGroupingBackend`，将 `DRGGroupingInput` 映射为 canonical Case；不要复用
   OpenDRG `record_str`。
2. 在 `grouper_factory.py` 增加显式 `openchs` / `openchs_http` 选择，并保留
   `opendrg` 与 `opendrg_http`。未知 backend 继续 fail-closed。
3. 将 `DrgRecomputeHandler` 的 backend 门禁从硬编码 `opendrg` 改为注册 backend
   身份 + 包哈希 + 字典版本联合校验；不允许仅凭字符串放行。
4. 先 shadow：OpenDRG 结果继续写正式列，OpenCHS 结果写独立 shadow diff。差异
   记录只保存租户/病例哈希、结果摘要、变化字段和包身份，不保存病例全文。
   `scripts/unicare_shadow.py` 提供确定性的构造器，要求显式 salt，并只输出加盐 SHA-256
   标识和规范化结果摘要。
5. 再 canary：按租户或医院启用 `openchs`，同时保留 OpenDRG 对照；失败回滚到
   上一个 registry revision。
6. 最后 enforce：只有完成包签名、真实病例审核、差异裁定、运行时健康检查和
   回滚演练，才允许 OpenCHS 写入正式 computed 列。

## DIP

DIP 不是 OpenDRG 的版本替换。应使用相同 transport contract 的 `system=DIP`，
独立包修订、DIP profile、操作字典和结果表；不要把 DIP 结果伪装成
`DRGGroupingResult` 或写入 `computed_drg_code`。

SDK 已提供独立的 `OpenCHSDIPClient` 和不可变 `DIPGroupingResult`（位于
`shared/sdk/unicare_sdk/data/semantics/dip_grouper.py`）。客户端显式绑定
`package_revision`、artifact hash、诊断/操作字典版本和执行模式，调用
`/v1/dip/group`；它保留 `ungrouped`、`insufficient_data`、`ambiguous` 等业务结果，
不会回退到 OpenDRG，也不会写入 DRG 重算或持久化表。当前 loopback 集成验证使用
合成 DIP 草稿包，生产请求仍由服务端 admission gate 拒绝。

Shadow diff 也按系统隔离：DRG 才能写入 `mdc`、`adrg`、`severity`；DIP 摘要只包含
状态、DIP 分组和有效性。带有 DRG 层级字段的 DIP 结果会在生成 shadow 记录时拒绝。

### DIP 测试业务入口（2026-09-19）

Data API 增加 `python worker.py dip_shadow` 启动分支，默认关闭。输入契约为
`shared/contracts/schemas/dip_shadow_models.py`，处理器位于
`services/platform/data_api/app/projections/dip_shadow_entry.py`。

启用需设置 `DIP_SHADOW_OUTBOX_ENABLED=true`、`DIP_SHADOW_OUTBOX_TENANT`、
`DIP_SHADOW_OUTBOX_STREAM`、`DIP_SHADOW_OUTBOX_DATABASE_URL`（postgresql+asyncpg）
以及至少 16 字符的 `DIP_SHADOW_HASH_SALT`。HTTP 配置独立使用 `DIP_OPENCHS_` 前缀：
`URL`、`PACKAGE_REVISION`、`ARTIFACT_HASH`、`DIAGNOSIS_SYSTEM`、`DIAGNOSIS_VERSION`、
`PROCEDURE_SYSTEM`、`PROCEDURE_VERSION`。连接消息总线使用现有 NATS_URL/USER/PASSWORD。
服务固定请求 research 模式；需预先执行 032/033 迁移、建立包含精确
`<tenant>.dip.shadow_diff` subject 的 file/PubAck stream。

输入为 `<tenant>.dip.shadow.requested` 的 v1 事件 envelope，payload 只接收
`encounter_id` 与 canonical `case`。tenant 必须与 worker 配置一致，event_id 必须是
规范 UUID。调用方负责形成 DIP 病例并提供输入总线授权；此入口不从 DRG 快照推断病例。
HTTP 分组后显式筛选结果字段，保留 candidates/reason_codes/missing_paths、包哈希和
research 标记；就诊标识按租户和 salt 使用 HMAC 摘要，病例输入不写入 outbox。
这是单引擎研究结果观察，不代表与独立参考引擎完成差异对照。

验证命令：

```sh
UNICARE_SDK_ROOT=/path/to/unicare-os/shared/sdk PYTHONPATH=scripts \
  python -m pytest -q tests/test_dip_shadow_entry.py

# 两个地址必须是可创建/删除测试 schema 和 stream 的隔离实例。
UNICARE_SDK_ROOT=/path/to/unicare-os/shared/sdk PYTHONPATH=scripts \
DIP_SHADOW_PERSISTENCE_TEST=1 \
DRG_SHADOW_TEST_DATABASE_URL=postgresql+asyncpg://postgres@127.0.0.1:PORT/postgres \
DRG_SHADOW_TEST_NATS_URL=nats://127.0.0.1:PORT \
  python -m pytest -q tests/test_dip_shadow_persistence.py
```

本次隔离容器验证：真实 NATS 输入 → DIP SDK/HTTP → DIP outbox → JetStream → DIP audit。
重复输入仍为一条 outbox；消费者停止后、不带 Nats-Msg-Id 再发布同一 envelope，重启后
ack_floor 到第 2 条，审计表仍一条且内容一致。输入契约/失败路径 7 项、5 子测试通过，
完整处理链 1 项通过。该阶段 worker 分支仅执行了隔离 dispatch 测试；后续完整进程与
独立容器部署的证据见下文「完整 worker 部署演练」。非 BYPASSRLS 验证见下节。

输入请求现在使用 tenant-scoped JetStream durable consumer：分组失败通过 NAK 重投，
只有 outbox 提交完成后才 ACK；模拟提交后丢 ACK 并重启 consumer 已验证恢复。可靠投递
保证从输入 stream 和 outbox 各自提交点开始。业务输入 producer 仍需接入；测试签名
启动门禁和测试容器部署见下节。不能把本次链路通过解释为生产医保结算通过。

### 签名测试发布的启动门禁（2026-09-19）

`dip_shadow` worker 启用时强制调用 SDK `dip_test_release.verified_test_client`，在连接
NATS/数据库之前验签。原有无签名启动配置将被拒绝，禁用 worker 仍不需任何基础设施。
签名材料位于单独的文件，不能放入 OpenCHS 包内改变包哈希。

额外配置：

- `DIP_TEST_REGISTRY_PATH`：签名 registry JSON，最大 64 KiB；拒绝重复 JSON 键。
- `DIP_TEST_PUBLIC_KEY_PATH`：独立配置的 Ed25519 PEM 公钥，最大 4 KiB。
- `DIP_TEST_PUBLIC_KEY_SHA256`：公钥 Raw 32 字节的 SHA-256，小写 hex，独立固定。
- `DIP_TEST_KEY_ID`、`DIP_TEST_REGISTRY_REVISION`：明确固定签名标识和 registry 修订。
- `DIP_SHADOW_INPUT_STREAM`：精确包含 `<tenant>.dip.shadow.requested` 的 file/PubAck 流；
  `DIP_SHADOW_INPUT_DURABLE` 默认为 `dip-shadow-input`。

registry 为 `format_version=dip-worker-test-release-1`，完整字段见 SDK 验证器和
`tests/dip_signing_support.py`。它绑定测试环境、DIP、research、test_active、
production_ready=false、independent_golden_cases=0、test_approved/test_authorized，
以及十个配置项：HTTP URL、包修订/哈希、四个字典身份、租户、输入流、输出流。
`not_before`、`expires_at` 必须为 UTC `YYYY-MM-DDTHH:MM:SSZ`，组成有效的半开时间区间。
签名算法与 `scripts/dip_release_registry.py` 一致：排除 signature 字段后的排序紧凑 UTF-8
JSON 进行 Ed25519 签名。原来的轻量签名演练 registry 不具备这些绑定，不能启动 worker。

配置、签名文件与公钥仅在启动时读取；拒绝符号链接和非普通文件。实际调用分组之前和
返回结果之后均检查有效期、租户和结果包身份，过期结果不进入 outbox。修改文件不会
热更新运行中客户端；授权更新、密钥撤销或包切换需停止并重启 worker。部署者必须保护
独立公钥指纹和配置，签名不抵御拥有这些配置写权限的操作者。

本次验证：签名/入口测试 13 项、20 子测试通过；真实 HTTP + 无特权 PostgreSQL +
JetStream 联调 1 项通过（4.17 秒，1 条警告），签名材料与私钥均为临时测试生成。
启动入口测试确认错误签名不会调用 NATS connect，合法签名能到连接边界；真实联调使用
同一验证器包装客户端；完整 worker 进程和容器部署后来单独验证，见下文。

### DIP 非管理员 RLS 验证（2026-09-19）

`test_dip_shadow_persistence.py` 使用独立 `LOGIN NOSUPERUSER NOBYPASSRLS` 角色真实
登录建立单连接应用池，并查询 pg_roles 确认实际身份；不使用 SET ROLE。管理员只负责
迁移、授权、外租户测试哨兵和清理。应用角色仅获 schema USAGE、outbox
SELECT/INSERT/UPDATE、audit SELECT/INSERT。

真实 HTTP 分组、输入失败重试、提交后丢 ACK 恢复、outbox 投递和 audit 重放去重均在
此应用角色下通过。`tests/dip_shadow_rls_support.py` 验证两表 ENABLE/FORCE RLS：
无上下文读取为 0；绑定后仅见本租户；外租户更新影响 0 行；跨租户插入、修改 tenant_id、
审计修改/删除、未绑定租户插入返回 SQLSTATE 42501。提交和回滚后复用池连接均无
残留租户上下文，管理员复核确认外租户哨兵和原始数据未被修改。

隔离容器完整测试 1 项通过（4.15 秒，1 条警告），未修改现有服务。该证据覆盖正确设置
租户上下文时的隔离；共享应用角色仍可主动设置其他租户 GUC，不能抵御凭据泄露或恶意
租户上下文篡改。测试实例使用 localhost trust 登录，不证明部署认证或 TLS。

### 完整 worker 部署演练（2026-09-19）

`scripts/run_dip_worker_rehearsal.py` 已实际启动 UniCareOS 的完整
`services/platform/data_api/worker.py dip_shadow`，包括 OTEL 初始化；独立 PostgreSQL、
JetStream、A/B OpenCHS HTTP 服务和 worker 容器完成四阶段验收：

| 阶段 | 输入 ACK 序号 | 审计记录 | 分组 |
| --- | --- | --- | --- |
| 签名 A 启动 | 1 | 1 | SYNTHETIC-DIP-A |
| 强制终止后重启 A，重放原消息 | 2 | 1 | SYNTHETIC-DIP-A |
| 签名 B 升级 | 3 | 2 | SYNTHETIC-DIP-B |
| 签名 A 回滚 | 4 | 3 | SYNTHETIC-DIP-A |

每阶段核对真实持久化审计中的包哈希、research 模式和分组；升级、回滚后历史审计保持
不变。命令结束后的独立检查通过无超级权限应用角色再次发送消息，审计 3→4、ACK 5，
证实保留的进程仍可工作。运行报告位于
`/tmp/openchs-dip-container-rehearsal-final-20260919/{report,retained-check,deployment}.json`。
该运行的 A 签名于 2026-09-19 13:37:35 UTC（北京时间 21:37:35）过期；这不是永久可用声明。

上述四阶段运行已由 v2 绑定演练替代：新增 SDK producer 与明确病例 JSON 提交命令，
六阶段验证包括 A 积压在 B 下不分组、不 ACK，回滚 A 后恢复处理；随后独立提交进程
通过 PubAck、审计 4→5、ACK 6 验证。最新报告在
`/tmp/openchs-dip-bound-input-20260919/`。历史四阶段实例已停止。

复现、v2 契约、旧 v1 积压迁移边界、检查与清理步骤见
[DIP worker 测试部署](dip-worker-rehearsal.md)。未连接真实业务系统或其事务 outbox，
未验证 OTLP collector，也未完成生产语义或生产发布审批。

## 不能跳过的生产门

最新工程进展：可选签名 v3 按发布绑定分流，A 积压不阻塞 B；源输入事务 Outbox 已验证
回滚原子性、PubAck 丢失重试和并发去重。七阶段容器证据及剩余真实业务接线事项见
[版本分流与输入事务 Outbox](dip-release-routing-and-input-outbox.md)。这些仍是测试证据。
源 relay 后续已接入 `worker.py dip_submission_relay` 并常驻，强制重启、正常停止和独立
业务事务探针通过；最新实例为 `/tmp/openchs-dip-final-20260919`。NHSA 同步事务与来源字典/完整性字段的接线边界见
[源 relay 运行说明](dip-source-relay-runtime.md)。

合成病例、OpenDRG 一致率和本地 shadow diff 只能证明接口与工程行为。它们不能
证明 OpenCHS 的官方业务语义、医保结算正确性或规则再分发权。当前 OpenCHS
`production_ready=false` 继续有效。
