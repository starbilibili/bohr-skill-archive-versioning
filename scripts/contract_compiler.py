"""Contract-first projection and deterministic renderers."""

from handoff_reconciler import *
from harness_core.bootstrap_skeleton import has_placeholder_guard
from harness_core.skill_runner import StateManager

OUT = [
    "result.json",
    "archive_manifest.csv",
    "version_and_tx_log.csv",
    "archive_handoff_report.md",
    "tool_trace.json",
    "final_reply_brief.md",
    "gate_report.json",
]


def csv_bytes(rows, headers):
    s = io.StringIO(newline="")
    writer = csv.DictWriter(s, fieldnames=headers, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow(
            {k: dump(x) if isinstance(x, (list, dict)) else x for k, x in r.items()}
        )
    return s.getvalue().encode("utf-8-sig")


def csvs(r, g, log):
    rows = []
    for a in r["manifest"]:
        md = g["metadata_records"][a["asset_id"]]
        rows.append(
            {
                **a,
                **{k: x["value"] or "unknown" for k, x in md.items()},
                **{k + "_source": x["source_type"] for k, x in md.items()},
                "provenance": md,
            }
        )
    fields = [
        "asset_id",
        "parent_archive_id",
        "source_relpath",
        "source_sha256",
        "target_relpath",
        "target_sha256",
        "canonical_ref",
        "action",
        "original_mode",
        "version_status",
        "role",
        "issues",
        *TAX["fields"],
        *[k + "_source" for k in TAX["fields"]],
        "provenance",
    ]
    tx = (
        g["edges"]
        + [dict(action="DIFF", **v) for v in g["version_diffs"]]
        + log
        + [dict(action="ROLLBACK_VERIFY", **r["rollback_verification"])]
    )
    return [
        csv_bytes(rows, fields),
        csv_bytes(tx, list(dict.fromkeys(k for row in tx for k in row))),
    ]


def brief(r, status):
    c = r["conservation"]
    rb = r["rollback_verification"]
    findings = [
        f"原件 {c['total_discovered_non_control_files']} 份：保留 {c['retained_primary_count']}，"
        f"去重引用 {c['deduplicated_ref_count']}，隔离 {c['conflict_quarantined_count']}，"
        f"跳过 {c['unreadable_or_exception_skipped_count']}；展开成员另计 {c['extracted_members_total']}。",
        f"落盘实体 {c['staged_actual_file_count']} 份，沙箱还原 {rb['restored_files_count']} 份，"
        f"哈希匹配率 {rb['hash_match_rate']}，核验句链 {len(r['claims'])} 条。",
        "版本裁决、冲突处置与异常边界见报告第三至六章。",
    ]
    gaps = [str(x).rstrip("。；; ") for x in (r["blocking_issues"] or r["uncertainty"])[:3] if str(x).strip()]
    return compile_final_reply_brief(
        status=status,
        deliverables=["$O/" + n for n in OUT] + ["$O/archive_tree/"],
        findings=findings,
        warnings_or_gaps=gaps,
    )


def report(inv, r, g, draft, append):
    result = [
        f"# 资料交接 · {inv['case_id']}",
        "## 一、范围与工单",
        draft,
        "## 二、原始路径与归档树",
        table(
            [["原路径", "动作", "目标", "引用"], ["---"] * 4]
            + [
                [
                    a["source_relpath"],
                    a["action"],
                    a["target_relpath"],
                    a["canonical_ref"],
                ]
                for a in r["manifest"]
            ]
        ),
        "## 三、版本关系",
        "```mermaid\ngraph LR\n"
        + "\n".join(
            f"  {e['from']} -->|{e['relation']}| {e['to']}"
            for e in g["edges"]
            if e["relation"]
            in ("supersedes", "derived_revision", "identical_duplicate")
        )
        + "\n```",
        "逐段修订及参数见 version_and_tx_log.csv 的 DIFF 行。",
        "## 四、守恒与冲突",
    ]
    body, chain = snippet(r, g).split("### 核验句链\n", 1)
    dispositions = r["conflict_dispositions"]
    if dispositions and all(isinstance(x, dict) for x in dispositions):
        headers = list(dict.fromkeys(k for x in dispositions for k in x))
        rendered = md_table(headers, [[x.get(k) for k in headers] for x in dispositions])
    else:
        rendered = md_bullets(str(x) for x in dispositions)
    result.extend(
        [
            body.replace("### 元数据出处", "## 五、元数据与长期交接"),
            rendered,
            "## 六、异常、权限与恢复",
            "\n".join("- " + str(x) for x in r["uncertainty"] + r["blocking_issues"]),
            f"已还原 {r['rollback_verification']['restored_files_count']} 份可读原件。跳过项若有哈希，恢复依赖原始库。未授权或损坏项请重新交付。",
            "## 七、核验句链",
        ]
    )
    result.extend(
        line(c)
        for c in r["claims"]
        if line(c) not in draft and (append or c.get("dimension") in DIMENSIONS)
    )
    return "\n\n".join(result) + "\n"


def project(inv, r, g, schema, notes, projection):
    counts = r["conservation"]
    data = dict(
        case_id=inv["case_id"],
        summary=f"原件 {counts['total_discovered_non_control_files']}，落盘实体 {counts['staged_actual_file_count']}，详见归档清单。",
        inventory=inv["assets"],
        sources=[
            dict(asset_id=a["asset_id"], path=a["relpath"], sha256=a["sha256"])
            for a in inv["assets"]
        ],
        exceptions=inv["exceptions"],
        version_graph=g,
        metadata_records=g["metadata_records"],
        conflicts=g["conflicts"],
        change_records=r["manifest"],
        reconcile_sha256=digest(r),
    )
    data.update(
        {k: v for k, v in r.items() if k not in ("payload_path", "contract_values")}
    )
    for k, v in r["contract_values"].items():
        require(k not in data and k != "status", "reserved field " + k)
        data[k] = v
    for k, path in as_dict(projection).items():
        require(
            k
            not in (
                "case_id",
                "status",
                "conservation",
                "claims",
                "manifest",
                "uncertainty",
                "sources",
                "version_graph",
                "change_records",
            ),
            "projection reserved",
        )
        v = data
        for token in path.removeprefix("$.").split("."):
            v = v[token] if isinstance(v, dict) else v[int(token)]
        data[k] = v
    alias_sources = {
        "total_files": counts.get("total_discovered_non_control_files"),
        "file_count": counts.get("total_discovered_non_control_files"),
        "retained_count": counts.get("retained_primary_count"),
        "dedup_count": counts.get("deduplicated_ref_count"),
        "conflict_count": counts.get("conflict_quarantined_count"),
        "skipped_count": counts.get("unreadable_or_exception_skipped_count"),
        "version_edges": g.get("edges"),
        "edges": g.get("edges"),
        "statuses": g.get("statuses"),
        "rollback": r.get("rollback_verification"),
        "deliverables": ["$O/" + n for n in OUT] + ["$O/archive_tree/"],
    }
    case_data = load(inv["case_path"]) if Path(inv["case_path"]).is_file() else {}
    for req_k in as_list(schema.get("required")):
        if req_k in data or req_k == "status":
            continue
        if req_k in case_data and req_k not in TAX["skip_keys"]:
            data[req_k] = case_data[req_k]
        elif req_k in alias_sources and alias_sources[req_k] is not None:
            data[req_k] = alias_sources[req_k]

    summary_text = data["summary"]
    summary_obj = {**counts, "text": summary_text, "conservation": counts}
    specs = list(property_specs(schema, "summary"))
    sub = deref(specs[0], schema) if specs else {}
    sub = sub if isinstance(sub, dict) else {}
    summary_candidates = []
    t_decl = sub.get("type")
    if t_decl == "object" or (isinstance(t_decl, list) and "object" in t_decl):
        summary_candidates = [summary_obj, summary_text]
    elif t_decl == "array" or (isinstance(t_decl, list) and "array" in t_decl):
        summary_candidates = [[summary_text], summary_text]
    elif any(k in sub for k in ("anyOf", "oneOf", "allOf")):
        summary_candidates = [summary_text, summary_obj, [summary_text]]
    else:
        summary_candidates = [summary_text]

    obj = None
    last_problems = None
    for cand_summary in summary_candidates:
        trial_data = dict(data, summary=cand_summary)
        trial_obj = with_status(trial_data, schema, True)
        trial_obj = prune_closed(trial_obj, schema, schema)
        probs = validate_against_contract(trial_obj, schema, notes)
        if not probs:
            obj = trial_obj
            break
        last_problems = probs
    if obj is None:
        trial_data = dict(data, summary=summary_candidates[0])
        obj = prune_closed(with_status(trial_data, schema, True), schema, schema)
        problems = last_problems or validate_against_contract(obj, schema, notes)
        require(not problems, "contract " + str(problems[:4]))

    if "uncertainty" in obj:
        obj["uncertainty"] = obj["uncertainty"] + notes
    return obj


def candidate(w, inv, g, r, options):
    schema, notes = contract(load(inv["case_path"]))
    full_obj = project(inv, r, g, schema, notes, options["projection"])
    bounded_obj, result_full = compress_result(full_obj, schema, notes)
    draft = readable(options["draft"]).read_text() if options["draft"] else ""
    require("{{" not in draft and not has_placeholder_guard(draft), "PLACEHOLDER_IN_DRAFT")
    audit_numbers(draft, r["conservation"])
    res = dict(
        result=bounded_obj,
        report=report(inv, r, g, draft, options["append"]),
        advisory_issues=notes,
        options=options,
        reconcile_sha256=digest(r),
        inventory_sha256=digest(inv),
        rules_sha256=g["rules_sha256"],
        reorg_sha256=r["reorg_sha256"],
    )
    if result_full is not None:
        res["result_full"] = result_full
    return res


def main():
    ap = parser("case", "output", "draft-report")
    ap.add_argument("--append-missing-claims", action="store_true")
    ap.add_argument("--projection")
    a = ap.parse_args()
    w = a.work
    inv = inventory(w)
    o = a.output or Path(inv["output"])
    require(
        str(o) == inv["output"] and (not a.case or sha(a.case) == inv["case_sha256"]),
        "case/output mismatch",
    )
    g, p = locked(w, inv)
    r = load(w / "reconciled_handoff.json")
    plan = paths(inv, g, p)
    log = check(w, inv, g, plan)
    draft = a.draft_report or w / "draft.md"
    x = a.projection
    options = dict(
        projection=(
            (json.loads(x) if x.lstrip().startswith("{") else load(x)) if x else {}
        ),
        draft=str(draft) if draft.exists() else None,
        append=a.append_missing_claims,
    )
    c = candidate(w, inv, g, r, options)
    schema, _ = contract(load(inv["case_path"]))
    interim = with_status(c["result"], schema, False)
    dest = absolute(o / "archive_tree")
    targets = expected(plan, g)
    if dest.exists():
        require(tree(dest) == targets, "TAMPERED_TARGET_GUARD")
    else:
        # A failed export must never leave a partially populated archive_tree.
        with tempfile.TemporaryDirectory(dir=o) as temporary:
            pending = mkdir(Path(temporary) / "tree")
            for rel, h in targets.items():
                publish(w / "staged_archive" / rel, pending / rel, h)
            require(tree(pending) == targets, "HASH_MISMATCH_ABORT")
            chmod(pending, 0o755)
            os.replace(pending, dest)
    write(o / OUT[0], interim)
    if c.get("result_full") is not None:
        write(o / "_index/result_full.json", with_status(c["result_full"], schema, False))
    for file, b in zip(OUT[1:3], csvs(r, g, log)):
        write(o / file, b)
    write(o / OUT[3], c["report"])
    write(o / OUT[5], brief(r, interim.get("status") or "partial"))
    write(w / "candidate.json", c)
    trace(w, "contract_compile", digest(r), digest(c))
    write(o / OUT[4], lines(w / "tool_trace.json"))
    if (w / "state.json").exists():
        StateManager(w).record_step_ok(
            "compile",
            artifacts={"candidate": "candidate.json"},
            next_cmd=f'python3 -B "{ROOT / "scripts/skill_runner.py"}" audit --work "$W"',
        )
    print("candidate pending audit")


if __name__ == "__main__":
    run(main)
