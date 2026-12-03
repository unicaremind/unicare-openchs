# 候选执行的字典闭包契约

## ICD-11 目录绑定与研究病例校验

2026-09-18：诊断体系声明为 `ICD-11-MMS-CN` 的包必须包含 `icd11-catalog.json`。
将 `import_icd11_xlsx.py` 生成的完整目录以此名称放入包后重新计算 artifact_hash；
manifest 诊断版本须为 `snapshot:` 加原工作簿完整 SHA-256。该目录由同一包字节快照
读取，参与包哈希；完整 ICD-11 目录使用独立的 650,000 个结构令牌上限，
其余包 JSON 继续共享原有 1,000,000 个结构令牌预算，并核对仓库政策确认中的目录内容哈希。
缺目录、目录篡改或体系/版本错配在加载时拒绝，即使重算包哈希也不能跳过政策绑定。

加载器只构建一次有效诊断编码集合，DRG、DIP 和批处理的共用执行入口检查主诊断及
所有已提供的次要诊断。任一编码在本表中不是有效码，抛出不含编码值的 CaseInputError；
批处理记为 CASE_INVALID 并继续下一例。诊断资料未知或不完整仍按现有三值逻辑处理，
不会自动补全；手术编码仍遵守原体系/版本绑定。

这是按本目录限制研究输入的明确约束，不宣称所有未收录字符串均不属于 ICD-11。
尤其后协调表达式不拆解，未收录时拒绝本次研究执行；目录查询仍可返回 not_in_catalog。
层级类目可以继续作为规则匹配目标，但不能因此成为病例中的有效编码。

带该绑定的包仍禁止生产执行，手动将 manifest/profile 改为 verified 也无法解除。
现有其他体系的规则包不自动迁移。目录绑定不证明原 DRG/DIP 规则适用于 ICD-11，
实际验证已覆盖真实目录、真实闭包来源和合成分组规则的联合调用；这仍不证明
ICD-11 对原分组规则的业务适配，独立业务金标准仍未增加。
回归见 tests/test_icd11_execution.py。

当前实现支持包内 `dictionaries.json`，供 `code_descendant_of` 使用。文件存在时参与 artifact_hash；加载器检查引用节点、manifest 字典版本，执行入口再核对病例的代码体系和版本。

2026-09-16 补齐共用执行入口的体系和版本绑定：manifest 必须同时声明 `code_dictionary_systems` 和 `code_dictionary_versions`，各含 diagnosis/procedure 两项。DRG 和 DIP 在研究/生产模式下，都逐项比较病例的体系与版本。即使未提供 `dictionaries.json`、仅提供一个命名空间的闭包，或规则只使用精确编码/集合匹配，也不能跳过校验。包内闭包的体系和版本也须与 manifest 一致；矛盾声明在加载时失败。

病例绑定不匹配在规则执行前抛出 `CaseInputError`；离线批处理记录该行 `CASE_INVALID`，继续处理后续病例。`mdce.py run` 也使用共用包入口，输入错误逐例记录，包/引擎故障仍中止。合成测试包须显式声明合成体系和版本，`unverified` 不作通配符。此检查只证明身份标签一致；正式字典签发、内容闭包及代码合法性仍待验证。

合成 manifest 字段示例：

```json
{
  "code_dictionary_systems": {"diagnosis": "synthetic", "procedure": "synthetic"},
  "code_dictionary_versions": {"diagnosis": "test", "procedure": "test"}
}
```

旧包缺少 `code_dictionary_systems` 时会被拒绝加载，研究模式也不推断其身份。须根据来源明确声明后重新生成 artifact_hash；历史对照、覆盖和金标准记录不能移用到新哈希。研究构建器 `mdce.py build` 使用明确的 `research-input` 体系和 `unverified` 版本，仅代表研究输入约定，不声称官方 ICD 身份。

以下为合成示例，不是正式医保代码映射：

```json
{
  "diagnosis": {
    "code_system": "synthetic",
    "version": "test",
    "closures": {
      "P07": ["P07", "test-child"]
    }
  }
}
```

顶层命名空间支持 diagnosis/procedure。每个节点保存自身及显式后代，成员必须是非空字符串、不能重复、必须含节点自身。`code_dictionary.py` 校验结构，`load_package.py` 校验绑定；闭包缺失属于包配置错误，不返回 ungrouped 或病例 insufficient_data。运行时没有字符串前缀推断、网络查询或自动字典版本回退。

2026-09-16：`code_descendant_of` 只允许编码字段，诊断的 principal/secondary/all
视图必须绑定 diagnosis 字典，操作视图必须绑定 procedure 字典。年龄、日龄、体重、
性别及 CC/MCC 布尔事实不能用于该谓词。Schema、包引用检查和直接运行时均拒绝
错配，即使两个字典含有同样的编码字符串，或病例字段缺失也不会转换为 false/unknown。
嵌套 not 不会将此配置错误反转成阳性；合法列表匹配仍保留完整性三值语义。

标量按成员匹配；列表采用存在量词：任一已知成员匹配为 true，完整列表无匹配为 false，不完整列表无匹配为 unknown。`case_adapter.py` 从主次诊断构建私有 all_diagnoses 视图，保留重复、顺序和原病例索引。Case 的 diagnoses_complete=false 显式表示部分诊断，数组无匹配仍为 unknown；省略标记时保留数组完整、null/省略列表未知的旧研究语义。

先期 20—23 行输出引用 diagnosis/P07 的真实 IR，日龄和体重阈值取自正式源单元格；字典引用仍须绑定到有依据的实际闭包。全部 19 条先期候选可完成结构转换，并不等于全部病种的最终分组逻辑已经确定。DIP 包入口已使用显式覆盖执行器，未声明覆盖时保留候选冲突。基础与并项表也支持按显式策略生成诊断或操作闭包引用。

当前验证仅证明结构、内容哈希、版本一致及合成闭包执行行为。尚未证明：闭包是完整官方 ICD 层级、字典签发身份、废止/替代编码映射或所有病例编码合法性。正式字典导入、来源授权及独立金标准仍待完成；直接 Runtime 调用的字典参数是内部已校验数据，不替代包入口检查。

回归测试：`tests/test_neonatal.py`。覆盖日龄 28/29，体重 0/999/1000/1499/1500/1999/2000/2499/2500，未知字段、主诊断已知阳性、相似前缀不自动匹配、包内字典缺失/篡改，以及病例和 manifest 的版本不匹配。

## 显式层级导入（研究模式）

`scripts/dictionary_import.py` 接受规范化的 `dictionary-source.json`，格式由
`schemas/dictionary-source.schema.json` 定义。每个命名空间必须声明体系、版本、
来源发布者、发布标识、许可说明、上游文件 SHA-256；每个节点必须给出编码、显式
父节点列表和来源坐标。根节点也必须明确写出 `parents: []`。来源坐标须覆盖该行
编码与父子关系，导入器不根据编码前缀、显示顺序或规则表位置补关系。

来源声明不等于验证：发布者、许可和上游 SHA-256 是提交者提供的元数据，当前
没有核验上游原件，也没有官方签发身份认证。只有规范化源文件自身的字节哈希是
导入器实测值。示例 `tests/fixtures/dictionary-source.synthetic.json` 为手工合成的
菱形层级，不能作为真实 ICD 或手术字典。

输入目录只放该源文件，输出目录须尚不存在：

```sh
python scripts/dictionary_import.py INPUT_DIR OUTPUT_DIR
```

输出包含三个文件：原始字节不变的 `dictionary-source.json`、确定性排序的
`dictionaries.json` 和 `dictionary-import-report.json`。报告记录规范化源与输出
哈希、各命名空间的节点/边/闭包成员数；始终为 draft、`production_ready=false`，
官方身份和上游内容验证标志均为 false。节点和父节点顺序不影响闭包内容，源文件
顺序变化则会改变其来源哈希。

闭包生成采用迭代拓扑排序，支持显式多父节点，包含自身，拒绝重复编码、缺失父节点
和循环。两个命名空间合计限制为 100,000 节点、200,000 条边、1,000,000 对闭包
成员、5,000,000 次后代遍历；文件不超过 32 MiB，另受现有 JSON 深度和令牌预算
约束。超限失败，不输出截断字典。节点现在可以显式携带 `status`、`replaced_by`、
`effective_from` 和 `effective_until` 生命周期元数据；导入器校验日期、替代编码
引用和区间，并把它们复制到 `dictionaries.json` 的 `lifecycle` 映射及报告计数。
这些字段只保存来源证据，不改变闭包成员、规则匹配或病例有效性；运行时仍不会把
废止码自动替换成新码，也不会根据适用日期选择版本。正式发布前必须由授权方确认
生命周期语义、替代关系和版次适用期，否则包继续保持研究状态。

将三个文件一起纳入规则包后，加载器使用同一份包快照重算闭包、验证报告及输出
字节，并继续检查 manifest 体系/版本和规则引用。仅修改闭包再重算 artifact_hash
仍无法通过来源一致性检查；修改来源并重新导入则是新制品，需要独立审核。该检查
不充当数字签名或外部信任机制。旧合成闭包可继续用于研究，但没有来源重算证据。

当前导入产物只允许研究执行：即使把 manifest 的发布标志改为 verified，也不能
通过生产入口。正式字典的原件核验、授权、完整性审核、废止/替代映射和审批机制
仍是后续阻断项。回归见 `tests/test_dictionary_import.py`，包含真实 DRG/DIP 包
入口、深层链、菱形关系、资源上限及重算包哈希后的篡改拒绝。
