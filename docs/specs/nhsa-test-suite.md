# NHSA 一键隔离测试

入口：`scripts/run_nhsa_test_suite.py`。创建全新数据库、消息流与 Temporal namespace，
自行生成合成包、来源身份、签名和完整清单，运行完整验收，再清理本次容器与网络。
始终 `test_only=true`、`production_ready=false`。

## 前置条件

- Linux、可用 Docker daemon；测试服务仅发布到本机回环地址。
- 显式 UniCareOS checkout，包含本轮 NHSA/DIP 集成与独立 `shared/sdk` checkout 的改动。
- 本地已有配套 data-api 运行镜像。入口将传入标签解析为不可变 image ID 并写入报告。
- 控制端 Python 使用配套 data-api 开发环境，含 asyncpg、SQLAlchemy、alembic、nats-py、
  cryptography、httpx、pydantic、jsonschema，以及其 SDK 依赖。CI 的单元测试另需 FastAPI。
- `postgres:16-alpine`、`nats:2.10-alpine`、`temporalio/auto-setup:1.25.2` 可由 Docker 获取；
  离线 runner 应预拉取。Temporal 可通过 `--temporal-image` 指定固定镜像摘要。

不需要预先运行数据库、NATS、Temporal 或 worker。该入口不负责构建 UniCareOS 镜像、
安装宿主 Python 环境或准备私有 checkout，这些属于测试 runner 的预配置。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=scripts:tests \
  /path/to/test-python scripts/run_nhsa_test_suite.py \
  --output /tmp/nhsa-new-run \
  --unicare /path/to/unicare-os \
  --image unicare/data-api@sha256:YOUR_IMAGE_DIGEST
```

输出目录必须不存在；测试证据目录权限为 0700。可重复 `--deps /path/to/dependencies`
扩展控制端依赖路径。完整过程依次执行：

1. 新建 PostgreSQL/NATS、合成 A/B 包和完整 DIP worker，验证重启、升级、回滚与版本路由。
2. 执行 source Outbox migration 和事务/租户权限检查。
3. 用实际 ORM 创建测试 NHSA 表、测试 RLS，验证真实 activity 同事务提交与回滚。
4. 创建独立 Docker 网络和 PostgreSQL 支持的 Temporal，等待 default namespace 就绪。
5. 新鲜签名来源自动提交，完成 HTTP 正常、回滚、超时、提交后进程恢复四项全链路验收。
6. 保存汇总，删除只属于本次运行标签的容器和网络，保留本地证据。

本次清理以 `suite-owner.json`、输出路径及容器标签共同定位，删除前再次检查标签。
失败也进入清理；SIGTERM 触发异常清理。宿主强制终止、断电等情况下，可幂等补清理：

```bash
python scripts/run_nhsa_test_suite.py --output /tmp/nhsa-new-run --cleanup-only
```

`summary.json` 同时记录验收状态和 cleanup 状态。内部各阶段完整日志、源快照、
测试部署配置与签名材料只留在本地私有目录；不要将整个目录作为公开 CI artifact。
NHSA 表采用实际 ORM 建表，不能视为生产迁移验收；Policy 保持 off。

## CI

当前 `origin` 是 Gitee。此前 GitHub workflow 文件不能作为 Gitee CI 已接线的证据。
统一执行入口为 `scripts/run_nhsa_ci.py`，可用于 Gitee 关联流水线的命令步骤：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=scripts:tests \
  /path/to/test-python scripts/run_nhsa_ci.py \
  --output /tmp/nhsa-ci-unique-run \
  --unicare /path/to/unicare-os \
  --image unicare/data-api@sha256:YOUR_IMAGE_DIGEST
```

该入口先运行固定回归集（不接受零用例或 skipped），再从空环境运行验收，最后再次幂等
清理。任一用例失败、场景缺失、签名/重试/审计证据失败或清理失败都返回非零退出码。
`ci-summary.json` 包含单元测试计数、四场景结果、清理状态、三个 checkout 的 HEAD/dirty、
控制端 Python/依赖版本、运行镜像 ID 和验收报告哈希。dirty 明确表示工作区版本，
这些记录不能替代完整源码锁定或已发布提交。

流水线只归档 `ci-summary.json`。需要异常补清理时，对其下的 `acceptance` 目录执行
`run_nhsa_test_suite.py --cleanup-only`。原始快照、worker-env、私有日志不应上传。

`.github/workflows/nhsa-test.yml` 仅作为可选 GitHub 镜像适配器保留，调用同一入口，
使用 `[self-hosted, linux, nhsa-test]` runner，支持 `workflow_dispatch` 和 `always()` 补清理。
本地没有已配置的 Gitee runner/流水线管理接口；未自动创建远端流水线或推送代码。

这是 CI 配置交付；远端运行记录须在已配置的 runner 上触发后取得，不能用本地通过替代。
仓库及 SDK 中尚未提交的依赖改动必须一并交付给 runner，不能只复制 OpenCHS workflow。

## 本地空环境验收证据（2026-09-20）

报告：`/tmp/openchs-nhsa-clean-suite-20260920-2/summary.json`。
SHA-256：`ffc72a527d69cda0b4b23ebdd557160920d3613d4528cf149ebd8dbead7026f6`。
`status=passed`、`cleanup=passed`；四项 HTTP 恢复场景均通过，各有一条持久审计。
恢复报告 SHA-256：`34edf1766232e823643e9549e25345f8ca741598248c5cf640434cd0c068aa89`。
整个过程没有复用此前保留的 NHSA 数据库、NATS 或 Temporal。

首跑 `/tmp/openchs-nhsa-clean-suite-20260920-1/summary.json` 在 Temporal 健康检查处失败，
并验证了失败后的自动清理。原因是镜像实际监听容器地址，旧检查使用容器内 127.0.0.1；
已改为容器实际地址上的 default namespace describe，二次空环境运行通过。

七个针对性模块共 43 项单元测试通过；Python 语法、workflow YAML 与 artifact 范围、
`git diff --check` 通过。远端 GitHub Actions 未触发，尚无远端 runner 执行证据。

统一 CI 命令入口在 2026-09-20 的本地执行报告：
`/tmp/openchs-nhsa-ci-20260920-1/ci-summary.json`，
SHA-256 `17366b33e0bcf1783d8902129ec2fc6da7d1e4feb27acc78dcdf8ec5dfce0060`。
46 项回归通过、skipped=0，四个全链路场景通过、cleanup=passed。
报告明确 `execution_origin=command_runner`、`hosted_ci_verified=false`，三个 checkout
均 dirty=true；这证明当前工作区经统一 CI 命令验收，不证明远端代码或远端流水线已交付。
