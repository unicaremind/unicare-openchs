# NHSA/DIP 测试版本交付（2026-09-20）

本次在 `/tmp/nhsa-delivery-20260920` 创建独立 Git 副本，选择相关文件形成提交；
没有更改原工作区的分支、索引和其他未提交文件。后续已向远端发布交付分支，见发布回执。
范围是 test 验收，`production_ready=false`。

| 仓库 | 固定提交 |
| --- | --- |
| OpenCHS | `c073dbbe4dbfaf7c8faf590f71b26cd6869f8d36` |
| UniCareOS | `19de17dab05988528d611cc57a00c2194b460f7f` |
| SDK | `aaf68909ba943dc8123ad4f80e41341b1464db2a` |
| Contracts | `e673fc20faae0bdf4c1b7372f1ff34b8d91a906d` |

Contracts 是额外发现的必需依赖：`schemas/dip_shadow_models.py` 原先未提交。
UniCareOS 提交中的 `shared/sdk`、`shared/contracts` gitlink 已指向上面的配套提交。
原 checkout 中的 Policy、ClickHouse、CIEL 应用改动不包含在交付中。
例外是 `034_openmrs_candidate_json.py`：它是既有 `035_dip_submission_outbox` 的
Alembic 前置节点，为保持迁移链完整而包含；这不是 CIEL 功能交付或生产迁移授权。

## 文件和离线交付

目录中 `delivery-lock.json` 记录每个仓库的基线、提交、选择的文件及 SHA-256，
并记录四个增量 `*.bundle` 的 SHA-256。每个 bundle 已通过 `git bundle verify`。
增量 bundle 要求接收仓库已有 lock 中的 `requires_base` 提交，不能作为空仓库完整历史。

在各仓库获取本地交付引用的命令模板：

```bash
git fetch /tmp/nhsa-delivery-20260920/NAME.bundle \
  refs/heads/nhsa-test-delivery-20260920:refs/heads/nhsa-test-delivery-20260920
```

接收后先审阅差异；合并/发布顺序为 Contracts、SDK、UniCareOS、OpenCHS。
发布 UniCareOS 父仓库前，必须保证远端可获取两个子模块提交。
正常合并和非 force push，不能用工作区复制覆盖其他改动。
bundle 保留本地；配套提交已发布到远端交付分支，Gitee CI 尚未绑定。

## 验收

固定版本验收从隔离副本的 `openchs/scripts/run_nhsa_ci.py` 启动，
使用同目录 `unicare`（含 SDK 和 Contracts）以及已验证的 data-api 镜像。
报告保存于 `/tmp/nhsa-delivery-20260920/ci-run/ci-summary.json`。
完整结果以该报告为准；上面的提交与后续本地交付说明文件属于不同产物，
本说明不在已经冻结的 OpenCHS 提交内，避免将文档更新误当作验收源码变更。

已完成：46 项回归通过、零跳过，四个 HTTP/恢复场景通过，cleanup=passed。
四个隔离 checkout 验收后均 clean，原工作区其他未提交改动没有被带入验收。
CI 报告 SHA-256：`581342098dafaaee5c0067da563e4bd82fe4a3f9d279c1613c1c011f31da2986`。
发布前 delivery-lock SHA-256：`60afaab4e36c673d951ddb50c0818d3f56c8ce83587d2ee9870ad3b66d09369c`。
这是固定提交的本地验收，`hosted_ci_verified=false`。

## Gitee 发布回执（2026-09-20）

四个仓库已按 Contracts → SDK → UniCareOS → OpenCHS 非强制推送到
`nhsa-test-delivery-20260920` 分支，提交号与上表一致。
逐一通过 `git ls-remote --exit-code origin refs/heads/nhsa-test-delivery-20260920`
核对远端 HEAD；UniCareOS 的两个 gitlink 与远端 SDK/Contracts HEAD 一致。
现有 `feature_platform`、`release`、`master` 未修改，也没有执行生产部署。

回执：`/tmp/nhsa-delivery-20260920/publish-report.json`，
SHA-256 `2d5c8d49e9c26c87f97a67f7c54aba23ac9cb4eea68c6c2867de3d8f7bf4fd48`。
更新后 lock SHA-256：`80bb80a4264af0a548e21492149f6295730e4216f312c1190f3dd3c892d06218`，
`publish_status=remote_delivery_branches_verified`。

后续集成到目标主分支需要处理其新增提交并重新验收，不能沿用交付分支结果声称集成通过。
当前工具未提供 Gitee 流水线/runner 管理接口，仓库中亦未找到对应配置，
因此没有远端 CI run ID，`hosted_ci_verified=false` 保持不变。

## 目标分支集成完成（2026-09-20）

在隔离副本中合并远端后续历史并重新验收，随后按依赖顺序非强制推送。
此前交付分支保留原提交，目标分支最终版本如下，均已通过远端 HEAD 回读验证：

| 仓库 | 目标分支 | 集成提交 |
| --- | --- | --- |
| Contracts | feature_platform | `dee9f640072a3c2c8f4ed9c6323f0bfd1d535ac2` |
| SDK | release | `26cf418386f3aaa2daccab57e9adafdde0953989` |
| UniCareOS | feature_platform | `f6a2b0f7d94958e79cf8488a75bc92016982f7b0` |
| OpenCHS | feature_platform | `c073dbbe4dbfaf7c8faf590f71b26cd6869f8d36` |

源码没有内容冲突；父仓库的两个 gitlink 冲突通过指向含双方历史的子模块合并提交解决。
交付差异 `git diff --check` 通过。上游原有 13 个测试文件末尾空行告警未修改。
原始开发工作区及未提交改动保持原样；隔离副本四个仓库均 clean。

最终提交的验收：46 项回归、零跳过；四个真实 HTTP/恢复场景通过、cleanup=passed；
另有 75 项 SDK DIP/DRG 客户端测试及 SDK kernel isolation、unicare_kernel boundary 两项扫描通过。
这些是本次范围的验证，不表示全仓库 architecture-guard/托管 CI job 已运行。

验收报告：`/tmp/nhsa-delivery-20260920/integration-final-ci/ci-summary.json`，
SHA-256 `aa4f96f06155e863da464a40a557d1ec9f46111a2e517fec88c1afa4dd02eeae`。
目标分支回执：`/tmp/nhsa-delivery-20260920/integration-publish-report.json`，
SHA-256 `a03d1bd7ee28d2af5d2770b5a8ba8a51c7837f398b86335ef6cfd045baa8c91c`。
父仓库引用与远端子模块 HEAD 完全一致。`production_ready=false`、`hosted_ci_verified=false`。
