# 科研数据清洗与审计 Skill

## 好任务

真实科研数据在进入分析前经常同时遇到缺失编码、检出限、仪器哨兵值、近似重复、单位混写、编码损坏和报告对账困难。把这些处理写成通用脚本并不难，难的是每个字段的规则有依据、每个改动可追溯、后续 Agent 不会用均值填补或静默删行。本作品针对这一高频且可验证的问题，交付一个能被 Agent 直接加载的科研数据清洗 Skill。

## 好作品

核心入口是 `SKILL.md`。它强制 Agent 先读取实际案例、数据字典、单位、QC 规则和工单，再运行 `scripts/scientific_clean.py` 生成契约感知的第一版结果。脚本只依赖 Python 标准库，完成：

- 缺失、未检出、低于检出限、无效哨兵和真值 0 的分状态处理；
- 仅按显式物理/QC 边界标记异常，保留数值而不自动盖帽或剔除；
- 按真实主键检查重复和冲突，仅在工单明确要求时删除完全重复行；
- 可审计的编码修复、数值解析和单位换算；
- 字段级缺失率、分类计数、重复组、转换记录和一致性检查；
- `raw_snapshot.json`、`result.json`、`analysis_bundle.json`、`quality_report.json`、变更日志、输入哈希和人工摘要。

`scripts/validate_result.py` 会对 `case_id`、`output_contract` 字段、变更计数、字段行数和声明产物做独立检查。适用条件是具有可读取表格和字典/规则元数据的数据清洗案例；不负责统计建模、实验设计或在缺少依据时推断科学参数。

调用方式：

```bash
python3 /skills/weekly-skill/scripts/scientific_clean.py \
  --input /input/case.json --task /input/task.md \
  --work /app/work --out /app/output
python3 /skills/weekly-skill/scripts/validate_result.py \
  --case /input/case.json --out /app/output
```

## 好效果

仓库内提供了一个明确标注为 synthetic interface demonstration 的最小案例，不冒充正式评测结果。测试覆盖乱码单位、`ND`、`-999`、`<LOD`、逗号小数、单位换算、显式去重和 QC 越界。该示例的 7 行输入按工单去重为 6 行，产生 6 条可核验变更，结构校验通过。正式的 Skill/基础 Agent 对照由平台固定案例生成，本提交不声称任何平台分数或未实际运行的对比。

## 版本与边界

- 工具版本：`scientific-data-cleaning-audit 1.0.0`
- 依赖：Python 3.10+ 标准库；不需要 pandas、numpy、openpyxl 或网络
- 输入：`/input/case.json`、`task.md` 和案例引用材料
- 输出：契约字段完整的 `/app/output/result.json` 及实际清洗/审计产物
- 缺失资源、冲突主键、不兼容单位和无法映射的契约字段必须进入 limitations，不得伪造
- 提交中不包含账号、token、API Key 或预先伪造的正式案例答案

## 公开作品与复现入口

- GitHub 公开仓库：https://github.com/Lionel-buct/scientific-data-cleaning-audit
- Skill 入口：`SKILL.md`（仓库根目录）
- 运行脚本：`scripts/scientific_clean.py`、`scripts/validate_result.py`
- 规则与输出契约：`references/rules-and-contract.md`
- 最小示例：`examples/minimal_case.json`、`examples/minimal_task.md`
