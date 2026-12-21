## 好任务

高校实验室结题、课题组交接与项目归档时，接手人必须回答三个刚需问题：
哪份规程仍是现行有效版本？每项实验与仪器数据出自何处？归档后能否按原路径和权限一字不差还原？
现实档案库中常见改名重复副本、同名异质碰撞、参考文献混入正文、残缺表格与坏包，
按文件名平铺覆盖必然丢失证据或误判现行版。

本作品聚焦静态科研档案核查与可回滚交接树构建，覆盖只读盘点、哈希三层去重、
无环版本 DAG、字段级出处核验、隔离执行、沙箱逆向还原与 8 项跨产物硬门禁。
接手人可从归档清单直溯源路径，逐件核对每份实体与每条去重引用。

## 好作品

包内第一复现命令（MIT 授权，Python 3.10+ 零外部依赖，`--stdlib-only` 纯标准库同指纹）：

    python3 -B examples/run_minimal_demo.py --keep

生产调用由单入口 `scripts/skill_runner.py` 驱动，首轮即可 `run-auto` 单命令打通全链路：
- **只读盘点与多格式隔离**：`followlinks=False` 流式计算 SHA-256，支持 `materials_dir` 嵌套范围与控制文件隔离；
  原生解析 `.bib`/`.ris`/`.nbib`/PubMed&JATS `.xml`/CSL-JSON/`.jsonl`/`.xlsx`/`.docx`/PDF，
  强制书目区 `in_references=True` 禁止作正文引句。
- **版本 DAG 与跨行引句核验**：同内容按 `non_backup > admin_primary > version > depth > relpath` 保留 `canonical_ref`；
  同名异质隔离入 `_conflicts/`，Kahn 算法检环；
  同非参考区块内支持跨空行/Markdown 围栏/邻页 `verify_quote`，数值声明按 28 位 `Decimal` 精确核对。
- **双层有界压缩与沙箱还原**：`result.json` 严格有界在 `<= 72,000 B`（大库全量落盘 `_index/result_full.json` 且 0 数组误清零）；
  `reorg` 先干跑再以 `0644` 写盘，支持 `--rollback-to` 归档恢复、`--resume-from` 断点续跑及 `--rollback-verify` 沙箱全量还原。
- **8 门禁签发与路演交付**：独立重算守恒方程、CSV 字节校验与句链核验，
  输出 `archive_tree/`、`result.json`、两份 CSV、七章交接报告、`tool_trace.json`、`gate_report.json` 与 `final_reply_brief.md`。

3 步迁移至自有数据：备妥只读输入并 `bootstrap + inventory`（或直接 `run-auto`）；
按 `skeleton_hints.json` 补全规划与引句；执行 `reconcile + compile + audit` 过 8 门禁签发。
运行 `python3 -B scripts/self_check.py` 可复核包合规、异常处理与双模式指纹；样式见 `examples/sample_outputs/expected_report_excerpt.md`。

## 好效果

以下为本地合成验证结果，不代表官方测试集得分。
对照来自开发侧本地成对实验（`local_tests/eval_comparison.py`，不随包分发），与朴素按文件名/深度平铺覆盖基线使用同一临时快照。

| 检验维度 | 平铺基线 | 本作品 |
|---|---:|---:|
| 改名去重与同名异质零覆盖隔离 | 0/2 | 2/2 |
| 替代边与现行有效版裁决 | 0/2 | 2/2 |
| 仪器伴随表五字段值与精确出处 | 0/5 | 5/5 |
| 原件去向守恒与目标哈希或有据跳过 | 19/23 | 23/23 |
| 预先标记困难项（坏包/扫件/越界/加密/参差表）披露 | 0/11 | 11/11 |
| 可读原件按原路径与原哈希沙箱还原 | 2/20 | 20/20 |

本地全量验证实绩（Py3.10.12 & Py3.12.13 双版本）：
- `self_check.py`（默认与 `--stdlib-only`）：44 文件白名单、0 私人路径、异常探针恢复 20 份可读原件、双模式指纹 100% 一致；
  最小示例 7 份原件中保留 4、去重引用 1、隔离 2，落盘实体 6、沙箱还原 7。
- 扩展单元测试（`local_tests/`）：66/66 全部通过；
  20 项异构压力基准（`BENCH_20_S11_V4`）：20/20 (100.0%) 通过（含 85+ 份资料 `<= 72KB` 压缩保真、110 份异常降级、跨空行/围栏引句核验与嵌套 `materials_dir`）。
- 真实盲跑 E2E（Codex 无交互沙箱）：`run-auto` 主路径 0 非零命令直达 `complete` 与 8/8 门禁通过；
  无证据问题诚实标注 `unknown (L2/L3)`，未授权或损坏件按快照边界显式披露。
