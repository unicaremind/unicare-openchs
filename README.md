# OpenCHS

开源中国医保支付分组引擎 · China Healthcare Payment Engine

OpenCHS 以统一 MedicalCase 为输入，分别实现 CHS-DRG 与 DIP Engine，共享规则运行时、集合、版本、Excel 加载、编译基础设施与解释追踪。首批目标为 CHS-DRG 3.0 和 DIP 3.0。

当前已提供研究分组引擎、独立 Python HTTP adapter 和 React / Next.js 单病例研究工作台；工程实现不代表规则与临床业务已经完成生产验收。

- [前端研究工作台](frontend/README.md)：本地启动、病例录入、真实分组与执行路径查看。
- [交付边界与部署](deploy/README.md)：开源版的 API + Web，以及 UniCareOS 的无界面 API 集成。

- [技术设计](docs/technical-design.md)：架构、Case Schema、DSL、双引擎执行流程、Compiler、API 和测试体系。
- [资料深度复核](docs/rule-analysis/design-findings.md)：DRG 默认子组结构、DIP 重叠规则、备注作用域及现有契约缺口。
- [分组器实现契约](docs/specs/grouper-implementation.md)：三值逻辑、CC/MCC、候选消解、规则包、索引及 M0—M5 验收。
- [Excel 解析清单](docs/rule-analysis/README.md)：两份工作簿全部 16 个 Sheet 的字段与统计。
- [机器清单](docs/rule-analysis/inventory.json)：来源 SHA-256、字段坐标、合并区域及公式统计。

使用 Python 3 标准库重新生成全量单元格 JSONL 和清单：

```sh
python3 scripts/inspect_workbooks.py
python3 scripts/audit_rules.py
python3 scripts/profile_rules.py
python3 scripts/compile_rules.py docs/rule-analysis/audit --output /tmp/openchs-compile-report.json
# 报告中的 lowered_candidates 是真实候选 IR；不是生产规则包。
```

工作簿中的文本规则与自然语言说明需要进一步编译和业务验证；已提取原始规则不代表已支持确定性分组。原始文件保持不变。

当前 `dip_compiler.py` 支持先期表“所有诊断”与单操作/纯 `|` 操作备选项，精确识别“手术操作中包含…，不限定为主要手术操作”的备注。输出包括 TypedIR、操作集合和表达式源坐标；未知备注与混合运算不在此 adapter 中编译；新生儿分段按下述规则单独处理。候选使用内部标识，执行优先级、字典和独立分组验证仍未完成。`approved_decisions` 目前只是计数，尚未自动解除审计阻塞。

先期 `F16/H16` 的联合操作现编译为 `all_codes_present`：只有操作表达式与“须同时包含…，不限定为主要手术操作”备注一致才接受。已知两项齐全可证明命中，缺项且资料不完整返回 unknown；重复一项不能替代另一项。第 16/17 行同时匹配且未声明覆盖时返回 ambiguous；[DIP 执行器](docs/specs/dip-execution.md) 已支持显式无条件覆盖，但正式先期优先关系尚未批准。`group_package()` 通过 `case_adapter.py` 校验外部 MedicalCase 并派生 `all_procedures` 视图，保留顺序、重复项、病例字段索引及完整性。客户端不能直接传内部视图；未知阻断通过原病例字段路径解释。已验证第 16/17 行经加载器、adapter、DIP 引擎、结果 Schema 的机制链路，仍不是正式分组金标准认证。

统一包执行入口默认生产模式，草稿包必须显式选择 `mode='research'`。运行集合由包内 `sets.json` 加载并纳入内容哈希；外部传入不同集合会拒绝执行。生产模式要求 verified 包与语义配置，以及明确的地区、机构范围和参考日期。CLI 迁移方式见[执行入口契约](docs/specs/case-and-api.md#离线执行入口与研究模式)。

DIP [基础与并项表编译](docs/specs/dip-table-compilation.md)已接入编译入口与审核导出。保守草稿策略从 4,993 条源规则降低出 1,735 条候选；其余 3,258 条为空操作条件或混合运算待裁定。覆盖统计会重新核对 XLSX 原始值和坐标，不能视为正式分组覆盖率；字典、资格与独立病例审核仍未闭合。

DIP 辅助细分、资格和基层表已加入只读审计台账：共 9,157 行逐行核对 XLSX，其中 9,141 条为规则/字典成员行，暂不转为可执行规则。烧伤面积、肿瘤联合治疗、结核耐药、排除状态和基层适用范围仍需独立语义决定。

测试与依赖安装见[可复现检查](docs/specs/validation-and-release.md)，推荐使用标准 Python 3.11+ 虚拟环境安装 `requirements-runtime.txt` 与 `requirements-dev.txt`；零工作簿快速体验可直接运行 `python3 examples/quickstart.py`。当前设计采用离线 Python 库与 CLI 优先、随后提供 HTTP 服务；DRG 与 DIP 共享运行时，分别维护业务状态机和规则包。

[离线批处理与审核工具](docs/specs/offline-workflows.md)已接入同一包执行链：支持逐行失败隔离、trace 截断、包差异和病例重放，以及绑定包哈希/字典版本的外部期望验证。合成通过率与声明已审核的病例统计分开，报告不会授权生产发布。

先期表 20—23 行现编译日龄 `<29`、出生体重闭区间和全部诊断的 P07 字典节点条件，共可生成 19 条先期候选 IR。`case_adapter.py` 保留已知主次诊断并标记完整性；次要诊断未知时，已知 P07 匹配可证明阳性，未匹配不能证明阴性。`dictionaries.json` 的格式及剩余限制见 [字典闭包契约](docs/specs/dictionary-closures.md)。新生儿测试使用合成字典，不表示已导入正式医保代码字典。

`drg_compiler.py` 现支持 ZYZD/ZYSS 对命名 DI/OP 集合的成员判断、not in 及 and/or/not 组合，生成 473 条源条件候选，并绑定同一源哈希下的集合成员与行坐标。父节点和源排序保留；不接受空规则、数值常量、人口学比较、普通列表量词或部分子表达式；终末 CC/MCC 条件按下文扩展。它尚未实现 MDC→ADRG→DRG 状态机，不能把不同层级的候选放进通用平面分组器当作终末病组。

`build_draft_package.py` 已移除 `literal:false` 占位规则，导出上述 473+19 条真实候选及 sets/source-map。输出是混合引擎的审核资料集合（candidate_review_bundle），不含生产 manifest，不能直接作为 CLI 可执行包；字典引用和语义阻塞均未自动解除。

DRG 包执行入口现使用 [显式层级执行器](docs/specs/drg-execution.md)，需要包内 `drg-execution-plan.json`。支持按父层级 first-match、显式默认 DRG、受策略控制的 MDC 回退及 unknown 阻断；中间节点不会作为终末病组返回。当前验证采用合成执行计划，尚未自动为正式源文件启用默认规则或 CC/MCC 策略。

全源 DRG 研究包已完成[节点实际路径覆盖](docs/rule-analysis/drg-path-coverage.md)：
1,645 个去重合成病例命中全部 513 ADRG 和 846 终末，并保存前序截获与修复见证。
这证明研究配置下的节点可达性，不代表 OpenDRG 行为完全等价或独立金标准通过。

[CC/MCC 提供器](docs/specs/cc-mcc.md)已按显式策略接入 DRG 终末选择，编译候选现为 DRG 599 条、DIP 19 条。草案导出附带 7,918 条 CC/MCC 和 148 个排除集合，但不自动签发策略；数据、策略和独立金标准的验证状态分开记录。

DRG 人口学表达式现支持 [显式字段映射编译](docs/specs/demographic-mapping.md)：通过 `compile_rules.py --demographic-mapping` 提供源哈希绑定的配置，才可编译年龄/日龄/体重比较及性别代码判断。默认编译不启用映射；测试配置输出仅供审核，病例参考时点与正式策略仍需验证。

DRG [列表条件编译](docs/specs/list-membership.md)现支持显式 `--list-policy`：主次诊断/操作视图、列表存在量词和右侧多个集合的并集匹配。结合测试人口学配置可转换 DRG 740 条、DIP 19 条候选；默认配置不变。计数/交集和正式策略审核仍待完成。

DRG [交集计数](docs/specs/count-intersection.md)现支持 `--count-policy`，将 IC2 的 length 条件转换为 count_intersection，并按上下界执行三值比较。结合测试配置可转换 DRG 741 条、DIP 19 条；计数口径审核、空规则和正式状态机策略绑定仍待完成。

DRG [空规则默认编译](docs/specs/empty-rule-policy.md)支持显式 `--empty-rule-policy`：按源行逐项声明终末默认组，检查全部前序兄弟已编译，并输出执行计划所需的前序清单。执行器可检查清单，阻止漏规则后直接兜底；高优先级 unknown 继续阻断。MDC/ADRG 空入口和占位组不自动启用，源语义阻塞仍保留。
