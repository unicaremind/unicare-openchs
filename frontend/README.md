# OpenCHS 分组工作台

React + Next.js App Router + TypeScript 的第一版研究前端。提供病例录入、固定规则包绑定、真实 DRG/DIP 分组结果、执行路径、源文件坐标/哈希和原始结果查看。一个后端进程对应一个固定规则包，页面显示该包所属系统；切换 DRG/DIP 需要切换后端配置并刷新规则包。

## 本地运行

在仓库根目录启动已有 Python HTTP 服务，传入已构建且能通过加载校验的完整规则包目录：

```bash
PYTHONPATH=scripts python scripts/openchs_http.py /absolute/path/to/package --host 127.0.0.1 --port 8080
```

若规则包需要事实提供器，按包要求传入 `--fact-provider`。本仓库的 `candidate_review_bundle` 不能直接作为可执行规则包。

使用 Node.js 22 或以上版本，在 `frontend/` 目录运行：

```bash
npm ci
cp .env.example .env.local
npm run dev
```

浏览器访问 `http://127.0.0.1:3000`。可在 `.env.local` 设置 `OPENCHS_API_URL` 指向已启动的 Python 服务；该配置只在服务器端使用。默认监听回环地址。当前没有用户认证与多租户会话，定位为本地研究工作台。

## 执行约定

- 浏览器通过同源 `/api/package` 读取 Python `/v1/package` 的已加载快照元数据。
- `/api/group` 校验输入并固定 `mode=research`，随后调用现有 Python `/v1/group`；客户端无法选择后端 URL 或规则包磁盘路径。
- 请求携带包哈希、修订与诊断/操作字典身份。Python 再次校验绑定；前端网关验证返回结果的包身份和执行模式。
- 未勾选“列表完整”时空列表表示未知；勾选后表示确认无记录。保留重复编码，不裁剪或自动替换编码，不把日龄推算为周岁。
- 分组失败、信息不足、歧义和基础设施故障分别显示。路径最多请求 200 条，截断时明确提示决定事件可能不完整。
- 不保存病例历史、不写入浏览器存储，请求和响应使用 `no-store`。编辑病例后清除旧结果，避免结果与输入错配。
- `production_ready` 是包声明；`production_admitted` 是后端准入结果；工作台始终只执行研究模式。

## 验证

```bash
npm run typecheck
npm test
npm run build
npx playwright install chromium
npm run test:e2e
```

浏览器测试自动启动临时合成 DIP 包的真实 Python 引擎和 Next.js 服务（端口 18080 / 13000），运行后销毁临时规则包。Python 需安装根目录 `requirements-dev.txt` 中的依赖；可以用 `OPENCHS_TEST_PYTHON` 指定解释器。测试中的 `synthetic-group` 仅为工程验证，不是业务金标准。截图保存在忽略跟踪的 `test-results/`。

Linux 环境还需具备 Chromium 的系统依赖和中文字体；缺失时可按 Playwright 的 `install-deps chromium` 提示补齐。仓库锁定了开发用 Node 24，`npm run` 会使用该本地运行时。

首版验证：Next.js 优化构建、类型检查、5 项前端契约测试、2 项浏览器测试通过；Python HTTP/契约/生产准入相关测试共 19 项与 12 项子测试通过。浏览器成功路径使用临时合成规则包调用真实引擎，另覆盖移动端和后端不可用场景。

后续工作：编码字典检索、批量任务、规则目录浏览和独立的认证/权限接入。
