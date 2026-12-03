# NHSA 自建 Jenkins 测试 CI

用途：没有现成 CI 时，在测试主机上运行单执行器 Jenkins。默认只监听
`127.0.0.1:18089`，禁止匿名读取、禁止自主注册，不启用远程 agent 端口。
通过 SSH 端口转发访问 UI。Docker socket 仅用于本机测试容器编排：拥有该 Jenkins
管理员账号即拥有执行主机测试命令的能力，因此不能开放匿名构建或接受不可信 PR。

## 部署

准备独立运行目录，权限 0700，内含：

- `admin-password`：随机密码，权限必须为 0600，不放进 Git。
- `sources/openchs`、`sources/unicare`：干净且固定提交的源码副本。
- `sources/unicare/shared/sdk`、`sources/unicare/shared/contracts`：对应 gitlink 的副本。
- `source-lock.json`：以上四个仓库的完整提交号，key 为 openchs/unicare/sdk/contracts。
- `home/`、`runs/`：Jenkins 状态和每次构建的私有验收输出。

```bash
python ops/ci/jenkins/start.py \
  --runtime /private/nhsa-ci \
  --python /path/to/python-environment/bin/python \
  --python-root /path/to/python-environment-root \
  --deps /path/to/extra-test-deps \
  --data-image sha256:PINNED_DATA_API_IMAGE
```

宿主 Docker 和官方 Jenkins LTS 镜像需先就绪，start.py 将镜像解析为固定 ID。
控制端 Python 和测试依赖使用前面一键验收已验证的环境。容器以当前用户 UID/GID
运行，只附加 Docker socket 所属组。源码和依赖只读挂载；不挂载 Git SSH 私钥。
`--restart unless-stopped` 保留服务，home 必须放在需保留的磁盘上。
本次现场演示目录位于 `/tmp`，重启保留与系统临时目录清理策略须区别对待。

`service.json` 保存 URL、容器 ID、固定源码版本和镜像 ID，不包含密码。
初始管理员为 `nhsa-admin`。凭据从私有文件读取，不通过命令行或日志打印。
init.groovy 使用 Jenkins core 创建 freestyle job，无需额外 SCM/pipeline 插件。

## 构建和验收

```bash
python ops/ci/jenkins/verify_build.py --runtime /private/nhsa-ci
```

此命令验证匿名 API 访问被拒绝，使用会话及 CSRF crumb 触发真实构建，等待 Jenkins
返回 SUCCESS，再下载归档的 `ci-summary.json`，核对固定提交、干净工作区、零跳过、
四个场景和清理结果。输出 `jenkins-build-report.json`，包含 build number、URL、摘要哈希。
失败 console 只保存在私有运行目录。每次任务串行执行，保留最多 10 条／14 天构建记录。

任务调用已有 `scripts/run_nhsa_ci.py`，每次从新建 PostgreSQL/NATS/Temporal 开始验收，
结束自动清理；归档仅包含摘要，不上传病例、worker-env 或凭据。
摘要内部的 `execution_origin=command_runner` 是子进程自身报告；Jenkins 构建与 artifact
回读证据在外层报告单独标记 `self_hosted_ci_verified=true`，不能仅改布尔值伪造 CI 验收。

## Gitee 边界

首轮来源是已发布并核对的 Gitee 提交的本地只读副本，构建不需要个人 Git 私钥。
这是自建 Jenkins CI，**不是 Gitee 托管流水线**，不自动注册 webhook、不触发 push 构建。
更新源代码时，由可信部署步骤从 Gitee 拉取新版本、核对所有 gitlink，形成新的锁定副本，
再更新 CI。自动同步需后续配置专用只读 deploy key 或已有安全凭据管理，不复制个人私钥。

所有结果仅为 test，`production_ready=false`。本地启用 CI 不改变临床审批与生产放行状态。

## 2026-09-20 实测记录

本机服务 `openchs-nhsa-jenkins` 已启动，首条 `nhsa-test-acceptance #1` 为 SUCCESS：
46 项测试零跳过，baseline / rollback / timeout / crash 四个场景通过；
每个场景持久审计均为一条，重试 UUID 稳定，测试来源签名及清单校验通过。
匿名 API 被拒绝，测试容器清理通过。Jenkins 重启后，认证读取同一构建与归档哈希一致。
具体提交、镜像 ID 与结果保存在 `acceptance-20260920.json`。

运行目录：`/tmp/nhsa-jenkins-20260920`；密码文件为其中的 `admin-password`（0600）。
使用 SSH 转发本机 18089 端口后，以 `nhsa-admin` 登录。
停止／恢复：`docker stop openchs-nhsa-jenkins`／`docker start openchs-nhsa-jenkins`。
本次镜像通过 `docker.m.daocloud.io/jenkins/jenkins:lts-jdk21` 下载，运行时固定为报告中的镜像 ID。
该记录证明自建 CI 的实际执行；自动拉取 Gitee 和 push webhook 尚未接入。
