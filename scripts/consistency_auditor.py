"""Independent replay before publication. Failures preserve all verified work."""

from contract_compiler import *
from version_and_metadata_auditor import kahn
from harness_core.skill_runner import StateManager


def audit(w, o, inv, case):
    errors = []
    gates = {}
    acc = ErrorAccumulator("consistency_audit")
    schema, notes = contract(load(inv["case_path"]))
    c = load(w / "candidate.json")
    g = load(w / "version_graph.json")
    r = load(w / "reconciled_handoff.json")
    result = load(o / OUT[0])
    target = c["result"]
    interim = with_status(target, schema, False)

    def gate(n, fn):
        try:
            fn()
            gates[str(n)] = True
        except Exception as e:
            errors.append(f"Gate {n} " + str(e)[:320])
            acc.add(
                f"GATE_{n}",
                str(e)[:320],
                path=f"$.gate[{n}]",
                fix_hint="Re-run the failing stage with a fresh check; never edit locks or ledgers by hand.",
            )
            gates[str(n)] = False

    def inputs():
        snapshot(inv)
        require(not case or sha(case) == inv["case_sha256"], "case changed")
        require(
            c["inventory_sha256"]
            == g["inventory_sha256"]
            == r["inventory_sha256"]
            == digest(inv)
            and c["reorg_sha256"]
            == r["reorg_sha256"]
            == digest(load(w / "reorg_plan.json"))
            and c["reconcile_sha256"] == digest(r),
            "stage drift",
        )

    def graph():
        locked(w, inv, True)
        kahn(g["statuses"], g["edges"])
        require(
            c["rules_sha256"] == g["rules_sha256"] == r["rules_sha256"], "rule mismatch"
        )

    def contract_gate():
        problems = validate_against_contract(target, schema, notes)
        require(
            target["case_id"] == inv["case_id"] and not problems,
            "contract " + str(problems[:4]),
        )
        encoded_bytes = len(dump(target).encode("utf-8"))
        require(encoded_bytes <= RESULT_SIZE_BUDGET, f"result size {encoded_bytes} > {RESULT_SIZE_BUDGET}")
        dumped_target = dump(target)
        require("{{" not in dumped_target and not has_placeholder_guard(target), "placeholder in result")
        if c.get("result_full") is not None:
            full_obj = c["result_full"]
            for arr_k, arr_v in full_obj.items():
                if isinstance(arr_v, list) and len(arr_v) > 0 and isinstance(target.get(arr_k), list):
                    require(len(target[arr_k]) > 0, f"zeroed array {arr_k}")

    def conservation():
        policy = locked(w, inv)[1]
        recalculated = reconcile(w, inv, g, policy, load(r["payload_path"]))
        require(
            dict(recalculated, payload_path=r["payload_path"]) == r, "payload mismatch"
        )
        require(
            tree(o / "archive_tree") == tree(w / "staged_archive"), "archive_tree drift"
        )
        log = lines(w / "_audit/transaction_log.json")
        require(
            conserve(inv, g, log, o / "archive_tree")[0] == r["conservation"],
            "disk mismatch",
        )
        require(
            result in (target, interim) and candidate(w, inv, g, r, c["options"]) == c,
            "projection or count mismatch",
        )
        require(readable(o / OUT[3]).read_text() == c["report"], "report mismatch")

    def csv_gate():
        log = lines(w / "_audit/transaction_log.json")
        for name, b in zip(OUT[1:3], csvs(r, g, log)):
            require(readable(o / name).read_bytes() == b, name)

    def claims():
        body = readable(o / OUT[3]).read_text()
        require(
            body == c["report"]
            and "{{" not in body
            and not has_placeholder_guard(body)
            and all(line(x) in body.splitlines() for x in r["claims"]),
            "missing claim chain or placeholder",
        )

    def traces():
        logged = lines(w / "tool_trace.json")
        exported = load(o / OUT[4])
        require(
            logged[: len(exported)] == exported
            and all(l.get("replay_cmd") for l in logged),
            "trace prefix",
        )
        require(
            all(
                l["tool"]
                in (
                    "archive_inspect",
                    "tool_runner",
                    "reorg_rollback_verify",
                    "consistency_audit",
                )
                for l in logged[len(exported) :]
            ),
            "write after compile",
        )
        required = [
            "archive_inventory",
            "version_metadata_audit",
            "reorg_dry_run",
            "reorg_execute",
            "reorg_rollback_verify",
            "handoff_reconcile",
            "contract_compile",
        ]
        latest = {x["tool"]: x for x in exported}
        for name, obj in zip(
            required,
            [
                digest(inv),
                digest(g),
                r["reorg_sha256"],
                r["reorg_sha256"],
                proof(w, inv),
                digest(r),
                digest(c),
            ],
        ):
            require(latest[name]["output_sha256"] == digest(obj), "trace drift " + name)
        t = latest["reorg_rollback_verify"]
        require(
            t["status"] == "verified_reversible"
            and t["hash_match_rate"] == 1
            and load(w / "rollback_verification.json") == proof(w, inv),
            "rollback unverified",
        )

    def honest():
        b = readable(o / OUT[5]).read_text()
        require(
            r["uncertainty"]
            and 0 < len(b) <= 2500
            and estimate_tokens(b) <= 400
            and str(r["conservation"]["total_discovered_non_control_files"]) in b
            and b
            in [
                brief(r, x.get("status") or default)
                for x, default in [(target, "complete"), (interim, "partial")]
            ],
            "brief/uncertainty",
        )
        require(not r["blocking_issues"], str(r["blocking_issues"][:4]))

    for n, fn in enumerate(
        [inputs, graph, contract_gate, conservation, csv_gate, claims, traces, honest],
        1,
    ):
        gate(n, fn)
    # Prefer the last published result when the candidate itself was changed.
    if errors and not gates["7"] and result not in (target, interim):
        try:
            original = candidate(w, inv, g, r, c["options"])
            if result in (
                original["result"],
                with_status(original["result"], schema, False),
            ):
                target = original["result"]
        except Exception:
            pass
    if errors:
        final_raw = downgrade(target, schema, errors)
        final, final_full = compress_result(final_raw, schema, notes)
    else:
        final, final_full = target, c.get("result_full")
    write(o / OUT[0], final)
    if final_full is not None:
        write(o / "_index/result_full.json", final_full)
    if "conservation" in r:
        write(
            o / OUT[5],
            brief(r, final.get("status") or ("partial" if errors else "complete")),
        )
    report = dict(
        status="partial" if errors else "complete",
        gates=gates,
        blocking_issues=errors,
        advisory_issues=notes + as_list(r.get("advisory_issues")),
        error_details=acc.errors,
        fix_hints=acc.fix_hints(),
    )
    write(w / "gate_report.json", report)
    write(o / OUT[6], report)
    write(
        w / "partial_diagnostics.json",
        dict(
            stage="audit",
            case_id=inv["case_id"],
            status=report["status"],
            tables=[],
            assets=[a["asset_id"] for a in inv["assets"]],
            blocking_issues=errors,
            uncomputed_required_fields=[],
            bootstrap_only=False,
            bootstrap_placeholder_only=False,
            result_fallback=False,
            next_cmd="" if not errors else f'python3 -B "{ROOT / "scripts/skill_runner.py"}" status --work "$W"',
            timestamp=now(),
        ),
    )
    mgr = StateManager(w)
    mgr.init_or_load(
        skill_dir=ROOT, input_dir=Path(inv["input"]), output_dir=o, case_id=inv["case_id"]
    )
    if errors:
        mgr.record_step_fail(
            "audit",
            acc,
            next_cmd=f'python3 -B "{ROOT / "scripts/consistency_auditor.py"}" --work "$W"',
        )
    else:
        mgr.record_step_ok(
            "audit",
            artifacts={"gate_report": "gate_report.json", "result": "result.json"},
            next_cmd="",
            status="complete",
        )
    if gates["7"]:
        trace(w, "consistency_audit", digest(c), report)
        write(o / OUT[4], lines(w / "tool_trace.json"))
    print(report["status"], sum(gates.values()), "/8", str(errors)[:350])
    return 2 if errors else 0


def main():
    a = parser("case", "output").parse_args()
    w = a.work
    inv = inventory(w)
    o = a.output or Path(inv["output"])
    require(str(o) == inv["output"], "output mismatch")
    try:
        sys.exit(audit(w, o, inv, a.case))
    except Exception as exc:
        try:
            obj = load(w / "candidate.json")["result"]
        except Exception:
            try:
                obj = load(o / OUT[0])
            except Exception:
                obj = dict(case_id=inv["case_id"], uncertainty=[])
        try:
            schema = contract(load(inv["case_path"]))[0]
        except Exception:
            schema = {}
        write(o / OUT[0], downgrade(obj, schema, [str(exc)]))
        fallback_report = dict(status="partial", blocking_issues=[str(exc)])
        write(w / "gate_report.json", fallback_report)
        write(o / OUT[6], fallback_report)
        raise


if __name__ == "__main__":
    run(main)
