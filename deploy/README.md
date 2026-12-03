# OpenCHS 交付边界

OpenCHS 发布两个独立制品：`openchs-api` 是无界面的 Python 分组服务，`openchs-web` 是 React/Next.js 研究工作台。

开源部署使用 `compose.community.yaml`，同时启动 API 和工作台。规则包通过 `OPENCHS_PACKAGE_DIR` 以只读目录挂载；它必须是已经通过加载校验的可执行规则包。工作台只在服务端使用 `OPENCHS_API_URL`，浏览器不能选择后端地址或规则包路径。

UniCareOS 使用 `compose.unicare.yaml`，只部署 API。UniCareOS 的 SDK 或业务服务调用 API；身份认证、租户、业务持久化、Outbox、审计和工作流仍由 UniCareOS 负责。不要把 `frontend/` 复制进 UniCareOS，也不要让 UniCareOS 调用 Next.js 的 `/api/*` 路由。

UniCareOS 发布前必须把 API 镜像固定到已验证的 registry digest，并把规则包 revision、artifact hash、诊断/操作字典系统和版本写入对应的 `UNICARE_OPENCHS_*` 配置。镜像 digest、规则包身份和 API 契约必须作为一个可回滚发布单元保存。

仓库里还有一组只服务 UniCareOS 的 DIP/NHSA 集成与验收工具（16 个脚本、18 个测试文件、`nhsa-test.yml` 与 Jenkins 验收），清单见 `deploy/unicare-integration-manifest.json`。它们会 import 或驱动 unicare-os（`domain.*`、`unicare_sdk`、data_api `app.*`），不属于社区引擎，也不打进 API 镜像（见 `.dockerignore`）。`tests/test_unicare_integration_boundary.py` 保证清单外的引擎代码不依赖 unicare-os、也不依赖这些脚本。这组文件会随 UniCare DRG 产品线仓库整体迁出。

```sh
# 开源本地部署
OPENCHS_PACKAGE_DIR=/absolute/path/to/package \
  docker compose -f deploy/compose.community.yaml up --build

# UniCareOS 无界面部署（示例变量必须替换为已验证值）
docker compose --env-file deploy/.env.example \
  -f deploy/compose.unicare.yaml config
```

当前分组服务的生产准入仍由规则包和独立证据决定；构建镜像或通过接口契约测试不等于生产授权。
