"""Replayable copy-only transactions and isolated inverse materialization."""

from common import *
from archive_inventory import scan
from version_and_metadata_auditor import locked, LONG

SKIP = (
    "skipped_symlink",
    "file_unreadable",
    "corrupt_archive",
    "zip_bomb_blocked",
    "zip_slip_blocked",
    "skipped_os_noise",
)


def source(w, inv, a):
    if a.get("parent_archive_id"):
        return absolute(
            w / "extracted_archives" / safe(a["parent_archive_id"]) / safe(a["relpath"])
        )
    return absolute(Path(inv["input"]) / safe(a["relpath"]))


def snapshot(inv):
    require(
        sha(inv["case_path"]) == inv["case_sha256"]
        and (sha(inv["task_path"]) if Path(inv["task_path"]).exists() else None)
        == inv["task_sha256"],
        "control drift",
    )
    require(
        digest(scan(Path(inv["input"]), inv["exclude"], materials_prefix=inv.get("materials_prefix"))) == inv["snapshot_sha256"],
        "source drift HASH_MISMATCH_ABORT",
    )


def tree(folder):
    result = {}
    folder = absolute(folder)
    stack = [folder]
    while stack:
        for p in stack.pop().iterdir():
            require(not p.is_symlink(), "symlink boundary")
            if p.is_dir():
                stack.append(p)
            else:
                result[str(p.relative_to(folder))] = sha(p)
    return result


def segment(v):
    s = (
        re.sub(r'[\x00-\x1f/\\:*?"<>|]+', "_", str(v or "unknown")).strip(". ")
        or "unknown"
    )
    return (
        s
        if len(s.encode()) < 170
        else s.encode()[:145].decode("utf8", "ignore") + "_" + digest(s)[:8]
    )


def paths(inv, g, policy):
    case = load(inv["case_path"])
    template = (
        case.get("target_tree_template")
        or policy.get("target_tree_template")
        or RULES["target_tree_template"]
    )
    names = case.get("naming_rules") or policy.get("naming_rules")
    fmt = as_str(names) or as_dict(names).get("template") or "{filename}"
    lineage = {i: l["lineage_id"] for l in g["lineages"] for i in l["members"]}
    rows = {}
    targets = defaultdict(list)
    conflicts = {i for i in g["quarantine_required"]}

    def render(s, params):
        require(
            isinstance(s, str)
            and not re.search(r"[{}]", re.sub(r"\{\w+\}|<\w+>", "", s)),
            "invalid template",
        )
        return safe(re.sub(r"\{(\w+)\}|<(\w+)>", lambda m: params[m[1] or m[2]], s))

    for a in inv["assets"]:
        i, h = a["asset_id"], a["sha256"]
        md = g["metadata_records"][i]
        name = Path(a["relpath"])
        st = g["statuses"][i]
        ref = g["canonical_ref"].get(i)
        parent = a.get("parent_archive_id")
        r = rows[i] = dict(
            asset_id=i,
            source_relpath=a["relpath"],
            source_sha256=h,
            original_mode=a["original_mode"],
            parent_archive_id=parent,
            canonical_ref=ref,
            version_status=st,
            role=a["role"],
            issues=a["issues"],
            target_relpath=None,
            target_sha256=None,
            reversible=bool(h),
            rule_id=g["rules_sha256"],
            **{k: md[k]["value"] or "unknown" for k in LONG},
        )
        if set(a["issues"]) & set(SKIP):
            r["action"] = "SKIP_EXCEPTION"
            continue
        if ref:
            r["action"] = "DEDUP_REF_RECORD"
            continue
        params = {
            k: segment(x["value"] if x["confidence"] in ("high", "medium") else None)
            for k, x in md.items()
        }
        params.update(
            filename=segment(name.name),
            stem=segment(name.stem),
            ext=name.suffix,
            sha8=h[:8],
            asset_id=i,
            data_type=a["role"],
            role=a["role"],
            version_tier=st,
            lineage_id=lineage[i],
        )
        params["canonical_filename"] = segment(render(fmt, params))
        dest = render(template, params)
        if st == "superseded" and not case.get("historical_template"):
            dest = (
                "_archive_versions/"
                + lineage[i]
                + "/"
                + params["version_label"]
                + "__"
                + params["canonical_filename"]
            )
        elif st == "superseded":
            dest = render(case["historical_template"], params)
        if parent:
            dest = "_extracted/" + parent + "/" + safe(a["relpath"])
        if dest.split("/")[0].casefold() in ("_index", "_conflicts"):
            raise ValueError("reserved path")
        r.update(
            action="EXTRACT_ARCHIVE_SAFE" if parent else "RETAIN_PRIMARY",
            target_relpath=dest,
            target_sha256=h,
        )
        targets[unicodedata.normalize("NFKC", dest).casefold()].append(i)
    versioned_pairs = {
        frozenset((e["from"], e["to"]))
        for e in g["edges"]
        if e["relation"] in ("supersedes", "derived_revision")
    }
    for d, ids in list(targets.items()):
        if len(ids) > 1:
            all_versioned = all(
                frozenset((a_id, b_id)) in versioned_pairs
                and a_id not in conflicts
                and b_id not in conflicts
                for idx_a, a_id in enumerate(ids)
                for b_id in ids[idx_a + 1 :]
            )
            if all_versioned and not case.get("quarantine_all_collisions"):
                for pos, vid in enumerate(ids):
                    if pos > 0:
                        rv = rows[vid]
                        tp = Path(rv["target_relpath"])
                        sha8 = (rv.get("source_sha256") or "")[:8]
                        rv["target_relpath"] = str(tp.with_name(f"{tp.stem}__{vid}__{sha8}{tp.suffix}"))
            else:
                conflicts.update(ids)
        elif any(str(p) in targets for p in Path(d).parents):
            conflicts.update(ids)
    for i in sorted(conflicts):
        r = rows[i]
        if not r["target_relpath"]:
            continue
        group = next(
            (x["group_id"] for x in g["conflicts"] if i in (x["from"], x["to"])), "PATH"
        )
        dest = f"_conflicts/{group}__{r['source_sha256'][:8]}__{i}__" + segment(
            Path(r["source_relpath"]).name
        )
        r.update(
            target_relpath=dest,
            action="QUARANTINE_CONFLICT",
            conflict_reason=(
                "name_collision_distinct_content" if group == "PATH" else group
            ),
        )
    for i, r in rows.items():
        if r["action"] == "DEDUP_REF_RECORD":
            orig = rows[r["canonical_ref"]]
            require(
                orig["target_relpath"] and orig["source_sha256"] == r["source_sha256"],
                "dangling canonical_ref",
            )
            r.update(
                target_relpath=orig["target_relpath"],
                target_sha256=orig["target_sha256"],
            )
    for j, d in enumerate(inv["empty_dirs_detected"]):
        rows["D" + str(j)] = dict(
            asset_id=None,
            source_relpath=d,
            action="CLEAN_EMPTY_DIR",
            original_mode=inv["directories"][d],
            source_sha256=None,
            target_relpath=None,
            target_sha256=None,
            canonical_ref=None,
            reversible=True,
            rule_id=g["rules_sha256"],
        )
    return dict(
        inventory_sha256=digest(inv),
        rules_sha256=g["rules_sha256"],
        operations=list(rows.values()),
    )


def indexes(plan, g):
    return {
        "_index/archive_index.json": plan,
        "_index/version_chains.json": g,
        "_index/conflict_index.json": dict(
            conflicts=g["conflicts"],
            quarantine=[
                r for r in plan["operations"] if r["action"] == "QUARANTINE_CONFLICT"
            ],
        ),
    }


def expected(plan, g):
    return {
        **{
            r["target_relpath"]: r["target_sha256"]
            for r in plan["operations"]
            if r["target_relpath"]
        },
        **{k: digest((dump(v) + "\n").encode()) for k, v in indexes(plan, g).items()},
    }


def manifest(inv, plan, g, log):
    return dict(
        directories=inv["directories"],
        empty_dirs=inv["empty_dirs_detected"],
        files=plan["operations"],
        targets=expected(plan, g),
        reorg_sha256=digest(plan),
        log_sha256=digest(log),
    )


def execute(w, inv, g, plan):
    stage = w / "staged_archive"
    if stage.exists():
        mf_path = w / "rollback_manifest.json"
        if not mf_path.is_file():
            stale_dir = mkdir(w / "_audit") / ("interrupted_stage_" + digest(now())[:8])
            shutil.move(str(stage), str(stale_dir))
        else:
            require(
                tree(stage) == expected(plan, g), "TAMPERED_TARGET_GUARD use fresh work"
            )
    if not stage.exists():
        mkdir(stage)
        assets = {x["asset_id"]: x for x in inv["assets"]}
        for r in plan["operations"]:
            if r["target_relpath"] and r["action"] != "DEDUP_REF_RECORD":
                copy(
                    source(w, inv, assets[r["asset_id"]]),
                    stage / safe(r["target_relpath"]),
                    r["source_sha256"],
                )
        for n, obj in indexes(plan, g).items():
            write(stage / n, obj)
    require(tree(stage) == expected(plan, g), "HASH_MISMATCH_ABORT")
    tx_id = digest(plan)[:16]
    log = [
        dict(r, seq=j, tx_id=tx_id, timestamp=now())
        for j, r in enumerate(plan["operations"], 1)
    ]
    write_lines(w / "_audit/transaction_log.json", log)
    write(w / "rollback_manifest.json", manifest(inv, plan, g, log))


def check(w, inv, g, plan):
    log = lines(w / "_audit/transaction_log.json")
    tx_id = digest(plan)[:16]
    require(
        len(log) == len(plan["operations"])
        and all(
            l == dict(r, seq=j, tx_id=tx_id, timestamp=l["timestamp"])
            for j, (l, r) in enumerate(zip(log, plan["operations"]), 1)
        ),
        "transaction drift",
    )
    require(
        load(w / "reorg_plan.json") == plan
        and load(w / "rollback_manifest.json") == manifest(inv, plan, g, log),
        "manifest drift",
    )
    require(tree(w / "staged_archive") == expected(plan, g), "TAMPERED_TARGET_GUARD")
    return log


def restored(inv):
    return {
        a["relpath"]: a["sha256"]
        for a in inv["assets"]
        if not a.get("parent_archive_id") and a["sha256"]
    }


def proof(w, inv):
    dest = w / "rollback_sandbox"
    hashes = tree(dest)
    require(
        hashes == restored(inv)
        and all((dest / d).is_dir() for d in inv["directories"]),
        "rollback mismatch",
    )
    return dict(
        status="verified_reversible",
        restored_files_count=len(hashes),
        restored_empty_dirs_count=len(inv["empty_dirs_detected"]),
        hash_match_rate=1.0,
        tamper_guard_checked=True,
        restored_sha256=digest(hashes),
        manifest_sha256=sha(w / "rollback_manifest.json"),
    )


def rollback(w, inv, g, plan):
    log = check(w, inv, g, plan)
    dest = mkdir(w / "rollback_sandbox")
    for d in inv["directories"]:
        if d != ".":
            mkdir(dest / safe(d))
    for r in reversed(log):
        if r.get("parent_archive_id") or not r["source_sha256"]:
            continue
        rel = safe(r["source_relpath"])
        src = (
            w / "staged_archive" / safe(r["target_relpath"])
            if r["target_relpath"]
            else Path(inv["input"]) / rel
        )
        copy(src, dest / rel, r["source_sha256"])
    snapshot(inv)
    return proof(w, inv)


def main():
    ap = parser()
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--rollback-verify", action="store_true")
    a = ap.parse_args()
    w = a.work
    inv = inventory(w)
    acc = ErrorAccumulator("reorg_execute")
    try:
        snapshot(inv)
        g, policy = locked(w, inv)
        plan = paths(inv, g, policy)
        if a.rollback_verify:
            result = rollback(w, inv, g, plan)
            write(w / "rollback_verification.json", result)
            trace(w, "reorg_rollback_verify", digest(plan), result, **result)
            print(result["status"], result["restored_files_count"])
            return
        if a.dry_run:
            write(w / "reorg_plan.json", plan)
        else:
            acc.check(
                (w / "reorg_plan.json").is_file()
                and load(w / "reorg_plan.json") == plan,
                "REPEAT_DRY_RUN_REQUIRED",
                "repeat dry-run",
                path="$.reorg_plan",
                fix_hint="Run --dry-run first and review reorg_plan.json before applying.",
            )
            acc.raise_if_errors()
            execute(w, inv, g, plan)
            snapshot(inv)
        trace(
            w,
            "reorg_dry_run" if a.dry_run else "reorg_execute",
            digest(g),
            digest(plan),
        )
        if not a.dry_run and (w / "state.json").exists():
            from harness_core.skill_runner import StateManager

            StateManager(w).record_step_ok(
                "execute",
                artifacts={"reorg_plan": "reorg_plan.json"},
                next_cmd=f'python3 -B "{ROOT / "scripts/reorg_planner_and_executor.py"}" --work "$W" --rollback-verify',
            )
        print(
            "planned" if a.dry_run else "applied",
            Counter(r["action"] for r in plan["operations"]),
        )
    except AccumulatedValidationError:
        print("BLOCKED", acc.to_bounded_text(1800), file=sys.stderr)
        sys.exit(2)
    except Exception as e:
        if a.rollback_verify:
            write(
                w / "rollback_verification.json",
                dict(status="failed", blocking_issues=[str(e)]),
            )
        raise


if __name__ == "__main__":
    run(main)
