"""Independent replay before publication. Failures preserve all verified work."""

from contract_compiler import *
from version_and_metadata_auditor import kahn


def audit(w, o, inv, case):
    errors = []
    gates = {}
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

    def conservation():
        policy = locked(w, inv)[1]
        recalculated = reconcile(w, inv, g, policy, load(r["payload_path"]))
        require(
            dict(recalculated, payload_path=r["payload_path"]) == r, "payload mismatch"
        )
        require(
            tree(o / "archive_tree") == tree(w / "staged_archive"), "archive_tree drift"
        )
        log = lines(w / "_audit/transaction_log.jsonl")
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
        log = lines(w / "_audit/transaction_log.jsonl")
        for name, b in zip(OUT[1:3], csvs(r, g, log)):
            require(readable(o / name).read_bytes() == b, name)

    def claims():
        body = readable(o / OUT[3]).read_text()
        require(
            body == c["report"]
            and all(line(x) in body.splitlines() for x in r["claims"]),
            "missing claim chain",
        )

    def traces():
        logged = lines(w / "tool_trace.jsonl")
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
    final = downgrade(target, schema, errors) if errors else target
    write(o / OUT[0], final)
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
    )
    write(w / "gate_report.json", report)
    if gates["7"]:
        trace(w, "consistency_audit", digest(c), report)
        write(o / OUT[4], lines(w / "tool_trace.jsonl"))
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
        write(
            w / "gate_report.json", dict(status="partial", blocking_issues=[str(exc)])
        )
        raise


if __name__ == "__main__":
    run(main)
