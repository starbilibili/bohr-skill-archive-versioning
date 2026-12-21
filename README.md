# 科研资料归档和版本交接（Card A 底座 · 零摩擦单入口）

使用 Python 3.9+，无需安装依赖、网络、账号或外部数据。脚本和数据字典随包提供，MIT 授权。
在根目录运行 `python3 -B examples/run_minimal_demo.py --keep` 即可查看合成演练。
运行 `python3 -B scripts/self_check.py` 验证交付包及本地隔离探针。

## 单入口工作流（推荐）

I 为只读材料库，包含 case.json 和 task.md。W 和 O 必须是独立的空目录。
`scripts/skill_runner.py` 是单入口状态机：支持一键 `run-auto` 全链路跑通 8 门禁（自动无占位规划、表格/正文取证、`<= 72,000 B` 双层保真压缩与 `_index/result_full.json` 留底）；`bootstrap` 立即落盘契约合法的 partial
result.json、partial_diagnostics.json、state.json 与 final_reply_brief.md；
plan --emit-skeleton 预填真实资产 ID、别名、目录模板与问题匹配锚点。
校验一次聚合全部错误（error_details 含 path/fix_hint），inspect 输出 <= 3200 字符，
终答简报 <= 400 tokens。中断后 `status` 查看 next_cmd，或 `run-auto --resume-from <step>` 续跑。

```sh
export S="${S:-${SKILL_DIR:-/skills/weekly-skill}}" I=/input W=/app/work O=/app/output
python3 -B "$S/scripts/skill_runner.py" bootstrap --input "$I" --work "$W" --output "$O"
python3 -B "$S/scripts/skill_runner.py" inventory --work "$W" --bootstrap
python3 -B "$S/scripts/skill_runner.py" plan --work "$W" --emit-skeleton
# 按 skeleton_hints.json 填充 plan_skeleton.json 与 payload_skeleton.json 后：
python3 -B "$S/scripts/skill_runner.py" run-auto --work "$W" --input "$I" --output "$O" --resume-from plan
python3 -B "$S/scripts/skill_runner.py" status --work "$W"
```

3 步快速迁移到自己数据：备妥只读输入与空工作区并 bootstrap+inventory；
按骨架提示填充两份 JSON 并 plan+execute；reconcile+compile+audit 签发。

## 兼容六步命令（领域 CLI）

I 为只读材料库，包含 case.json 和 task.md。W 和 O 必须是独立的空目录。
读取工单后，按 SKILL.md 在指定步骤填写两份小型 JSON 和报告引言。
config 下的规则采用 YAML 1.2 的 JSON 子集。人工文件接口见 schemas，示例见 examples/minimal_case_replay.json。

```sh
I=/input W=/app/work O=/app/output D=/skills/weekly-skill/scripts
python3 -B "$D/archive_inventory.py" --input "$I" --work "$W" --output "$O"
python3 -B "$D/inspect_archive.py" --work "$W" --limit 20
# 将有依据的规则写入 W 下的 curation_plan.json
python3 -B "$D/version_and_metadata_auditor.py" --work "$W"
python3 -B "$D/reorg_planner_and_executor.py" --work "$W" --dry-run
python3 -B "$D/reorg_planner_and_executor.py" --work "$W"
python3 -B "$D/reorg_planner_and_executor.py" --work "$W" --rollback-verify
# 将交接说明、检索答案写入 W 下的 handoff_payload.json
python3 -B "$D/handoff_reconciler.py" --work "$W" --payload "$W/handoff_payload.json"
# 可在 W 下添加 draft.md，再编译并签发
python3 -B "$D/contract_compiler.py" --work "$W" --output "$O" --append-missing-claims
python3 -B "$D/consistency_auditor.py" --work "$W" --output "$O"
```

## 验收

退出 0 后核对签发状态。退出 2 时查看 W 下的 gate_report.json 或失败阶段的诊断。
工作区保存原始快照、证据块、规划、锁、事务、恢复清单和恢复副本，请连同原件保留。
O 中 archive_tree/ 存放可交接实体与 _index。七份核心交付文件的用途如下（超 72,000 B 时附 `_index/result_full.json`）。

|产物|复查要点|
|---|---|
|result.json|工单结构、标识、结论和边界，封闭契约依其字段投影|
|archive_manifest.csv|源路径、目标哈希、引用和字段出处|
|version_and_tx_log.csv|关系、差异、逐笔操作和恢复核验|
|archive_handoff_report.md|七章交接记录和问答句链|
|tool_trace.json|本地命令、输入输出指纹与复跑参数|
|final_reply_brief.md|交付路径与简短状态|
|gate_report.json|8 门禁结果、阻塞项与修复提示|

工作区记录统一为标准 .json 数组（chunks.json、tool_trace.json、_audit/transaction_log.json），
读取兼容旧式逐行记录。数值声明按 28 位 Decimal 精确比对。

## 使用边界

需要静态输入和充足副本空间。权限、时间与来源按快照记录，副本模式统一为 0644，目录 0755。
按接收方权限要求另设输出目录访问控制。禁止对不可信人员开放工作区。
只对可读非控制原件验证逆向恢复，已跳过的可读项依赖原件。工具不对并发修改提供文件系统快照隔离。
入口的上级目录允许系统软链，入口本身须为真实路径。盘点跳过输入内部软链，记录目标是否越界。
每个容器最多 500 项、展开 100 MB，只展开一层。普通包压缩比上限为 50，解析 XLSX 和 DOCX 时为 500。
PDF 最多解析 48 MB，其他普通正文最多 12 MB。超限仍流式哈希，解析缺口显式记录。
可选 PDF 后端依次为 fitz、pdftotext、pypdf、pdfminer、pdfplumber。--stdlib-only 仅用内置解析器。
内置支持常见文本流及部分空密码文档，复杂字体、扫描图像、特殊加密需人工核实。
支持 `.bib`/`.ris`/`.nbib`/PubMed&JATS XML/CSL-JSON/`.jsonl` 解析与书目隔离、`materials_dir` 范围盘点、同参考区跨空行/围栏引句核验及 YAML 键值读取；契约校验覆盖本地引用、类型、必需项、枚举、组合和常见约束。
脚本不能判定专业语义真伪。查证方法与报告复核表见 resources。更新字典后须从快照起重新运行。
