# UniCareOS OpenCHS adapter implementation

本文件把 `de6092e` 的 HTTP 契约落到 UniCareOS 现有代码结构。它是迁移实施单，
不改变 OpenCHS 的病例或规则语义。

## 1. 新增 SDK backend

在
`shared/sdk/unicare_sdk/data/semantics/knowledge_graph/drg_graph/openchs/http_backend.py`
新增 `OpenCHSBackend`，实现现有 `DRGGroupingBackend`：

1. 接收 `DRGGroupingInput`，转换为 canonical case：主诊断、次诊断、操作、年龄、性别、
   出院状态和明确的字典系统/版本；不要生成 OpenDRG `record_str`。
2. 从固定配置读取 `OPENCHS_GROUPER_URL`、`OPENCHS_PACKAGE_REVISION`、
   `OPENCHS_ARTIFACT_HASH`、字典系统和版本；请求字段必须完整发送。
3. 调用 `POST /v1/group`，设置连接、读取和总耗时上限；非 2xx、JSON 不合规、身份不匹配
   或 `ok=false` 均抛出 backend error。
4. 仅把 `status=grouped` 映射为 `DRGGroupingResult.is_valid=True`；
   `ungrouped`、`insufficient_data`、`ambiguous`、`invalid_input` 都必须保留原始状态并
   令 `is_valid=False`，不能伪造 DRG。
5. `backend="openchs"`、`backend_rule_package=package_revision`、
   `raw_result` 保留统一结果；不要把 DIP 结果映射到此类。

## 2. factory 选择

在 `grouper_factory.py`：

- `_VALID` 增加 `openchs` 和 `openchs_http`；
- `openchs` 直接构造同一 HTTP backend，`openchs_http` 可作为兼容别名；
- `auto` 继续选择 OpenDRG，避免一次发布改变生产语义；
- 选择时记录 backend、package revision 和 artifact hash；
- 不允许 `openchs` 失败后静默回退 OpenDRG，也不允许 OpenDRG 失败后回退 OpenCHS。

## 3. recompute handler 门控

`nhsa_drg_recompute.py` 对每条结果检查后端及固定包身份，不能由首条结果授权后续结果。
OpenCHS 写入要求服务配置和 SDK 实际请求模式均为 `production`，且结果的 DRG 系统、
包修订、哈希与配置一致。研究模式或缺少模式标记的结果只计为 skipped，不写入
`computed_*`，不产生高套差异事件；同批其他合法病例继续处理。

包身份门控的基本关系如下（完整实现还检查模式及系统）：

```python
allowed = {
    "opendrg": {"package": expected_opendrg_package},
    "openchs": {"package": expected_openchs_revision,
                 "artifact_hash": expected_openchs_hash},
}
identity = allowed.get(result.backend)
if identity is None or result.backend_rule_package != identity["package"]:
    skip_batch("backend_identity_mismatch")
```

OpenCHS shadow 阶段不写 `computed_*`，只写哈希化的差异记录；canary 阶段才允许写入，
并且必须为同一租户、同一包修订和同一字典版本。现有 `computed_drg_*` 字段继续只表示
实际 enforce backend 的结果。

## 4. DIP 隔离

DIP 复用 HTTP 传输，但请求使用 `system="DIP"` 和独立 package revision。UniCareOS 不应
调用 `DRGGrouper` 或写入 `computed_drg_code`、`computed_adrg_code`、`computed_mdc_code`。
应增加独立 DIP result model、审计事件和回滚开关；在 DRG 替换完成前不要把 DIP 接入
`nhsa_drg_recompute`。

## 5. 切换顺序

1. `DRG_GROUPER_BACKEND=auto` 保持 OpenDRG 生产路径。
2. 配置 OpenCHS endpoint 和固定包身份，启用 shadow-only。
3. 对同一输入记录 OpenDRG/OpenCHS 的 DRG、ADRG、MDC、状态、reason 和包身份差异；
   仅保存哈希化租户/就诊标识，不保存病例明文。
4. 对每个差异完成业务判定：规则差异、字典差异、病例适配差异或预期差异。
5. 通过独立验证集、签名 registry、健康探针、超时和回滚演练后，按租户启用 canary。
6. canary 稳定后才将 backend allowlist 中的 OpenCHS 标记为 enforce；回滚只切换配置和
   包身份，不修改历史上报字段。

## 6. 已实现与验证边界（2026-09-19）

UniCareOS SDK 已实现 OpenCHS HTTP backend、factory 选择和 shadow；Data API 已接入
重算结果包身份检查和事件回调。上文描述的生产切换要求仍须逐项验收，不能以代码接入代替部署证明。

`openchs.config.validate` 由 CLI 预检与 DRG recompute worker 共用，worker 在导入
NATS/数据库会话模块前执行校验。校验覆盖必填包/字典身份、SHA-256 格式、生产日期、
HTTP(S) URL、有限正数超时和 shadow salt；直接构造 SDK backend 也校验 OpenCHS 配置。
这些均为本地配置检查，不证明远端包就绪、签名有效或生产链路可用。

旧输入的 `discharge_status="home"` 没有可追溯的编码体系，不再直接写入 OpenCHS 病例。
有来源的出院状态通过 `DRGGroupingInput.extra` 显式提供：

```python
{"openchs_discharge_status": {"code": "1", "system": "实际编码体系", "version": "实际版本"}}
```

缺省时省略该可选字段；提供不完整元数据时拒绝请求。编码体系及版本必须来自业务数据，
不得根据 `home` 推定。依赖该字段的规则仍由引擎按缺失信息处理。

跨仓回归使用当前 SDK 请求、OpenCHS 真实 Schema、包加载器和 DRG 执行器：

```bash
UNICARE_SDK_ROOT=/path/to/unicare-os/shared/sdk PYTHONPATH=scripts \
  python -m pytest -q tests/test_unicare_sdk_integration.py
```

测试使用合成研究包和进程内 HTTP transport，验证请求/结果兼容性、原缺陷复现以及生产
模式拒绝草稿包；未连接真实部署的 HTTP、PostgreSQL 或 NATS。worker 启动拒绝测试隔离
执行实际启动函数，未覆盖完整 worker 模块的 OTEL/工作流依赖加载。合成数据不计入独立金标准。

SDK 的 `raw_result.execution_mode` 来自客户端实际请求配置，服务响应不能将研究请求
重新标记为生产请求。SDK 也拒绝非 DRG 响应、未知状态、状态与分组编码矛盾以及错误类型的
原因码。Data API 回归覆盖“合法、非法、合法”三病例批次，确认第二条不能绕过门控，且
不覆盖第一条结果、不阻止第三条处理。当前门控不构成签名 registry 或生产发布审批证明。

Shadow factory 未配置事件回调时输出 `drg_grouper.shadow_diff` 结构化日志；配置回调时
发送 `drg.shadow_diff`。Data API 注入的回调只转发这一事件，不转发包含临床输入的
`drg.grouped`。回调异常只记录异常类型，不记录异常正文，也不改变主引擎结果。

SDK 的 `encounter_id_hash` 现在按 salt 和 `[tenant_id, encounter_id]` 的确定性 JSON
计算，避免不同租户的同名就诊记录获得相同哈希。该修改使旧的仅按 encounter_id 计算的
哈希失效；分析时应按 SDK 修订划分采集窗口，不能直接连接新旧哈希。租户仍存在于
NATS 路由和 envelope 中，哈希不代表事件完全匿名。

UniCareOS 已增加默认关闭的 PostgreSQL shadow Outbox（迁移 `030_drg_shadow_outbox`），
以及校验 JetStream PubAck 后才标记 delivered 的 relay。启用时使用明确的租户和
stream，worker 输入订阅也收窄到该租户；未启用时仍为 Core NATS/日志。
隔离 PostgreSQL/NATS 已验证失败重试、行锁、RLS、真实投递、消费者接收及崩溃重放去重。
详细配置见 UniCareOS `docs/guides/drg-shadow-outbox.md`。

该保证仅覆盖成功入队的 shadow 差异：入队失败仍保留主引擎结果，输入订阅仍是 Core
NATS。JetStream 去重窗口以外还需下游持久化去重；本轮没有执行生产迁移或启用生产配置。

## 本机真实 HTTP 研究联调（2026-09-19）

新增 `tests/test_unicare_workbook_http.py`，显式启用方式：

```bash
PYTHONPATH=scripts UNICARE_SDK_ROOT=/path/to/unicare-os/shared/sdk \
OPENCHS_LOOPBACK_TEST=1 python -m pytest -q tests/test_unicare_workbook_http.py
```

测试从固定来源哈希 `aae8c10f7a5bb5317898c5ef763b7beeec1d7f863da286269d4dc4dd186e2e1f`
的 XLSX 审计行构建全 MDC 研究包，监听 127.0.0.1 随机端口，用合成 J18.900 病例经
真实 HTTP 和 SDK 请求对照直接执行的 DRG、包哈希和研究模式。不是 MockTransport。
本轮该测试通过，SDK 导入产生 13 条既有弃用警告；未连接 PostgreSQL/NATS 或部署 worker。
测试依赖本地生成的 docs/rule-analysis/audit/rows.jsonl，不重新认证工作簿来源。

HTTP DRG 响应新增可选 hierarchy 对象，只包含执行器实际提供的 mdc/adrg；部分路径可为空。
DIP 响应禁止该字段。不从终末组编码推断父节点，也不伪造权重。UniCareOS SDK 已补齐
adrg_code/mdc_code 映射，并在 raw_result.hierarchy 保留明确层级；缺少 hierarchy 的旧响应
保持空字段兼容，不按组编码猜测。错误类型、未知键、空白或空值被拒绝。真实 HTTP 测试已
同时断言 SDK 的 MDC/ADRG 与执行器一致。production 请求在此研究环境继续返回 409。

SDK 定向回归 31 项通过；跨仓真实 HTTP、合成 SDK 和 HTTP 契约测试共 10 项、2 个子测试
通过（13 条既有弃用警告）。Data API 的 _write_computed 已直接映射这两个结果字段至
computed_adrg_code/computed_mdc_code，本轮仅做源码核验，没有实际 PostgreSQL 写入证明。
权重、CC/MCC 严重度、输入完整性及数据库/NATS 链路仍待后续验证。

## PostgreSQL/JetStream shadow 测试闭环（2026-09-19）

真实本机 HTTP 联调可加 `OPENCHS_SHADOW_PERSISTENCE_TEST=1`，同时显式提供
`DRG_SHADOW_TEST_DATABASE_URL`（postgresql+asyncpg）和 `DRG_SHADOW_TEST_NATS_URL`。
这些地址必须指向可创建/删除测试 schema、stream 的隔离实例。辅助实现见
`tests/workbook_shadow_support.py`，未设置开关时仅执行 HTTP/SDK 测试。

本轮使用随机命名、绑定 127.0.0.1 随机端口的 PostgreSQL 16 / NATS 2.10 容器：

- 全 MDC 研究包、真实 HTTP 和 SDK，得到 DRG=ES45、ADRG=ES4、MDC=MDCE。
- SDK ShadowDRGBackend 的 shadow 端调用真实 OpenCHS HTTP；主端为明确标记的
  synthetic-reference / TEST-BASELINE，不代表运行了 OpenDRG。
- 执行 UniCareOS 030/031 迁移的 SQL，使用真实 ShadowOutbox 入队，两次相同调用
  仅生成一条记录，保留 DRG/MDC/ADRG，payload 不含测试病例编码或明文就诊标识。
- ShadowRelay 获得真实 JetStream PubAck，Outbox 标记 delivered；真实 durable
  consumer 将 envelope 写入 PostgreSQL drg_shadow_audit 并 ACK。
- 停止消费者，绕过 Nats-Msg-Id 去重重新发布相同 envelope，重启后 ACK 到第二条消息，
  审计表仍只有一条记录且内容不变。

增强联调 1 项通过，13 条既有 SDK 弃用警告，耗时 12.17 秒。测试后清理 schema、stream
及本次容器。Python 依赖仅安装在 /tmp，使用 nats-py 2.12.0、asyncpg 0.31.0、
alembic 1.18.0、SQLAlchemy 2.0.54；未变更生产依赖或配置。

边界：使用隔离实例管理员连接，本项不证明非 BYPASSRLS 角色隔离；也未经过
process_entity_upserted_message / EncounterLoader 或真实 worker 输入订阅，未写
computed_*，没有验证真实 OpenDRG 结果或完成生产审批。DIP 独立持久化尚未接通。

## 真实重算入口研究模式验收（2026-09-19）

增强上述隔离联调，新增 `tests/workbook_recompute_support.py`，由持久化测试自动调用：

1. 在同一隔离 PostgreSQL schema 用真实 SemanticCoreBase 建测试表，并执行迁移 018
   的 computed_* 增列 SQL。此处不代表从空库执行了全部历史迁移。
2. 写入合成人口学、就诊、主诊断、结算和上报 DRG；真实 EncounterLoader 读取 J18.900，
   按就诊时点得到年龄 45。无诊断或加载失败不能通过本项断言。
3. 通过真实 Core NATS 发布/接收 entity_upserted，再调用实际
   process_entity_upserted_message；保留默认 build_grouper、EncounterLoader、重算 handler
   和 NatsEventSink，配置 openchs/research，调用真实本机 HTTP。
4. 从 PostgreSQL 回读：本租户 recompute_status=skipped，computed_drg/adrg/mdc 和
   drg_mismatch 为空；上报 DRG/ADRG/MDC 不变。事件中的另一个租户 snapshot 不修改该租户行。
5. 真实 NATS 收到 drg.recompute.skipped（openchs_not_production）和 completed，计数为
   computed=0/skipped=1/error=0/mismatch=0；tenant_id 与原始 causation_id 均核对。
6. 随后执行既有 shadow Outbox → JetStream → PostgreSQL 审计和重启重复消息去重。

增强测试 1 项通过，耗时 12.73 秒，16 条依赖警告；临时容器/schema/stream 已清理。
未启动完整 worker 进程及其自动订阅循环，输入消息由测试订阅后交给真实处理函数；
数据库连接是管理员角色，租户断言证明查询/更新过滤，不证明 RLS 权限隔离。
本项验证研究模式不能污染正式列，不是 OpenCHS production 正式落库成功证明。

## Shadow 非管理员角色与 RLS 验证（2026-09-19）

增强 `workbook_shadow_support.py`，Outbox、relay、消费者全部使用单独的 PostgreSQL
LOGIN NOSUPERUSER NOBYPASSRLS 角色，而非管理员加 WHERE 过滤。启动连接实际查询
current_user/rolsuper/rolbypassrls 并断言。仅授予 schema USAGE、Outbox SELECT/INSERT/UPDATE
以及 audit SELECT/INSERT。隔离实例管理员只负责 DDL、测试种子与最终核验。

`tests/workbook_shadow_rls_support.py` 在实际交付、重启去重通过后验证：

- 两张表 ENABLE/FORCE RLS 已生效；数据库中有本租户和外租户两份记录。
- 未绑定租户时读到 0 行；绑定本租户时读到 1 行，显式外租户查询为 0。
- 外租户 UPDATE 影响 0 行；跨租户 INSERT 和修改 tenant_id 被 WITH CHECK 拒绝。
- audit UPDATE/DELETE 被表权限拒绝；以上拒绝均检查 SQLSTATE 42501。
- 同一会话提交后开启新事务，仍未绑定时查询为 0，SET LOCAL 没有泄漏。
- 管理员回读确认两租户记录保留且无意外更新。

全链隔离测试 1 项通过，12.32 秒，16 条依赖警告。包含既有真实 HTTP、重算研究门控、
Outbox/JetStream、持久化消费者重启去重。角色、schema、stream、临时容器均已清理。

本结果取代上一节仅针对 shadow 的管理员角色限制；semantic_core 重算测试仍使用
管理员连接，不证明其 RLS。两张 shadow 表基于 app.current_tenant_id 的策略依赖服务
可信设置租户上下文；共享应用角色能设置该 GUC，不能据此声称数据库凭据泄露后的
租户隔离。当前测试实例使用本机 trust 登录，也未验证部署环境的认证/TLS。
