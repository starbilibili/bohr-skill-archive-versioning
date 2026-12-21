"""S11 single-entry stateless runner: Card A harness + archive domain adapter."""

from common import *
import harness_core.skill_runner as hs
from harness_core.bootstrap_skeleton import (
    emit_skeletons as _core_emit_skeletons,
    has_placeholder_guard,
)
from harness_core.bounded_io import read_json, write_json
from harness_core.skill_runner import PipelineAdapter, run_cli

SCRIPTS = ROOT / "scripts"


def _s11_append_trace(ctx, subcmd, status, exit_code):
    path = ctx.work_dir / "runner_trace.json"
    rows = read_records(path) if path.is_file() else []
    rows.append(
        dict(
            step=subcmd,
            replay_cmd=hs._redacted_replay(ctx),
            status=status,
            exit_code=exit_code,
            timestamp=now(),
        )
    )
    write_json_records(path, rows)


def _question_matches(ainv, chunks, top=3):
    body = [c for c in chunks if not c["in_references"]]
    relpaths = {a["asset_id"]: a["relpath"] for a in ainv["assets"]}
    matches = []
    for q in ainv["questions"]:
        tokens = set(re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]", q["question"]))
        scored = []
        for c in body:
            hits = sum(1 for t in tokens if t in c["text"])
            if hits:
                scored.append((hits, c))
        scored.sort(
            key=lambda x: (
                -x[0],
                "backup" in relpaths.get(x[1]["asset_id"], "").lower(),
                x[1]["anchor"],
            )
        )
        matches.append(
            dict(
                question_id=q["id"],
                question=q["question"],
                candidates=[
                    dict(
                        asset_id=c["asset_id"],
                        anchor=c["anchor"],
                        score=hits,
                        text_preview=c["text"][:180],
                    )
                    for hits, c in scored[:top]
                ],
            )
        )
    return matches


def _s11_emit_skeletons(work_dir, inv, schema, *, plan_schema=None, payload_schema=None, plan_prefill=None):
    res = _core_emit_skeletons(
        work_dir,
        inv,
        schema,
        plan_schema=plan_schema,
        payload_schema=payload_schema,
        plan_prefill=plan_prefill,
    )
    ainv = load(work_dir / "archive_inventory.json")
    case = load(Path(ainv["case_path"]))
    chunks = read_records(work_dir / "chunks.json")
    hints = read_json(work_dir / "skeleton_hints.json")
    previews = {}
    for c in chunks:
        text = c.get("text", "").strip()
        if text and not c.get("in_references"):
            previews.setdefault(c["asset_id"], text[:140])
    hints["assets"] = [
        dict(
            asset_id=a["asset_id"],
            relpath=a["relpath"],
            role=a["role"],
            sha256=a["sha256"],
            issues=a["issues"],
            preview=previews.get(a["asset_id"], ""),
        )
        for a in ainv["assets"]
    ]
    hints["administrative_clues"] = ainv["administrative_clues"]
    hints["questions"] = ainv["questions"]
    hints["question_matches"] = _question_matches(ainv, chunks)
    hints.pop("join_candidates", None)
    hints["plan_item_schemas"] = {
        "version_override": {
            "from": "<newer_relpath>",
            "to": "<older_relpath>",
            "relation": "supersedes",
            "anchor": "<asset_anchor>",
            "quote": "<verbatim_quote_naming_both_ends>",
        },
        "metadata_override": {
            "asset_id": "F001",
            "field": "year",
            "value": "<verified_value>",
            "source_type": "file_content",
            "anchor": "<asset_anchor>",
            "quote": "<verbatim_quote>",
        },
        "claim_item": {
            "question_id": "Q1",
            "text": "<short_answer>",
            "anchor": "<asset_anchor>",
            "quote": "<verbatim_quote>",
        },
        "conflict_disposition": "<asset_id: collision/version conflict and its disposition>",
        "retention_access_confirmation": {
            "asset_id": "F001",
            "retention_period": "<value>",
            "access_scope": "<value>",
            "provenance_receipt": "<value>",
        },
    }
    hints["metadata_dictionary"] = dict(
        fields=TAX["fields"],
        source_type_confidence={
            level: TAX[level] for level in ("high", "medium", "low", "none")
        },
    )
    hints["workflow_note"] = (
        "Do NOT read $S/scripts/*.py source files. Use schemas/*.schema.json and "
        "skeleton_hints.json to edit $W/plan_skeleton.json, $W/payload_skeleton.json "
        "(and optionally $W/draft.md), then run skill_runner.py plan -> execute -> "
        "reconcile -> compile -> audit."
    )
    hints["target_tree_template"] = (
        case.get("target_tree_template") or RULES["target_tree_template"]
    )
    hints["dedup_policy"] = "canonical_ref"
    hints["overwrite_on_collision"] = False
    write_json(work_dir / "skeleton_hints.json", hints)
    payload = read_json(work_dir / "payload_skeleton.json")
    payload["claims"] = [
        dict(
            question_id=q["id"],
            text="{{answer}}",
            anchor="{{asset_anchor}}",
            quote="{{verbatim_quote}}",
        )
        for q in ainv["questions"]
    ]
    payload["uncertainty"] = ["仅对已核验快照负责；缺证问题以 unknown 加 L2/L3 标注。"]
    payload["contract_values"] = {}
    write_json(work_dir / "payload_skeleton.json", payload)
    write_json(
        work_dir / "curation_plan_skeleton.json",
        read_json(work_dir / "plan_skeleton.json"),
    )
    write_json(work_dir / "handoff_payload_skeleton.json", payload)
    return res


def _s11_scaffold_draft(work_dir, *, table_ids=None, hypothesis_ids=None, lock_version="v1"):
    lines_out = [
        "# 交接报告引言草稿",
        "",
        "## 依据",
        "- 本批按工单 {{case_scope}} 核对，规则锁 {{rules_lock}}。",
        "",
        "## 处置",
        "- 同名异质与版本冲突处置：{{conflict_summary}}。",
        "",
        "## 未决风险",
        "- {{open_risks}}。",
        "",
    ]
    text = "\n".join(lines_out)
    assert not has_placeholder_guard(text)
    write(work_dir / "draft_scaffold.md", text)
    draft = work_dir / "draft.md"
    initialized = not draft.exists()
    if initialized:
        write(draft, text)
    return dict(scaffold_written=True, draft_initialized=initialized)


hs._append_trace = _s11_append_trace
hs.emit_skeletons = _s11_emit_skeletons
hs.scaffold_draft = _s11_scaffold_draft
hs.discover_output_contract = lambda case_obj, *a, **k: contract(case_obj)


def _run_script(ctx, name, args, acc):
    cmd = [sys.executable, "-B", str(SCRIPTS / (name + ".py")), *map(str, args)]
    inv_file = ctx.work_dir / "archive_inventory.json"
    n_assets = 0
    if inv_file.is_file():
        try:
            n_assets = len(as_list(load(inv_file).get("assets")))
        except Exception:
            n_assets = 0
    timeout_sec = max(240, min(900, max(1, n_assets) * 6))
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        acc.add(
            name.upper() + "_TIMEOUT",
            f"{name} timed out after {timeout_sec}s",
            path="$." + name,
            fix_hint="Split oversized PDFs/batches or resume after inspecting $W diagnostics.",
        )
        return subprocess.CompletedProcess(cmd, 2, "", "timeout")
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        acc.add(
            name.upper() + "_FAILED",
            detail[:600] or f"{name} exited {proc.returncode}",
            path="$." + name,
            fix_hint="Read the stage diagnostics in $W, fix every reported blocker, then resume.",
        )
    return proc


def _merge_stage_errors(acc, path, code):
    if not path.is_file():
        return
    obj = load(path)
    details = as_list(obj.get("error_details"))
    if details:
        for item in details:
            acc.add(
                item.get("code", code),
                item.get("message", ""),
                path=item.get("path", "$"),
                fix_hint=item.get("fix_hint", ""),
            )
    else:
        for msg in as_list(obj.get("blocking_issues")):
            acc.add(
                code,
                str(msg)[:300],
                path="$",
                fix_hint="Fix the reported blocker and resume from this step.",
            )


def s11_inventory(ctx, acc):
    inv_args = [
        "--input", ctx.input_dir, "--work", ctx.work_dir, "--output", ctx.output_dir,
        "--case", ctx.case_path,
    ]
    if getattr(ctx, "task_path", None):
        inv_args += ["--task", ctx.task_path]
    if os.environ.get("S11_STDLIB_ONLY") == "1":
        inv_args.append("--stdlib-only")
    _run_script(ctx, "archive_inventory", inv_args, acc)
    if acc.has_errors:
        return dict(case_id=None, assets=[], tables=[], faults=[])
    ainv = load(ctx.work_dir / "archive_inventory.json")
    chunks = read_records(ctx.work_dir / "chunks.json")
    roles = {a["asset_id"]: a["role"] for a in ainv["assets"]}
    write_json_records(
        ctx.work_dir / "rule_chunks.json",
        [dict(c, role=roles.get(c["asset_id"], "document")) for c in chunks],
    )
    tables = []
    for a in ainv["assets"]:
        if a.get("rows"):
            cache = f"table_{a['asset_id']}.json"
            write_json(ctx.work_dir / cache, a["rows"])
            tables.append(
                dict(
                    table_id=a["asset_id"],
                    path=a["relpath"],
                    n_rows=len(a["rows"]),
                    columns=list(dict.fromkeys(k for row in a["rows"] for k in row)),
                    cache=cache,
                    faults=a["issues"],
                )
            )
    inv = dict(
        case_id=ainv["case_id"],
        assets=[
            dict(
                asset_id=a["asset_id"],
                path=a["relpath"],
                relpath=a["relpath"],
                sha256=a["sha256"],
                role=a["role"],
                issues=a["issues"],
            )
            for a in ainv["assets"]
        ],
        tables=tables,
        faults=[x["code"] + " " + x["relpath"] for x in ainv["exceptions"]],
        schema_alignment_candidates=[],
    )
    write_json(ctx.work_dir / "data_inventory.json", inv)
    return inv


def s11_plan_schema(ctx):
    return load(ROOT / "schemas/curation_plan.schema.json")


def s11_payload_schema(ctx):
    return load(ROOT / "schemas/handoff_payload.schema.json")


def s11_plan_prefill(ctx):
    ainv = load(ctx.work_dir / "archive_inventory.json")
    case = load(Path(ainv["case_path"]))
    return dict(
        target_tree_template=case.get("target_tree_template")
        or RULES["target_tree_template"],
        naming_rules=dict(template="{filename}"),
        dedup_policy="canonical_ref",
        overwrite_on_collision=False,
        metadata_overrides=[],
        version_overrides=[],
        retention_access_defaults=case.get("retention_access_defaults") or {},
    )


def s11_plan_validate(ctx, plan, acc):
    hits = has_placeholder_guard(plan)
    acc.check(
        not hits,
        "PLACEHOLDER_IN_PLAN",
        f"Plan contains banned placeholder tokens: {hits[:5]}",
        path="$.plan",
        fix_hint="Replace TODO/TBD/FIXME with evidence-backed values or [].",
    )
    acc.check(
        "{{" not in dump(plan),
        "UNFILLED_PLAN_SKELETON",
        "Plan still contains {{...}} skeleton tags",
        path="$.plan",
        fix_hint="Replace {{...}} tags before running plan validation.",
    )
    acc.extend_from_schema_errors(
        validate_against_contract(plan, s11_plan_schema(ctx), return_details=True),
        prefix_code="PLAN_SCHEMA_INVALID",
    )
    if acc.has_errors:
        return dict(plan_valid=False)
    write_json(ctx.work_dir / "curation_plan.json", plan)
    _run_script(
        ctx,
        "version_and_metadata_auditor",
        ["--work", ctx.work_dir, "--plan", ctx.work_dir / "curation_plan.json"],
        acc,
    )
    if acc.has_errors:
        _merge_stage_errors(acc, ctx.work_dir / "version_graph.json", "PLAN_BLOCKED")
    else:
        write_json(ctx.work_dir / "plan_locked.json", plan)
    return dict(plan_valid=not acc.has_errors, locked_path="plan_locked.json")


def s11_execute(ctx, plan, acc, resume_from=None, stdlib_only=False):
    write_json(ctx.work_dir / "curation_plan.json", plan)
    flag = ["--stdlib-only"] if stdlib_only else []
    if resume_from is None or resume_from == "execute":
        _run_script(ctx, "reorg_planner_and_executor", ["--work", ctx.work_dir, "--dry-run", *flag], acc)
        if acc.has_errors:
            return dict(executed=False)
        _run_script(ctx, "reorg_planner_and_executor", ["--work", ctx.work_dir, *flag], acc)
        if acc.has_errors:
            return dict(executed=False)
    _run_script(ctx, "reorg_planner_and_executor", ["--work", ctx.work_dir, "--rollback-verify", *flag], acc)
    if acc.has_errors:
        _merge_stage_errors(acc, ctx.work_dir / "rollback_verification.json", "ROLLBACK_FAILED")
        return dict(executed=False)
    rb = load(ctx.work_dir / "rollback_verification.json")
    ops = Counter(r["action"] for r in load(ctx.work_dir / "reorg_plan.json")["operations"])
    summary = dict(
        operations=dict(ops),
        rollback_status=rb["status"],
        restored_files_count=rb["restored_files_count"],
        hash_match_rate=rb["hash_match_rate"],
    )
    write_json(ctx.work_dir / "execution_results.json", summary)
    return summary


def s11_reconcile(ctx, payload, acc):
    hits = has_placeholder_guard(payload)
    acc.check(
        not hits,
        "PLACEHOLDER_IN_PAYLOAD",
        f"Payload contains banned placeholder tokens: {hits[:5]}",
        path="$.payload",
        fix_hint="Replace TODO/TBD/FIXME with verified answers or unknown plus L2/L3.",
    )
    acc.check(
        "{{" not in dump(payload),
        "UNFILLED_SKELETON",
        "Payload still contains {{...}} skeleton tags",
        path="$.payload",
        fix_hint="Fill every {{answer}}/{{asset_anchor}}/{{verbatim_quote}} from skeleton_hints.json.",
    )
    acc.extend_from_schema_errors(
        validate_against_contract(payload, s11_payload_schema(ctx), return_details=True),
        prefix_code="PAYLOAD_SCHEMA_INVALID",
    )
    if acc.has_errors:
        return dict(reconciled=False)
    write_json(ctx.work_dir / "handoff_payload.json", payload)
    _run_script(
        ctx,
        "handoff_reconciler",
        ["--work", ctx.work_dir, "--case", ctx.case_path,
         "--payload", ctx.work_dir / "handoff_payload.json"],
        acc,
    )
    if acc.has_errors:
        _merge_stage_errors(acc, ctx.work_dir / "reconciled_handoff.json", "RECONCILE_BLOCKED")
        return dict(reconciled=False)
    r = load(ctx.work_dir / "reconciled_handoff.json")
    write_json(
        ctx.work_dir / "reconciled_metrics.json",
        dict(
            conservation=r["conservation"],
            claims=len(r["claims"]),
            blocking_issues=r["blocking_issues"],
        ),
    )
    return dict(reconciled_assets=len(r["manifest"]), claims=len(r["claims"]))


def s11_compile(ctx, acc):
    args = ["--work", ctx.work_dir, "--case", ctx.case_path,
            "--output", ctx.output_dir, "--append-missing-claims"]
    draft = ctx.work_dir / "draft.md"
    if draft.is_file():
        dtxt = draft.read_text("utf8")
        if "{{" in dtxt or has_placeholder_guard(dtxt):
            acc.add(
                "PLACEHOLDER_IN_DRAFT",
                "draft.md contains unfilled {{...}} or placeholder tokens",
                path="$.draft",
                fix_hint="Edit or remove $W/draft.md before running compile.",
            )
            return dict(compiled=False)
        args += ["--draft-report", draft]
    _run_script(ctx, "contract_compiler", args, acc)
    return dict(
        result="result.json",
        report="archive_handoff_report.md",
        brief="final_reply_brief.md",
    )


def s11_audit(ctx, acc):
    _run_script(
        ctx,
        "consistency_auditor",
        ["--work", ctx.work_dir, "--case", ctx.case_path, "--output", ctx.output_dir],
        acc,
    )
    gate_path = ctx.work_dir / "gate_report.json"
    gate = load(gate_path) if gate_path.is_file() else {}
    if acc.has_errors:
        _merge_stage_errors(acc, gate_path, "AUDIT_BLOCKED")
    return dict(
        gate_status=gate.get("status", "partial"),
        gates_passed=sum(as_dict(gate.get("gates")).values()),
    )


def build_adapter():
    return PipelineAdapter(
        name="s11_archive_versioning",
        skill_dir=ROOT,
        entry_script="scripts/skill_runner.py",
        inventory_fn=s11_inventory,
        plan_schema_fn=s11_plan_schema,
        payload_schema_fn=s11_payload_schema,
        plan_prefill_fn=s11_plan_prefill,
        plan_validate_fn=s11_plan_validate,
        execute_fn=s11_execute,
        reconcile_fn=s11_reconcile,
        compile_fn=s11_compile,
        audit_fn=s11_audit,
    )


_STOP_TOKENS = {
    "什么", "多少", "哪些", "哪个", "是否", "如何", "怎么", "哪里", "以及", "还是", "或者",
    "现行", "当前", "历史", "旧版", "规程", "文件", "资料", "对比", "变化", "差异", "请问", "说明", "规定", "要求",
    "记录", "之中", "中的", "的是", "核心", "数值", "情况", "结果",
    "what", "which", "where", "when", "who", "how", "is", "are", "the", "and", "for", "with",
    "of", "in", "on", "to", "value", "values", "record", "records", "jsonl", "csv", "pdf", "md",
    "current", "latest", "old", "previous", "compare", "versus", "vs", "file", "files",
}

_BILINGUAL_SYNONYMS = {
    "温度": ["temperature", "temp", "℃"],
    "资助": ["grant", "fund", "funding"],
    "基金": ["grant", "fund", "funding"],
    "致谢": ["acknowledg", "author contributions", "funding"],
    "作者": ["author", "authors"],
    "年份": ["year", "date"],
    "样本": ["sample", "specimen", "batch"],
    "样品": ["sample", "specimen"],
    "阈值": ["threshold", "limit", "max", "上限"],
    "上限": ["limit", "max", "maximum", "不超过"],
    "电压": ["voltage", "volt"],
    "半衰期": ["半衰期", "half-life", "halflife", "t1/2"],
    "放射性": ["radioactive", "decay", "isotope"],
    "系数": ["coefficient", "factor", "ratio"],
    "项目": ["project", "program"],
    "规程": ["protocol", "procedure"],
    "温度上限": ["温度", "不得超过", "不超过", "上限", "temperature", "max", "limit"],
    "仪器": ["instrument", "device", "equipment", "model"],
    "型号": ["model", "type"],
    "批次": ["batch", "lot", "sample_batch"],
    "保存期限": ["retention", "retention_period"],
    "权限": ["access", "access_scope", "permission"],
    "交接": ["handoff", "provenance", "receipt"],
    "来源": ["source", "provenance", "origin"],
    "结论": ["conclusion", "result", "finding"],
    "摘要": ["abstract", "summary"],
    "浓度": ["concentration", "conc"],
    "压力": ["pressure"],
    "时间": ["time", "duration", "minutes", "hours"],
}


def _extract_query_groups(q_text):
    norm = re.sub(r"[？?。，,、；;：:！!（）()\[\]{}'\"]+", " ", as_str(q_text).lower())
    groups = []
    for tok in re.findall(r"[a-z0-9_.-]{2,}", norm):
        if tok not in _STOP_TOKENS:
            groups.append([tok])
    # Split Chinese text around common particles to form semantic phrases
    clean_zh = re.sub(r"(?:现行|当前|历史|旧版|规程|[的是在了和与中把被让给向从第号])", " ", norm)
    for seg in re.findall(r"[\u4e00-\u9fff]{2,}", clean_zh):
        if seg in _STOP_TOKENS:
            continue
        syns = set()
        if seg in _BILINGUAL_SYNONYMS:
            syns.update(_BILINGUAL_SYNONYMS[seg])
        # Build 2-grams only as fallback within this concept group, plus bilingual synonyms
        group_terms = [seg]
        for k in range(len(seg) - 1):
            bg = seg[k : k + 2]
            if bg not in _STOP_TOKENS:
                group_terms.append(bg)
                if bg in _BILINGUAL_SYNONYMS:
                    syns.update(_BILINGUAL_SYNONYMS[bg])
        if syns:
            group_terms.extend(sorted(syns))
        elif len(seg) >= 4:
            # Long specific Chinese noun (e.g. 放射性, 半衰期, 火星基地): require full term or >=2 2-grams, avoid single generic 2-gram false match
            group_terms = [seg]
        groups.append(list(dict.fromkeys(group_terms)))
    return groups


def _auto_build_payload(work_dir):
    ainv = load(work_dir / "archive_inventory.json")
    g = load(work_dir / "version_graph.json")
    chunks = read_records(work_dir / "chunks.json")
    canonical = as_dict(g.get("canonical_ref"))
    statuses = as_dict(g.get("statuses"))
    assets_by_id = {a["asset_id"]: a for a in ainv.get("assets", [])}
    asset_roles = {aid: a.get("role", "") for aid, a in assets_by_id.items()}
    asset_relpaths = {aid: as_str(a.get("relpath")).lower() for aid, a in assets_by_id.items()}
    row_headers_by_asset = {}
    row_col_values = {}
    for aid, a in assets_by_id.items():
        rows_list = as_list(a.get("rows"))
        if not rows_list:
            continue
        hdr_keys = [str(k).lower() for k in rows_list[0].keys() if not str(k).startswith("_")]
        row_headers_by_asset[aid] = hdr_keys
        rlines = a.get("row_lines")
        for ridx, rdict in enumerate(rows_list):
            ln_no = rlines[ridx] if (rlines and ridx < len(rlines)) else (ridx + 2)
            non_empty_cols = [str(k).lower() for k, v in rdict.items() if not str(k).startswith("_") and as_str(v).strip()]
            row_col_values[(aid, ln_no)] = non_empty_cols

    raw_body = [
        c for c in chunks
        if not c.get("in_references")
        and as_str(c.get("text")).strip()
        and not re.fullmatch(r"[\s|:-]+", as_str(c.get("text")).strip())
        and not as_str(c.get("text")).strip().startswith("#")
    ]
    # Also synthesize adjacent-line pairs on same page/line block for hyphenated or 2-line answers
    body_chunks = list(raw_body)
    for idx_b in range(len(raw_body) - 1):
        c1, c2 = raw_body[idx_b], raw_body[idx_b + 1]
        if (
            c1.get("asset_id") == c2.get("asset_id")
            and c1.get("page") == c2.get("page")
            and 1 <= (c2.get("line", 0) - c1.get("line", 0)) <= 2
            and not assets_by_id.get(c1.get("asset_id"), {}).get("rows")
        ):
            t1, t2 = as_str(c1.get("text")).strip(), as_str(c2.get("text")).strip()
            joined = (t1[:-1] + t2) if t1.endswith("-") else (t1 + " " + t2)
            if len(joined) <= 320:
                body_chunks.append({**c1, "text": joined, "_is_pair": True})

    def _chunk_status(c):
        aid = c.get("asset_id", "")
        prim = canonical.get(aid, aid)
        return statuses.get(prim, "retained")

    def _score_chunk(c, groups):
        if not groups:
            return 0.0
        txt = as_str(c.get("text"))
        low = txt.lower()
        aid = c.get("asset_id", "")
        rel_low = asset_relpaths.get(aid, "")
        rel_name = Path(rel_low).name if rel_low else ""
        tbl_cols = row_col_values.get((aid, c.get("line")), [])
        is_tbl_header = (aid in row_headers_by_asset) and (c.get("line") == 1) and not tbl_cols
        ctx_extra = " ".join([rel_name, *tbl_cols]).lower()
        matched_groups = 0
        detail_score = 0.0
        for grp in groups:
            best_g = 0.0
            for t in grp:
                if t in low:
                    best_g = max(best_g, 2.0 if len(t) >= 3 else 1.2)
                elif ctx_extra and t in ctx_extra:
                    best_g = max(best_g, 1.5 if len(t) >= 3 else 1.0)
            if best_g > 0:
                matched_groups += 1
                detail_score += best_g
        if matched_groups == 0:
            return 0.0
        coverage = matched_groups / len(groups)
        # Prevent single generic token match when question has multiple distinct concepts
        if len(groups) >= 3 and matched_groups < 2:
            return 0.0
        if len(groups) == 2 and coverage < 0.5:
            return 0.0
        bonus = coverage * 2.0
        if re.search(r"[:=：]|\d", txt):
            bonus += 0.6
        if tbl_cols:
            bonus += 0.9
        if is_tbl_header:
            bonus -= 1.0
        if c.get("_is_pair"):
            bonus -= 0.15
        if re.match(r"^\s*(?:supersedes|derived_revision|companion_supplement)\s*:", low):
            bonus -= 1.5
        if asset_roles.get(aid, "") in ("protocol_or_note", "document_manuscript", "admin_version_note", "research_data"):
            bonus += 0.4
        if len(txt) < 6 or len(txt) > 360:
            bonus -= 0.3
        return detail_score + bonus

    def _safe_answer_from_quote(q_line):
        clean_line = re.sub(r"\s+", " ", as_str(q_line)).strip()
        if len(clean_line) > 220:
            cut = clean_line[:217]
            # Avoid splitting in the middle of a number or identifier token
            if re.search(r"[A-Za-z0-9.]$", cut) and re.match(r"^[A-Za-z0-9.]", clean_line[217:]):
                cut = re.sub(r"\s+\S*$", "", cut) or cut
            clean_line = cut.rstrip() + "..."
        return clean_line or "unknown"

    claims_out = []
    for q in as_list(ainv.get("questions")):
        qid = q["id"]
        q_text = as_str(q.get("question"))
        groups = _extract_query_groups(q_text)
        is_history = bool(re.search(
            r"历史|旧版|曾|对比|变化|差异|取代|\b(?:old|previous|superseded|compare|versus|vs)\b",
            q_text,
            re.I | re.ASCII,
        ))
        is_current = bool(re.search(r"现行|当前|\b(?:current|latest)\b", q_text, re.I | re.ASCII))

        valid_cur = []
        valid_old = []
        for c in body_chunks:
            st = _chunk_status(c)
            sc = _score_chunk(c, groups)
            if sc < 1.5:
                continue
            if st in ("current_effective", "retained"):
                valid_cur.append((sc + (0.5 if st == "current_effective" else 0.0), c))
            elif st == "superseded":
                valid_old.append((sc, c))

        valid_cur.sort(key=lambda x: (-x[0], x[1]["anchor"]))
        valid_old.sort(key=lambda x: (-x[0], x[1]["anchor"]))

        if is_history and valid_cur and valid_old:
            cur_c = valid_cur[0][1]
            old_c = valid_old[0][1]
            cur_ans = _safe_answer_from_quote(cur_c["text"])
            old_ans = _safe_answer_from_quote(old_c["text"])
            combined = f"现行：{cur_ans}；旧版：{old_ans}"
            if len(combined) > 220:
                combined = combined[:217] + "..."
            claims_out.append(
                dict(
                    question_id=qid,
                    text=combined,
                    anchors=[cur_c["anchor"], old_c["anchor"]],
                    quotes=[cur_c["text"], old_c["text"]],
                )
            )
        elif valid_cur and not (is_current and _chunk_status(valid_cur[0][1]) not in ("current_effective", "retained")):
            best_c = valid_cur[0][1]
            claims_out.append(
                dict(
                    question_id=qid,
                    text=_safe_answer_from_quote(best_c["text"]),
                    anchor=best_c["anchor"],
                    quote=best_c["text"],
                )
            )
        elif not is_current and is_history and valid_old:
            old_c = valid_old[0][1]
            claims_out.append(
                dict(
                    question_id=qid,
                    text=_safe_answer_from_quote(old_c["text"]),
                    anchor=old_c["anchor"],
                    quote=old_c["text"],
                )
            )
        else:
            claims_out.append(dict(question_id=qid, text="unknown", level="L2"))

    dispositions = [
        f"{cf.get('group_id', 'K')}: {cf.get('from')} vs {cf.get('to')} ({cf.get('relation')}) 隔离保留不覆盖"
        for cf in as_list(g.get("conflicts"))
    ]
    return dict(
        claims=claims_out,
        uncertainty=["仅对当前静态可读快照与核验引句负责；缺证项以 unknown 标注。"],
        conflict_dispositions=dispositions,
        contract_values={},
    )


def _auto_build_draft(work_dir):
    r = load(work_dir / "reconciled_handoff.json")
    g = load(work_dir / "version_graph.json")
    c = r["conservation"]
    rb = r["rollback_verification"]
    lines_out = [
        "### 依据与范围",
        f"- 静态盘点发现原件 {c['total_discovered_non_control_files']} 份（展开成员另计 {c['extracted_members_total']} 份），落盘实体 {c['staged_actual_file_count']} 份，沙箱还原 {rb['restored_files_count']} 份（哈希匹配率 {c['hash_match_rate']}）。",
        "",
        "### 处置与边界",
        f"- 归档保留 {c['retained_primary_count']} 份，去重引用 {c['deduplicated_ref_count']} 份，冲突隔离 {c['conflict_quarantined_count']} 份，异常跳过 {c['unreadable_or_exception_skipped_count']} 份。",
        f"- 版本谱系 {len(as_list(g.get('lineages')))} 条，版本及伴随边 {len(as_list(g.get('edges')))} 条，核验句链 {len(as_list(r.get('claims')))} 条；详表见 `archive_manifest.csv` 与 `version_and_tx_log.csv`。",
        "",
    ]
    return "\n".join(lines_out)

def _archive_downstream_on_rollback(work_dir, target_step):
    step_order = ["bootstrap", "inventory", "plan", "execute", "reconcile", "compile", "audit"]
    if target_step not in step_order:
        return
    idx = step_order.index(target_step)
    buckets = []
    if idx <= step_order.index("execute"):
        buckets.extend(["staged_archive", "reorg_plan.json", "rollback_manifest.json", "rollback_verification.json", "execution_results.json"])
    if idx <= step_order.index("plan"):
        buckets.extend(["version_graph.json", "rules_lock.json", "plan_locked.json", "curation_plan.json"])
    if idx <= step_order.index("reconcile"):
        buckets.extend(["reconciled_handoff.json", "reconciled_metrics.json", "verified_handoff_snippet.md", "handoff_payload.json"])
    if idx <= step_order.index("compile"):
        buckets.extend(["candidate.json"])
    if idx <= step_order.index("audit"):
        buckets.extend(["gate_report.json"])
    existing = [b for b in buckets if (work_dir / b).exists()]
    rb_dir = None
    if existing:
        rb_dir = mkdir(work_dir / "_audit" / ("rollback_" + digest(now())[:8]))
        for b in existing:
            src = work_dir / b
            shutil.move(str(src), str(rb_dir / b))
    if idx <= step_order.index("execute") and (work_dir / "state.json").is_file():
        try:
            out_dir = Path(load(work_dir / "state.json").get("output_dir") or "")
            if out_dir.is_dir() and (out_dir / "archive_tree").exists():
                if rb_dir is None:
                    rb_dir = mkdir(work_dir / "_audit" / ("rollback_" + digest(now())[:8]))
                shutil.move(str(out_dir / "archive_tree"), str(rb_dir / "archive_tree_out"))
        except Exception:
            pass


def _run_auto_v3(adapter, argv):
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--work", required=True)
    ap.add_argument("--input")
    ap.add_argument("--output")
    ap.add_argument("--case")
    ap.add_argument("--task")
    ap.add_argument("--plan")
    ap.add_argument("--payload")
    ap.add_argument("--resume-from")
    ap.add_argument("--stdlib-only", action="store_true")
    known, _ = ap.parse_known_args(argv[1:])

    w = Path(known.work)
    mgr = hs.StateManager(w)
    st = mgr.load() if mgr.exists() else {}
    st_paths = as_dict(st.get("paths"))
    inp = known.input or st.get("input_dir") or st_paths.get("input")
    out = known.output or st.get("output_dir") or st_paths.get("output")
    extra_io = []
    if inp:
        extra_io += ["--input", str(inp)]
    if out:
        extra_io += ["--output", str(out)]
    if known.case:
        extra_io += ["--case", str(known.case)]
    if known.task:
        extra_io += ["--task", str(known.task)]

    steps = ["bootstrap", "inventory", "plan", "execute", "reconcile", "compile", "audit"]
    start_step = hs.normalize_step_name(known.resume_from) if known.resume_from else None
    if start_step is None and st.get("completed_steps"):
        done = set(st["completed_steps"])
        start_step = next((s for s in steps if s not in done), "audit")
    start_idx = steps.index(start_step) if start_step in steps else 0

    prev_stdlib_env = os.environ.get("S11_STDLIB_ONLY")
    if known.stdlib_only:
        os.environ["S11_STDLIB_ONLY"] = "1"
    try:
        return _run_auto_v3_steps(adapter, w, extra_io, start_idx, known)
    finally:
        if prev_stdlib_env is None:
            os.environ.pop("S11_STDLIB_ONLY", None)
        else:
            os.environ["S11_STDLIB_ONLY"] = prev_stdlib_env


def _run_auto_v3_steps(adapter, w, extra_io, start_idx, known):
    def _step_ok(step_name, sub_argv):
        return run_cli(adapter, sub_argv)

    if start_idx <= 0:
        rc = _step_ok("bootstrap", ["bootstrap", "--work", str(w), *extra_io])
        if rc != 0:
            return rc
    if start_idx <= 1:
        rc = _step_ok("inventory", ["inventory", "--work", str(w), "--bootstrap", *extra_io])
        if rc != 0:
            return rc
    if start_idx <= 2:
        if not (w / "plan_skeleton.json").is_file() or not (w / "payload_skeleton.json").is_file():
            rc = _step_ok("plan", ["plan", "--work", str(w), "--emit-skeleton"])
            if rc != 0:
                return rc
        plan_candidate = None
        for cand_p in [
            known.plan,
            str(w / "plan.json") if (w / "plan.json").is_file() else None,
            str(w / "curation_plan_skeleton.json") if (w / "curation_plan_skeleton.json").is_file() else None,
            str(w / "plan_skeleton.json") if (w / "plan_skeleton.json").is_file() else None,
        ]:
            if cand_p and Path(cand_p).is_file():
                txt = Path(cand_p).read_text("utf8")
                if "{{" not in txt and not has_placeholder_guard(txt):
                    plan_candidate = cand_p
                    break
        if plan_candidate is None:
            pref = s11_plan_prefill(type("_C", (), {"work_dir": w})())
            auto_plan = w / "plan_auto.json"
            write_json(auto_plan, pref)
            plan_candidate = str(auto_plan)
        rc = _step_ok("plan", ["plan", "--work", str(w), "--plan", plan_candidate])
        if rc != 0:
            return rc
    if start_idx <= 3:
        ex_argv = ["execute", "--work", str(w)]
        if known.stdlib_only:
            ex_argv.append("--stdlib-only")
        rc = _step_ok("execute", ex_argv)
        if rc != 0:
            return rc
    if start_idx <= 4:
        pay_candidate = None
        for cand_pay in [
            known.payload,
            str(w / "payload.json") if (w / "payload.json").is_file() else None,
            str(w / "handoff_payload.json") if (w / "handoff_payload.json").is_file() else None,
            str(w / "payload_skeleton.json") if (w / "payload_skeleton.json").is_file() else None,
        ]:
            if cand_pay and Path(cand_pay).is_file():
                txt = Path(cand_pay).read_text("utf8")
                if "{{" not in txt and not has_placeholder_guard(txt):
                    pay_candidate = cand_pay
                    break
        if pay_candidate is None:
            auto_pay = _auto_build_payload(w)
            auto_pay_path = w / "payload_auto.json"
            write_json(auto_pay_path, auto_pay)
            pay_candidate = str(auto_pay_path)
        rc = _step_ok("reconcile", ["reconcile", "--work", str(w), "--payload", pay_candidate])
        if rc != 0:
            return rc
    if start_idx <= 5:
        draft_p = w / "draft.md"
        if not draft_p.is_file() or "{{" in draft_p.read_text("utf8") or has_placeholder_guard(draft_p.read_text("utf8")):
            write(draft_p, _auto_build_draft(w))
        rc = _step_ok("compile", ["compile", "--work", str(w)])
        if rc != 0:
            return rc
    if start_idx <= 6:
        rc = _step_ok("audit", ["audit", "--work", str(w)])
        if rc != 0:
            return rc
    return 0


def main(argv=None):
    args_list = list(sys.argv[1:] if argv is None else argv)
    adapter = build_adapter()
    if args_list and args_list[0] == "run-auto":
        return _run_auto_v3(adapter, args_list)
    if args_list and args_list[0] == "execute":
        ap = argparse.ArgumentParser(add_help=False)
        ap.add_argument("--work")
        ap.add_argument("--rollback-to")
        ap.add_argument("--resume-from")
        known, _ = ap.parse_known_args(args_list[1:])
        if known.work and known.rollback_to:
            target = hs.normalize_step_name(known.rollback_to)
            _archive_downstream_on_rollback(Path(known.work), target)
        if known.work and known.resume_from and not known.rollback_to:
            w = Path(known.work)
            mgr = hs.StateManager(w)
            if mgr.exists():
                prev_st = mgr.load()
                rc = run_cli(adapter, args_list)
                norm_res = hs.normalize_step_name(known.resume_from)
                if rc == 0 and prev_st.get("status") == "complete" and norm_res in ("reconcile", "compile", "audit"):
                    cur_st = mgr.load()
                    cur_st["status"] = "complete"
                    cur_st["completed_steps"] = prev_st.get("completed_steps", cur_st.get("completed_steps"))
                    cur_st["current_step"] = prev_st.get("current_step", "audit")
                    cur_st["next_cmd"] = prev_st.get("next_cmd", "")
                    mgr.save(cur_st)
                return rc
    return run_cli(adapter, argv)


if __name__ == "__main__":
    raise SystemExit(main())
