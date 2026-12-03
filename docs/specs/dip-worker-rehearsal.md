# DIP worker 测试部署

后续已增加可选 v3 版本专属通道和源输入事务 Outbox；最新七阶段实例及接线说明见
[版本分流与输入事务 Outbox](dip-release-routing-and-input-outbox.md)。本文的 v2 记录保留
作为共享通道行为的历史证据，v2 模式仍可复现。

部署、检查及提交脚本在独立测试容器中验证完整 UniCareOS DIP worker，使用合成包和临时 Ed25519
测试签名。`production_ready=false`、独立业务 golden cases 为 0；不能用于医保结算。

## 复现

需要 Docker、已准备好 DIP SDK/worker/032 与 033 migration 的 UniCareOS checkout、
Python 依赖（asyncpg、nats-py、alembic、httpx、cryptography 及现有 OpenCHS 依赖），
以及具有 Data API 完整运行依赖的容器镜像。脚本不安装依赖或修改现有环境。
以下为本机已验证的命令；每次使用全新的输出目录：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=scripts \
  python \
  scripts/run_dip_worker_rehearsal.py \
  --unicare <unicare-os-dir> \
  --output /tmp/my-dip-worker-rehearsal \
  --deps /tmp/openchs-shadow-test-deps \
  --container-processes --keep
```

`--image` 默认 `unicare/data-api:latest`，启动时解析并记录实际 image ID，运行使用该 ID。
本次验证为 `sha256:4e95ba9706b428e323ddbed4aaf45b2dbe4369a977025da89694d8e9ac47ca94`。
源码以只读 bind mount 提供，不是不可变生产构建。镜像自带的 Data API HTTP 健康检查
不适用于专用 worker，因此关闭；验收检查真实 HTTP、输入 ACK、outbox 与审计提交。

输出目录权限 0700，JSON 文件 0600；私钥仅在签名时存在于内存。`worker-env.json`
含测试 HMAC salt，不要公开。签名有效一小时；过期后重新创建演练实例，不得绕过门禁。
脚本从少量明确环境变量构造进程环境，不读取生产 `.env`。

不带 `--keep` 时退出后清理本次资源。`--keep` 只允许容器模式，因为宿主机子进程可能
被命令执行环境回收。保留资源的名称、端口和签名有效期见输出目录 `deployment.json`。

## 独立复查与清理

在部署命令结束后执行以下命令。它使用非超级权限应用角色发送一条新合成消息，检查
持久化审计、包身份、research 模式、输入 ACK、历史未修改，写入 `retained-check.json`。
检查命令会新增一条测试审计记录；可重复执行。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=scripts \
  python \
  scripts/check_dip_worker_rehearsal.py \
  --unicare <unicare-os-dir> \
  --output /tmp/my-dip-worker-rehearsal \
  --deps /tmp/openchs-shadow-test-deps
```

复查现在调用独立 `submit_dip_shadow.py` 进程，经 SDK producer 提交 v2 消息，再通过
无超级权限应用角色核对落库结果；不是在检查脚本里直接构造 NATS 消息。

清理只操作 manifest 中且 `openchs.test_rehearsal` 标签匹配输出目录的容器；先校验所有
容器归属，再停止、删除。不会根据历史 PID 杀进程，保留报告与签名文件供检查。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=scripts \
  python \
  scripts/check_dip_worker_rehearsal.py \
  --output /tmp/my-dip-worker-rehearsal --stop
```

## 明确病例输入的提交入口

新 SDK `unicare_sdk.data.semantics.dip_shadow_submit.DIPShadowSubmitter` 提供
`prepare()` / `publish()`，`scripts/submit_dip_shadow.py` 是实际命令行调用入口。
它接收调用方已规范化的病例，不读取 DRG 加载器、不填年龄/性别/出院方式默认值，
保留 `procedures_complete=false` 等不完整标记。业务系统到这些字段的映射和调用授权
仍由接入方负责；本次没有连接 HIS 或真实临床数据库。

请求文件格式（下例仅为合成输入，每个不同病例或版本使用新的 UUID）：

```json
{
  "request_id": "649765bb-9e78-438e-a615-425d081bb41c",
  "encounter_id": "SYNTHETIC-ENCOUNTER",
  "case": {"principal_diagnosis": "A09.0", "procedures_complete": false}
}
```

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=scripts \
  python \
  scripts/submit_dip_shadow.py \
  --unicare <unicare-os-dir> \
  --worker-env /tmp/my-dip-worker-rehearsal/A/worker-env.json \
  --request /tmp/dip-request.json \
  --tenant '<deployment.json 中的 tenant>' \
  --deps /tmp/openchs-shadow-test-deps
```

提交前校验测试签名、租户、UUID、大小、契约和版本绑定；输入文件拒绝重复 JSON 键。
只有 stream 为 file、精确包含租户 subject、允许 PubAck 且确认 stream/sequence 正确，
才返回 `status=queued`。无 core NATS 降级。超时返回 `not_confirmed`，不能据此断言
消息未入队；保留相同请求及 UUID 重试，不能把同一 UUID 用于不同病例。业务调用方在
获得 PubAck 前自行保管重试输入，尚未接入其业务事务 outbox。`queued` 不等于已分组。

## v2 版本绑定及积压恢复

输入事件类型仍为 `dip.shadow.requested`，新增 `schema_version=v2` 契约。
`payload.release` 固定 registry 修订、包修订、包哈希及十项签名配置的 SHA-256。
worker 使用启动时验签得到的配置快照核对绑定，核对在 HTTP 分组之前进行。
错误版本不调用引擎、不写 outbox、不 ACK；durable consumer 会 NAK 重投。

v1 契约仍保留，旧的独立 handler 测试可显式使用无绑定模式；签名 worker 启动路径
强制要求 v2，不能切回无绑定模式。**不能从升级时的当前配置推断旧 v1 消息原本的版本**，
所以不做自动 upcast。历史 v1 积压需核实原始版本后由接入方显式迁移，不能直接改成
当前包或清空原消息。`max_ack_pending=1` 下错误版本会阻塞后续输入；当前策略是保留
消息并恢复匹配版本，尚无自动多版本分流、隔离队列或操作台处置流程。

2026-09-19 的 `/tmp/openchs-dip-bound-input-20260919/report.json` 实测六阶段通过：

| 阶段 | ACK 序号 | 审计条数 |
| --- | --- | --- |
| A 启动 | 1 | 1 |
| A 强制重启、原消息重放 | 2 | 1 |
| 升级 B | 3 | 2 |
| 回滚 A | 4 | 3 |
| A 积压交给 B，至少发生一次重投 | 4 | 3 |
| 恢复 A，原积压成功处理 | 5 | 4 |

随后独立 CLI 复查审计 4→5、ACK 6，历史不变，见同目录 `retained-check.json`。
该运行 A 签名到 2026-09-19 13:50:36 UTC（北京时间 21:50:36）过期。
签名/入口/提交单元测试 20 项、31 子测试通过；真实 RLS/Outbox/JetStream 回归
1 项通过（4.40 秒，1 条警告）。全部病例为合成输入。

## 证据边界

- 测试验证完整 worker 进程重启与真实消息链；未验证主机重启、自启动、数据库或
  JetStream 容器重建后的数据恢复。测试基础设施数据随容器清理丢失。
- v2 已验证不匹配版本拒绝处理及回滚恢复；可选 v3 新增版本分流，错误消息隔离尚未实现。
- A 重启明确使用 SIGKILL；其他停止最多等待 5 秒，此后 Docker 可强制终止。
  本演练不证明优雅排空。
- PostgreSQL 端口仅绑定 localhost、使用 trust 测试认证；运行容器使用 host 网络。
  未验证部署 TLS、生产身份认证或 OTLP collector 接收。
- SDK producer、明确病例文件提交入口、事务 Outbox 适配及源 relay 常驻调度已联调，
  真实业务服务的写入调用尚未接入；显式字段适配见 [源 relay 运行说明](dip-source-relay-runtime.md)。
  签名确认测试配置绑定，不能替代
  独立业务 golden cases、正式语义审批、生产信任根或生产部署授权。
