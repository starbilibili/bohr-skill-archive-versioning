# 交接报告节选（合成示例）

> ILLUSTRATIVE_SYNTHETIC_EXAMPLE_ONLY：本文件仅展示 archive_handoff_report.md 的章节结构与核验句链样式，
> 全部数值来自包内 examples/minimal_case 合成演练，不是正式案例结果，也不是评测答案。
> 复现方式：在包根运行 `python3 -B examples/run_minimal_demo.py --keep`，查看打印目录下 out/archive_handoff_report.md。

## 一、范围与工单
按结题工单核对规程、登记表和仪器数据。现行规程有重名件，取用前核对项目号及哈希。

## 二、原始路径与归档树
|原路径|动作|目标|引用|
|---|---|---|---|
|raw_vault/protocol_v2.md|RETAIN_PRIMARY|P17/2025/.../protocol_v2.md||
|raw_vault/backup/protocol_backup_renamed.md|DEDUP_REF_RECORD|P17/2025/.../protocol_v2.md|F006|
|raw_vault/legacy/protocol_v2.md|QUARANTINE_CONFLICT|_conflicts/K001/...||

## 三、版本关系
```mermaid
graph LR
  F006 -->|supersedes| F005
  F003 -->|identical_duplicate| F006
```
逐段修订及参数见 version_and_tx_log.csv 的 DIFF 行（45 ℃ 与 60 ℃ 上限差异被逐字保留）。

## 四、守恒与冲突
|指标|实算|
|---|---|
|total_discovered_non_control_files|7|
|retained_primary_count|4|
|deduplicated_ref_count|1|
|conflict_quarantined_count|2|
|unreadable_or_exception_skipped_count|0|
|staged_actual_file_count|6|

两份同名稿均隔离，行政说明仅确认热稳定规程的替代关系。

## 五、元数据与长期交接
逐字段值、出处、坐标与引句的完整表见 archive_manifest.csv，此处仅汇总。
|编号|已核实字段|未知字段|高置信字段|
|---|---|---|---|
|F007|5|0|5|

## 六、异常、权限与恢复
已还原 7 份可读原件。跳过项若有哈希，恢复依赖原始库。未授权或损坏项请重新交付。

## 七、核验句链
[C01] 原件 7 份，诊断 0 条。 · archive_manifest.csv
[C02] 重复引用 1 条，版本及关联边 3 条，替代与派生图无环。 · _index/version_chains.json
[C03] 已核查 7 份字段出处，未知值待补。 · archive_manifest.csv
[C04] 隔离原件 2 份。 · _index/conflict_index.json
[C05] 落盘实体 6 份，原件与成员分账核对。 · _index/archive_index.json
[C06] 沙箱还原 7 份可读原件。 · version_and_tx_log.csv
[C07] 现行规程要求温度不得超过 45 ℃。 · F006:p1:s1:l6
