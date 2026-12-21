---
name: research-archive-versioning-handoff
description: Research archive inventory, hash dedup, version DAG, provenance and reversible handoff. Use when organizing static research files, rebuilding version chains, or delivering auditable archives. Do not use for online sync, OCR, live ACL edits, or publisher lookups. 科研资料归档与版本交接。
---

# 科研资料归档和版本交接

`scripts/skill_runner.py` 驱动全链路；领域脚本兼容。

## 预算与只读边界
- 单次输出上限：`4096 tokens`
- 有界检视：`inspect_archive.py` 限 `3200 chars`
- 工具写参 `< 3000 tokens`
- 终答简报 `<= 400 tokens`
- 禁读 `scripts/*.py` 源码
- 禁裸 `cat` 回显大文件
- 禁将 `References`/`.bib`/`.ris`/CSL 作正文引句
- 缺证填 `unknown` + `L2/L3`
- 禁估算或编造计数
- `$I` 只读
- `$W`/`$O` 为独立空路径
- 禁写 `.jsonl`

## Step 1 零摩擦主路径（`run-auto`）
首轮直接运行 `run-auto`，单命令打通全链路与 8 门禁：

```sh
export S="${S:-${SKILL_DIR:-/skills/weekly-skill}}" I="${I:-/input}" W="${W:-/app/work}" O="${O:-/app/output}"
python3 -B "$S/scripts/skill_runner.py" run-auto --work "$W" --input "$I" --output "$O"
```

- 路径兜底：独立命令须含 `export S="${S:-${SKILL_DIR:-/skills/weekly-skill}}"`
- 透传：`--case`/`--task`，支持 `materials_dir`
- 无 PDF 依赖加 `--stdlib-only`
- 自动规划：无人工 `plan.json` 时自动生成无占位规划
- 自动取证：按 `question_matches` 选非参考区整行原句
- 缺证处理：无正文证据标 `unknown (L2)`
- 自动引言：生成无占位 `draft.md`
- 双层有界压缩：
  - `<= 72,000 B`：Tier-0 无损直通
  - `> 72,000 B`：全量落盘 `$O/_index/result_full.json`
  - 按显着性（异常/冲突/版本边/问答）压至 `<= 72,000 B`
  - 0 顶层非空数组误清零

## Step 2 按需核查与精修
仅退 2 或需手工覆盖规则、引言时使用：

```sh
export S="${S:-${SKILL_DIR:-/skills/weekly-skill}}" W="${W:-/app/work}"
python3 -B "$S/scripts/skill_runner.py" status --work "$W"
python3 -B "$S/scripts/inspect_archive.py" --work "$W" --anomalies --limit 20 --max-chars 3200
python3 -B "$S/scripts/inspect_archive.py" --work "$W" --search Version --limit 20 --max-chars 3200
```

- 表格定位：`--table F002 --rows 0:20`
- 页码定位：`--page 2`
- 冲突视图：`--collisions`
- 版本视图：`--versions`
- 零命中：查 `retrieval_scope` 换别名缩词
- 查书目：追加 `--include-references`
- 人工计划（`$W/plan.json`，依 `schemas/curation_plan.schema.json`）：
  - `dedup_policy=canonical_ref`
  - `overwrite_on_collision=false`
  - `metadata_overrides`：`asset_id/field/value/source_type/anchor/quote`
  - `version_overrides`：`from/to/relation/anchor/quote`（新指旧）
- 人工交接（`$W/payload.json`，依 `schemas/handoff_payload.schema.json`）：
  - 现行问答仅引 `current_effective`/`retained`
  - 跨版本对照 `anchors`/`quotes` 按序对应且含现行证据
  - `$W/draft.md` 禁留 `{{...}}`/`TODO`/`TBD`/`pending`
  - 数值声明按 28 位 `Decimal` 核对
- 安全回滚与续跑（`--rollback-to` 自动归档）：

```sh
export S="${S:-${SKILL_DIR:-/skills/weekly-skill}}" I="${I:-/input}" W="${W:-/app/work}" O="${O:-/app/output}"
python3 -B "$S/scripts/skill_runner.py" execute --work "$W" --rollback-to plan
python3 -B "$S/scripts/skill_runner.py" run-auto --work "$W" --input "$I" --output "$O" --resume-from plan
```

## Step 3 终态门禁与简报签发
核对 `$O/gate_report.json` 与 `$O/final_reply_brief.md`：
- 8 大门禁：
  1. 输入快照与阶段哈希防漂移
  2. 版本 DAG 无环与规则锁一致
  3. 契约合法、`<= 72,000 B`、0 占位、0 数组误清零
  4. 磁盘守恒与投影一致
  5. CSV 账本字节匹配
  6. 报告含完整句链且 0 占位
  7. 7 类工具指纹与 `hash_match_rate=1.0`
  8. 简报诚实边界与无未决阻塞
- `$O/` 交付产物：
  - `result.json`（附 `result_full.json`）
  - `archive_manifest.csv`
  - `version_and_tx_log.csv`
  - `archive_handoff_report.md`
  - `tool_trace.json`
  - `final_reply_brief.md`
  - `gate_report.json`
  - `archive_tree/`
- 终答：按 `final_reply_brief.md` 原样交付

---

## 核心领域方法论

### 1. 哈希三层去重与主本优先级
- 原件与展开成员分池按 `SHA-256` 聚类
- 仅哈希全同才 `DEDUP_REF_RECORD`，不误并同题不同版
- 去重项只留 `canonical_ref` 指针
- 主本排序：`non_backup`（非备份/旧版/copy）
  > `admin_primary` > `normalized_version` > `depth` > `relpath`
- 同名异质无版本边强制 `QUARANTINE_CONFLICT` 隔离 `_conflicts/`
- 已确认 `supersedes`/`derived_revision` 分流 `_archive_versions/` 或加后缀

### 2. 六类版本关系与无环 DAG
- `identical_duplicate`：哈希全同，去重留指针
- `supersedes`：明确替代，新指旧，旧标 `superseded`
- `derived_revision`：同源修订（重合 `>=0.45` 或同 DOI/arXiv），先判环
- `companion_supplement`：伴随表或书目关联主件
- `name_collision_distinct_content`：同名异质碰撞，隔离双方
- `ambiguous_version`：反向矛盾、旧含 `final/终稿` 或成环拒判现行

### 3. 四级出处置信度
- `high`：`admin_note`/`file_content`
- `high`：`accompanying_table`
- `medium`：`pdf_metadata`
- `medium`：`manual_overlay`（需理由）
- `low`：`filename_hint_unverified`
- 年份冲突记 `mismatch`
- `none`：`unknown`（未核实保持未知）

### 4. 双人群守恒等式与回滚
- 原件总数 = 保留 + 去重引用 + 冲突隔离 + 异常跳过
- 成员总数 = 成员保留 + 成员去重 + 成员隔离 + 成员跳过
- 容器上限：500 项、100 MB、压缩比 50（Office 500）
- 落盘实体 = `retained_primary_count` + `conflict_quarantined_count` + `extracted_retained_count`
- 沙箱还原：`rollback_verification.json` 验证 `hash_match_rate = 1.0`

### 5. 八类异常处置与边界
- 不可枚举 / `chmod 000`：记 `file_unreadable`/`directory_unreadable`
- 越界/失效软链：`followlinks=False` 跳过，记越界方向
- 坏包 / Zip-Slip：停展开记阻断
- 压缩炸弹：超限停展开
- 扫描 / 锁定 / 超限 PDF：记 `unextractable_scan_layer`/`corrupt_or_encrypted`
- 参差 CSV / 多编码：记 `ragged_table_warning`/`decoded_as:*`，留原行
- 同名异质：强制隔离 `_conflicts/`
- 版本环：标歧义或阻断环
- 多格式：`.bib`/`.ris`/`.nbib`/XML/CSL/`.jsonl`
- 支持 `.xlsx`/`.docx`，书目禁引
- 缺契约：回退 `result_fallback`
- 缺证/退 2：`unknown (L2/L3)`，守 `<= 72KB`

### 适用边界
- 仅用于静态可读资料本地整理与沙箱恢复
- 不承担在线同步、图像 OCR、生产改权或外部检索
