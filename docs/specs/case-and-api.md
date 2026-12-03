# MedicalCase 与 API 契约

机器契约：

- [病例](../../schemas/medical-case.schema.json)
- [统一请求](../../schemas/group-request.schema.json)
- [统一结果](../../schemas/group-result.schema.json)
- [规则包](../../schemas/rule-package.schema.json)

这些是 JSON Schema Draft 2020-12 文件，`https://openchs.local/schemas/` 仅是离线解析标识，不是已部署的网站。验证必须启用 date format 检查，引用通过本地 registry 解析，不依赖联网。

## 输入与标准化

省略/null 表示未知；诊断/操作空数组表示该列表确认无记录。procedures_complete 省略按 false 处理；JSON Schema 的 default 是注解，不会自动填值。为 true 时主要操作字段必须显式存在（允许 null），其他操作必须是数组。

2026-09-16：新增可选布尔字段 `diagnoses_complete`，允许显式表达其他诊断仅部分已知。
false 时，即使 secondary_diagnoses 是非空或空数组，也不能据此证明阴性；已知成员
仍可证明阳性。true 时必须提供 secondary_diagnoses 数组（可为空），null/缺省列表
与 true 的组合拒绝。省略该标记时兼容旧研究输入：数组视为完整，null/缺省为未知。
医院 adapter 若只能提供部分诊断，必须显式传 false，不能依赖兼容默认值。

此字段属于当前草案 Case 契约的向后兼容扩展，并非生产版本签发。私有派生字段
all_diagnoses_complete/secondary_diagnoses_complete 由 adapter 生成，不接受请求覆盖。
显式 false 导致的未知报告 `/case/diagnoses_complete`；列表还缺失时同时报告
`/case/secondary_diagnoses`。CC/MCC、诊断列表匹配与字典后代匹配共用此完整性状态。

诊断/操作字典标识和版本在 canonical case 中必填。医院接口 adapter 可从固定配置注入，但必须记录注入来源，不能猜版本。

已知诊断／操作编码必须为 1–128 字符且不含任何空白（包括末尾换行），不通过裁剪输入修复；Schema 使用绝对字符串结束检查，避免 `$` 接受最后一个换行之前的匹配。

每个编码保留原字符串、主次位置和索引，规范化副本仅做经批准的转换。重复编码允许输入，不在入口去重；成员谓词与计数谓词分别处理。当前清单未证明需要独立操作时间/次数字段，因此暂不强制新增；`length` 的正式计数口径确定前禁止启用该规则的生产编译。

all_diagnoses/all_procedures 为派生视图，不允许客户端传入。一个列表 unknown 时，联合视图保留已知成员与完整性位，而不是将整个列表清空。阳性存在性可被已知成员证明，阴性需要完整数据。

NL/XSRTL/XSRTZ/XB 到统一模型的映射由版本化 adapter 承担。不能用 age_days/365 粗略计算周岁；年龄/日龄的参考时点必须固定。跨字段一致性和 extension 注册类型由语义 validator 检查，JSON Schema 不承担无法表达的日期推导。

discharge_status 有值时同时要求代码表标识和版本。extensions 必须使用 `namespace.field` 键；未注册扩展可以保留，规则不可读取。

## 接口行为

| 入口 | system 行为 | 结果 |
|---|---|---|
| POST /v1/group | 必填 DRG/DIP | 固定规则包结果 |
| POST /v1/drg/group、/explain | adapter 注入 DRG；显式冲突报 422 | 同一分组执行 |
| POST /v1/dip/group、/explain | adapter 注入 DIP；显式冲突报 422 | 同一分组执行 |

专属入口先适配为统一请求再验证。group 与 explain 的 group/status/包哈希一致；explain 只扩展 trace。统一请求允许传 region/care_setting/package_revision，不指定时只能在候选唯一时解析成功。

- 422：JSON 类型、未知字段、路由冲突。
- 404：系统/规则版本或明确修订不存在。
- 409：版本候选不唯一、指定包尚未验证或不适用于目标范围。
- 200：执行完成，业务状态见 Schema；invalid_input 用于通过结构验证后的病例逻辑矛盾。
- 5xx：运行故障；不能转换成 ungrouped。

非 grouped 的 group 必须 null。unknown/skipped 的 trace.matched 必须 null；不可用 false 混淆。trace_truncated 必填。大追踪截断优先保留命中/unknown 事件；若仍不足，必须披露决定事件不完整，见[trace 截断契约](offline-workflows.md#trace-截断)。

上表描述统一领域契约。当前 `scripts/openchs_http.py` 已提供独立 HTTP adapter，使用
`schemas/unicare-grouper-api.schema.json` 中绑定包哈希、字典身份和执行模式的传输契约，
并非直接实现上表中的 version 解析与 `/explain` 路由。支持 `/v1/group`、
`/v1/drg/group`、`/v1/dip/group`，分组响应包含 trace。
新增只读 `/v1/package` 返回当前已加载快照的系统、规则版本、修订、包哈希、字典身份，
以及包的生产就绪声明和独立生产准入布尔值；不暴露包的磁盘路径。
服务需显式启动，不宣称已部署。React / Next.js 研究工作台见
[前端运行说明](../../frontend/README.md)。
`tests/fixtures/synthetic-*` 是结构和契约样例，字典和 group 标识均为合成数据。

## 离线执行入口与研究模式

`group_package(path, case, registered_fact_providers=(), mode='production', context=...)`
默认生产模式。包须通过 manifest Schema、内容哈希、语义配置绑定，并声明
`status=verified`、`production_ready=true` 和全部发布闸门通过；语义配置也必须 verified。
这些检查验证包的声明与结构，不能代替独立病例审核、可信发布 registry 或签名验证。

生产 `context` 必须恰好包含 `region`、`care_setting`、`reference_date`。
前两项须与包精确一致；日期必须为有效的 `YYYY-MM-DD`，落在包的
`effective_from` 至 `effective_until` 闭区间内，空结束日期表示无结束限制。
调用服务须依据适用政策选择 reference_date；入口不擅自采用今天、入院日或出院日。

草稿运行必须显式传 `mode='research'`。结果 details 带 `execution_mode` 和包的
`production_ready` 声明；研究命中仍可返回 grouped，但不能据此宣称正式业务结果。
研究模式不跳过哈希、集合引用、输入和字典校验。

运行集合由加载器读取包内 `sets.json`。如规则无集合引用，可省略该文件；有引用却
缺集合时加载失败。保留库旧第三参数 `sets` 仅用于一致性断言：成员不等即拒绝，
执行始终使用包内数据。CLI 已移除 `--sets`，研究命令为：

```sh
python scripts/group_cli.py PACKAGE CASE.json --mode research --fact-provider drg.cc_mcc
```

生产 CLI 传 `--context CONTEXT.json`，默认 mode 为 production。
包目录须保持不可变，病例及输出文件放在目录外，避免改变包内容哈希。

## 包输入资源边界

`package_io.py` 在解析 JSON 和计算制品哈希前读取有上限的包内容。DRG/DIP、
研究/生产模式及 `artifact_hash()` 使用相同默认限制，包内配置不能放宽：

| 项目 | 上限 |
|---|---:|
| 单文件原始字节 | 32 MiB |
| 全包原始字节之和 | 128 MiB |
| 普通文件数量 | 256 |
| 目录项数量（文件和子目录，含空目录） | 1,024 |
| 相对根目录的子目录深度 | 16 |

未知附属文件也计入预算并参与哈希。符号链接和非普通文件拒绝读取。
读取前检查文件大小，实际读取最多为剩余预算加一字节，并再次校验实际长度，
避免仅依赖可能已经变化的文件大小。超限抛出含 `package resource limit exceeded`
的 `ValueError`，不进入 JSON 解析或病例适配；恰好达到上限允许继续校验。

加载器以同一份已读取字节计算哈希、解析规则、集合、字典和 CC/MCC 配置，
不在哈希后重新打开包文件。常规包的路径排序、文件字节摘要与 manifest 排除
`artifact_hash` 自引用的编码规则保持不变，旧哈希固定样例已回归验证。
这份内存快照不提供文件系统原子捕获；加载期间目录仍须保持只读、按版本发布。

`bounded_json.py` 在各 JSON 文档解码前以非递归扫描检查结构预算：

| 项目 | 上限 | 口径 |
|---|---:|---|
| JSON 容器嵌套深度 | 32 | 根容器深度为 1；字符串内部的括号不计入 |
| 累计 JSON 结构项 | 1,000,000 | 容器、键字符串、值字符串、数字及布尔/null 各计一项 |

加载器读取的 manifest、profile、规则、集合、字典、执行计划及 CC/MCC 配置共享
结构项预算。`rules.jsonl` 逐行迭代，各行不重置预算；空行不构造额外列表项。
哈希工具单独解析 manifest 时也执行同样的结构检查。超限抛出含
`JSON resource limit exceeded` 及文件/行位置的 `ValueError`，不解码当前超限文档，
不继续分组。前面已解码的文件或规则行不能作为部分包返回。

结构扫描保留标准 JSON 解码器的语法校验职责，并正确处理字符串转义；它不改变
规则业务语义。包内表达式同时受容器深度限制，直接传入 Python 对象的低层函数
不经过此 JSON 边界。验证见 `tests/test_bounded_json.py`、`tests/test_package_io.py`
及 `tests/test_execution_boundary.py`。

所有经此入口读取的 JSON/JSONL 都拒绝重复对象键（包括转义后相同的键）、
`NaN`、`Infinity`、`-Infinity` 和浮点转换后溢出的数字。重复键不得通过“最后值胜出”
改变发布声明、集合或病例字段；错误包含来源文件及 JSONL 行号，不包含字段值。
合法有限数字和不同对象中使用同名键不受影响。

## 病例与上下文资源边界

CLI 经 `request_io.py` 读取病例和上下文：病例文件最多 1 MiB，上下文文件最多
16 KiB；拒绝符号链接及非普通文件，并在读取前后检查字节数。JSON 嵌套深度
最多 32，结构项最多 100,000，采用上述相同的重复键和非有限数字拒绝规则。

库入口的病例适配及生产上下文校验也检查 Python 对象：容器深度最多 32、
结构项最多 100,000、键和值字符串的 UTF-8 字节合计最多 1 MiB；每个次要诊断/
操作列表最多 10,000 项。循环引用、非 JSON 类型和非有限浮点数被拒绝，
共享但无环的容器按每次出现计入预算。超限不生成部分分组结果。

字节和结构项预算不能作为整体进程内存上限。对象实际内存和执行超时
仍需独立治理。
