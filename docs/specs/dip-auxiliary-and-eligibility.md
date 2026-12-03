# DIP 辅助细分与资格表审计边界

已新增 `profile_dip_auxiliary.py`，对烧伤、肿瘤、结核、耐药附表、诊断/操作排除和基层病种重新读取 XLSX 并逐行核对原值、来源哈希和覆盖完整性。

当前只生成分类台账，不生成可执行谓词：

- 烧伤：面积区间与严重度字段需要单位、边界和操作作用域决定。
- 肿瘤：诊断范围、单项/联合治疗存在重叠候选，不能按表序自动覆盖。
- 结核：耐药正反条件需要诊断附表、其他诊断和缺失资料的三值语义。
- 排除诊断/操作：是资格动作还是最终状态，覆盖先期候选的关系未确认。
- 基层病种：必须通过独立 care_setting profile，不能把 127 行直接并入核心规则。

当前审计覆盖 9,157 条来源行，其中 9,141 条为规则/字典成员行，其余 16 条为标题和表头；`production_ready=false`，独立金标准为 0。机器摘要见 `docs/rule-analysis/dip-auxiliary-profile-summary.json`，逐行台账默认留在本地生成目录。任何一类语义落地前都必须增加来源坐标、版本化策略、独立病例和覆盖关系。

来源校验同时检查工作簿名、SHA-256、行 ID、逐行原值和完整单元格坐标集合；重复坐标、重复行、遗漏行及辅助表内公式均拒绝，不能以缓存值代替公式审核。

```sh
python scripts/profile_dip_auxiliary.py docs/304d49bda67940e89dd9e401b01ae672.xlsx docs/rule-analysis/audit/rows.jsonl --ledger docs/rule-analysis/dip-auxiliary-coverage.jsonl --output docs/rule-analysis/dip-auxiliary-profile-summary.json
```
