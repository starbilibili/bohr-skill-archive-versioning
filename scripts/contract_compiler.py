"""Contract-first projection and deterministic renderers."""

from handoff_reconciler import *

OUT = [
    "result.json",
    "archive_manifest.csv",
    "version_and_tx_log.csv",
    "archive_handoff_report.md",
    "tool_trace.json",
    "final_reply_brief.md",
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
    return (
        f"交接状态 {str(status)[:40]}。发现 {c['total_discovered_non_control_files']} 份原件，保留 {c['retained_primary_count']}，去重引用 {c['deduplicated_ref_count']}，隔离 {c['conflict_quarantined_count']}，跳过 {c['unreadable_or_exception_skipped_count']}。展开成员另计 {c['extracted_members_total']}。请核对报告第六章及权限范围。\n"
        + "\n".join("/app/output/" + n for n in OUT + ["archive_tree/"])
        + "\n"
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
    result.extend(
        [
            body.replace("### 元数据出处", "## 五、元数据与长期交接"),
            dump(r["conflict_dispositions"]),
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
    root = deref(schema, schema)
    props = as_dict(root.get("properties"))
    sub = deref(as_dict(props.get("summary")), schema)
    if sub.get("type") == "object":
        d = {**counts, "text": data["summary"], "conservation": counts}
        data["summary"] = {
            k: v
            for k, v in d.items()
            if sub.get("additionalProperties") != False
            or k in as_dict(sub.get("properties"))
        }
    if sub.get("type") == "array":
        data["summary"] = [data["summary"]]
    if root.get("additionalProperties") is False:
        data = {k: v for k, v in data.items() if k in props or k == "case_id"}
    obj = with_status(data, schema, True)
    validate_against_contract(obj, schema, notes)
    if "uncertainty" in obj:
        obj["uncertainty"] = obj["uncertainty"] + notes
    return obj


def candidate(w, inv, g, r, options):
    schema, notes = contract(load(inv["case_path"]))
    obj = project(inv, r, g, schema, notes, options["projection"])
    draft = readable(options["draft"]).read_text() if options["draft"] else ""
    audit_numbers(draft, r["conservation"])
    return dict(
        result=obj,
        report=report(inv, r, g, draft, options["append"]),
        advisory_issues=notes,
        options=options,
        reconcile_sha256=digest(r),
        inventory_sha256=digest(inv),
        rules_sha256=g["rules_sha256"],
        reorg_sha256=r["reorg_sha256"],
    )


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
    write(o / OUT[0], interim)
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
    for file, b in zip(OUT[1:3], csvs(r, g, log)):
        write(o / file, b)
    write(o / OUT[3], c["report"])
    write(o / OUT[5], brief(r, interim.get("status") or "partial"))
    write(w / "candidate.json", c)
    trace(w, "contract_compile", digest(r), digest(c))
    write(o / OUT[4], lines(w / "tool_trace.jsonl"))
    print("candidate pending audit")


if __name__ == "__main__":
    run(main)
