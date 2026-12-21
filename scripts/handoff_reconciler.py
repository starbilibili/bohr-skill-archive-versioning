"""Recompute both populations from disk and validate handoff assertions."""

from decimal import Decimal, InvalidOperation, localcontext

from reorg_planner_and_executor import *
from version_and_metadata_auditor import bodies, verify_quote, resolve

DIMENSIONS = [
    "inventory_exceptions",
    "dedup_and_version_dag",
    "metadata_provenance",
    "reorg_and_conflicts",
    "conservation_and_handoff",
    "rollback_verification",
]


def exact_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value)) if math.isfinite(value) else None
    if isinstance(value, str):
        raw_s = value.strip()
        if re.fullmatch(r"[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?:e[+-]?\d+)?", raw_s, re.I):
            raw_s = raw_s.replace(",", "")
        try:
            parsed = Decimal(raw_s)
        except InvalidOperation:
            return None
        return parsed if parsed.is_finite() else None
    return None


def conserve(inv, g, log, folder):
    actual = {p: h for p, h in tree(folder).items() if not p.startswith("_index/")}
    assets = {a["asset_id"]: a for a in inv["assets"]}
    rows = {r["asset_id"]: r for r in log if r["asset_id"]}
    require(rows.keys() == assets.keys(), "missing asset")
    seen = {}
    missing = []
    for i, r in rows.items():
        p = r["target_relpath"]
        h = assets[i]["sha256"]
        if r["action"] == "SKIP_EXCEPTION":
            require(not p and set(assets[i]["issues"]).intersection(SKIP), "false skip")
            continue
        require(h and actual.get(p) == h == r["source_sha256"], "hash mismatch " + i)
        if r["action"] == "DEDUP_REF_RECORD":
            ref = rows[r["canonical_ref"]]
            require(
                ref["target_relpath"] == p
                and ref["action"] != "DEDUP_REF_RECORD"
                and ref["source_sha256"] == h,
                "canonical_ref",
            )
        else:
            require(p not in seen, "overwrite")
            seen[p] = h
        for k in LONG:
            require(
                r[k] == (g["metadata_records"][i][k]["value"] or "unknown"),
                "retention drift",
            )
            if r[k] == "unknown":
                missing.append(i + "." + k)
    require(seen == actual, "unmapped staged file")
    counts = {}
    for member, keys in [
        (
            False,
            [
                "retained_primary_count",
                "deduplicated_ref_count",
                "conflict_quarantined_count",
                "unreadable_or_exception_skipped_count",
            ],
        ),
        (
            True,
            ["member_retained", "member_dedup", "member_quarantined", "member_skipped"],
        ),
    ]:
        ids = [
            i for i, a in assets.items() if bool(a.get("parent_archive_id")) == member
        ]
        total = len(ids)
        freq = Counter(rows[i]["action"] for i in ids)
        counts[
            (
                "extracted_members_total"
                if member
                else "total_discovered_non_control_files"
            )
        ] = total
        values = [
            freq[t]
            for t in (
                ("EXTRACT_ARCHIVE_SAFE" if member else "RETAIN_PRIMARY"),
                "DEDUP_REF_RECORD",
                "QUARANTINE_CONFLICT",
                "SKIP_EXCEPTION",
            )
        ]
        require(sum(values) == total, "population mismatch")
        counts.update(zip(keys, values))
    counts.update(
        archive_containers_total=sum(
            a["role"] == "archive_container" and not a.get("parent_archive_id")
            for a in assets.values()
        ),
        staged_actual_file_count=len(actual),
        hash_match_rate=1.0 if actual else 0.0,
        extracted_retained_count=counts["member_retained"]
        + counts["member_quarantined"],
    )
    require(
        counts["total_discovered_non_control_files"]
        == inv["total_discovered_non_control_files"]
        and len(actual)
        == counts["retained_primary_count"]
        + counts["conflict_quarantined_count"]
        + counts["extracted_retained_count"],
        "conservation",
    )
    return counts, missing


COUNT_ALIASES = {
    "total_discovered_non_control_files": (
        "total",
        "total_files",
        "total_discovered",
        "原件总数",
        "总发现数",
        "发现原件总数",
        "文件总数",
        "总文件数",
        "共发现",
        "总计发现",
    ),
    "retained_primary_count": (
        "retained",
        "retained_count",
        "归档保留数",
        "归档保留总数",
        "保留主本数",
    ),
    "deduplicated_ref_count": ("dedup", "dedup_count", "去重数", "去重归并总数"),
    "conflict_quarantined_count": (
        "conflicts",
        "conflict_count",
        "冲突数",
        "隔离冲突总数",
    ),
    "unreadable_or_exception_skipped_count": (
        "skipped",
        "skipped_count",
        "跳过数",
        "异常跳过总数",
    ),
    "hash_match_rate": ("rate", "哈希匹配率"),
}


def number_scan_scope(payload):
    scope = {k: v for k, v in as_dict(payload).items() if k != "contract_values"}
    allowed = set(COUNT_ALIASES)
    for aliases in COUNT_ALIASES.values():
        allowed.update(aliases)
    kept = {
        k: v
        for k, v in as_dict(payload.get("contract_values")).items()
        if k in allowed
    }
    if kept:
        scope["contract_values"] = kept
    return scope


def audit_numbers(v, counts):
    mapping = dict(counts)
    for metric, aliases in COUNT_ALIASES.items():
        for alias in aliases:
            mapping[alias] = counts[metric]

    # Short English keys only name a metric in an explicit assignment.
    patterns = []
    for label, expected in mapping.items():
        if label.isascii():
            key = r"(?<![a-z0-9_])" + re.escape(label).replace("_", r"[ _-]+")
            sep = r"\s*[:=]" if "_" not in label else r"(?:\s*[:=])?"
        else:
            key = re.escape(label)
            sep = r"(?:\s*(?:为|了|[:=]))?"
        pattern = re.compile(
            key
            + r"""["']?"""
            + sep
            + r"""\s*["']?([-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:e[+-]?\d+)?)\s*(%?)""",
            re.I,
        )
        patterns.append((label, pattern, expected))
    qualifier = re.compile(
        r"年|月|日|天|小时|版|处异常|个坏压缩包|组(?:同名)?冲突|个越界"
    )

    acc = ErrorAccumulator("audit_numbers")

    def visit(x):
        for k, y in as_dict(x).items():
            if k in mapping and not isinstance(y, (dict, list)):
                got, want = exact_number(y), exact_number(mapping[k])
                acc.check(
                    got is not None and want is not None and got == want,
                    "COUNT_MISMATCH",
                    "count mismatch " + k,
                    path="$." + k,
                    fix_hint="Use the recomputed conservation counts verbatim; never estimate.",
                )
            if k not in ("quote", "quotes", "anchor", "anchors"):
                visit(y)
        if isinstance(x, dict) and x.get("metric") in mapping:
            got = exact_number(x.get("value"))
            want = exact_number(mapping[x["metric"]])
            acc.check(
                got is not None and want is not None and got == want,
                "FALSE_METRIC",
                "false metric",
                path="$.metric:" + str(x.get("metric")),
                fix_hint="Metric values must equal the recomputed counts exactly.",
            )
        for y in as_list(x):
            visit(y)
        if isinstance(x, str):
            x = unicodedata.normalize("NFKC", x)
            for label, pattern, expected in patterns:
                for match in pattern.finditer(x):
                    if not label.isascii() and qualifier.match(x, match.end()):
                        continue
                    number, percent = match.groups()
                    got, want = exact_number(number), exact_number(expected)
                    if got is not None and percent:
                        with localcontext() as ctx_dec:
                            ctx_dec.prec = 64
                            got = got.scaleb(-2)
                    acc.check(
                        got is not None and want is not None and got == want,
                        "FALSE_SUMMARY",
                        "false summary " + label,
                        path="$.text:" + label,
                        fix_hint="Correct the stated number to the recomputed value.",
                    )

    visit(v)
    if acc.has_errors:
        exc = ValueError("; ".join(acc.blocking_issues())[:1800])
        exc.accumulator = acc
        raise exc


def line(c):
    return f"[{c['id']}] {c['text']} · {compact(c['anchors'])}"


def claims_for(w, inv, g, payload, counts, proof_data):
    chunks = bodies(w)
    canonical = g["canonical_ref"]
    texts = [
        f"原件 {counts['total_discovered_non_control_files']} 份，诊断 {len(inv['exceptions'])} 条。",
        f"重复引用 {len(canonical)} 条，版本及关联边 {len(g['edges'])} 条，替代与派生图无环。",
        f"已核查 {len(g['metadata_records'])} 份字段出处，未知值待补。",
        f"隔离原件 {counts['conflict_quarantined_count']} 份。",
        f"落盘实体 {counts['staged_actual_file_count']} 份，原件与成员分账核对。",
        f"沙箱还原 {proof_data['restored_files_count']} 份可读原件。",
    ]
    anchors = [
        "archive_manifest.csv",
        "_index/version_chains.json",
        "archive_manifest.csv",
        "_index/conflict_index.json",
        "_index/archive_index.json",
        "version_and_tx_log.csv",
    ]
    verified = [
        dict(id=f"C{j:02}", dimension=d, text=t, anchors=[r])
        for j, (d, t, r) in enumerate(zip(DIMENSIONS, texts, anchors), 1)
    ]
    questions = {q["id"]: q for q in inv["questions"]}
    answered = set()
    acc = ErrorAccumulator("claims")

    def verify_claim(j, c):
        qid = str(c.get("question_id") or c.get("qid") or "")
        if qid:
            require(
                qid in questions and qid not in answered, "question mismatch " + qid
            )
            answered.add(qid)
        text = as_str(c.get("text") or c.get("answer")).strip()
        require(text and "\n" not in text, "claim text")
        refs = as_list(c.get("anchors")) or [c.get("anchor")]
        is_unknown_text = bool(re.fullmatch(r"unknown(?:\s*[（(][^()\n]+[)）])?", text, re.I))
        if is_unknown_text or c.get("status") == "unknown":
            require(
                (c.get("level") or c.get("uncertainty_level")) in ("L2", "L3")
                and is_unknown_text,
                "unknown needs L2/L3",
            )
            refs = ["unknown"]
        else:
            quotes = c.get("quotes", [c.get("quote")] * len(refs))
            require(len(as_list(quotes)) == len(refs), "one quote per anchor")
            statuses = {}
            for anchor, quote in zip(refs, quotes):
                i = anchor.split(":")[0]
                require(verify_quote(chunks[i], anchor, quote), "claim quote " + anchor)
                if c.get("asset_id"):
                    require(c["asset_id"] == i, "claim source mismatch")
                primary = canonical.get(i, i)
                statuses[primary] = g["statuses"][primary]

            context = text + " " + as_str(questions.get(qid, {}).get("question"))
            current = re.search(
                r"现行|当前|\b(?:current|latest)\b", context, re.I | re.ASCII
            )
            history = re.search(
                r"历史|旧版|曾|对比|变化|差异|取代|\b(?:old|previous|superseded|compare|versus|vs)\b",
                context,
                re.I | re.ASCII,
            )
            explicit = c.get("version_status") == "current_effective"
            valid = {"current_effective", "retained"}
            comparison = (
                history and len(refs) > 1 and not valid.isdisjoint(statuses.values())
            )
            for i, status in statuses.items():
                if explicit or current:
                    require(
                        status in valid
                        or (not explicit and comparison and status == "superseded"),
                        "invalid current_effective " + i,
                    )
                elif status == "superseded" and qid:
                    require(history, "superseded answer")
            stripped_ids = re.sub(
                r"(?<![\d.])(?:[A-Za-z][A-Za-z0-9_.-]*\d[A-Za-z0-9_.-]*)", " ", text
            )
            def _quote_has_number(num_str, q_str):
                if re.search(r"(?<![\d.])" + re.escape(num_str) + r"(?![\d.])", q_str):
                    return True
                target_dec = exact_number(num_str)
                if target_dec is None:
                    return False
                for tok in re.findall(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:e[+-]?\d+)?", q_str, re.I):
                    cand_dec = exact_number(tok)
                    if cand_dec is not None and cand_dec == target_dec:
                        return True
                return False

            for number in re.findall(r"\d+(?:\.\d+)?", stripped_ids):
                require(any(_quote_has_number(number, q) for q in quotes), "unsupported numeric claim")
        return dict(c, id=f"C{j:02}", text=text, anchors=refs)

    for j, c in enumerate(
        as_list(payload.get("claims")) + as_list(payload.get("answers")), 7
    ):
        try:
            verified.append(verify_claim(j, c))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            acc.add(
                "CLAIM_INVALID",
                str(exc)[:300],
                path=f"$.claims[{j - 7}]",
                fix_hint="Fix the claim quote/anchor/version status; unknown answers need level L2/L3.",
            )
    acc.check(
        answered == set(questions),
        "MISSING_QUESTIONS",
        "missing questions " + str(set(questions) - answered),
        path="$.claims",
        fix_hint="Answer every extracted question exactly once.",
    )
    if acc.has_errors:
        exc = ValueError("; ".join(acc.blocking_issues())[:1800])
        exc.accumulator = acc
        raise exc
    return verified


def table(rows):
    return "\n".join(
        "| "
        + " | ".join(str(v).replace("|", "∣").replace("\n", " ") for v in row)
        + " |"
        for row in rows
    )


def snippet(result, g):
    rows = result["manifest"]
    return "\n\n".join(
        [
            "### 文件对账",
            table([["指标", "实算"], ["---", "---"], *result["conservation"].items()]),
            "### 隔离处置",
            table(
                [["编号", "路径", "依据"], ["---"] * 3]
                + [
                    [r["asset_id"], r["target_relpath"], r["conflict_reason"]]
                    for r in rows
                    if r["action"] == "QUARANTINE_CONFLICT"
                ]
            ),
            "### 元数据出处",
            "逐字段值、出处、坐标与引句的完整表见 archive_manifest.csv，此处仅汇总。",
            table(
                [["编号", "已核实字段", "未知字段", "高置信字段"], ["---"] * 4]
                + [
                    [
                        i,
                        sum(v["value"] is not None for v in rec.values()),
                        sum(v["value"] is None for v in rec.values()),
                        sum(v["confidence"] == "high" for v in rec.values()),
                    ]
                    for i, rec in g["metadata_records"].items()
                ]
            ),
            "### 核验句链",
            "\n\n".join(map(line, result["claims"])),
        ]
    )


def reconcile(w, inv, g, policy, payload):
    require(isinstance(payload, dict), "payload object")
    acc = ErrorAccumulator("handoff_reconcile")
    acc.extend_from_schema_errors(
        validate_against_contract(
            payload,
            load(ROOT / "schemas/handoff_payload.schema.json"),
            return_details=True,
        ),
        prefix_code="PAYLOAD_SCHEMA_INVALID",
    )
    acc.raise_if_errors()
    plan = paths(inv, g, policy)
    log = check(w, inv, g, plan)
    rb = proof(w, inv)
    require(load(w / "rollback_verification.json") == rb, "rollback proof missing")
    counts, missing = conserve(inv, g, log, w / "staged_archive")
    audit_numbers(number_scan_scope(payload), counts)
    claims = claims_for(w, inv, g, payload, counts, rb)
    rows = [r for r in log if r["asset_id"]]
    byid = {r["asset_id"]: r for r in rows}
    for idx, c in enumerate(as_list(payload.get("retention_access_confirmations"))):
        path = f"$.retention_access_confirmations[{idx}]"
        aid = c.get("asset_id")
        if not acc.check(
            isinstance(aid, str) and aid in byid,
            "UNKNOWN_CONFIRMATION_ASSET",
            "confirmation asset_id missing or unknown: " + str(aid),
            path=path,
            fix_hint="Reference a known manifest asset_id in retention_access_confirmations.",
        ):
            continue
        for f in LONG:
            if c.get(f):
                acc.check(
                    c[f] == byid[aid][f],
                    "UNSUPPORTED_CONFIRMATION",
                    "unsupported confirmation " + f,
                    path=path + "." + f,
                    fix_hint="Confirm only values already recorded in the manifest evidence.",
                )
    acc.raise_if_errors()
    warnings = g["advisory_issues"] + [
        x["code"] + " " + x["relpath"] for x in inv["exceptions"]
    ]
    unknown = (
        as_list(payload.get("uncertainty"))
        + warnings
        + ["待交接方补录 " + x for x in missing]
        + [
            "缺证 " + c["question_id"] if "question_id" in c else "缺证 " + c["id"]
            for c in claims
            if c["text"].lower() == "unknown"
        ]
    )
    blocks = [x for x in inv["exceptions"] if x["code"] in TAX["blocking"]] + as_list(
        payload.get("unresolved_exceptions")
    )
    if not rows:
        blocks.append("empty inventory")
    return dict(
        case_id=inv["case_id"],
        inventory_sha256=digest(inv),
        rules_sha256=g["rules_sha256"],
        reorg_sha256=digest(plan),
        payload_sha256=digest(payload),
        manifest=rows,
        conservation=counts,
        rollback_verification=rb,
        claims=claims,
        uncertainty=unknown or ["仅核验交接快照，外部版本未经核实"],
        blocking_issues=blocks,
        advisory_issues=warnings,
        contract_values=as_dict(payload.get("contract_values")),
        conflict_dispositions=as_list(payload.get("conflict_dispositions")),
    )


def main():
    a = parser("case", "payload").parse_args()
    w = a.work
    inv = inventory(w)
    if a.case:
        require(sha(a.case) == inv["case_sha256"], "case drift")
    g, p = locked(w, inv)
    f = a.payload or w / "handoff_payload.json"
    acc = ErrorAccumulator("handoff_reconcile")
    try:
        r = reconcile(w, inv, g, p, load(f))
    except AccumulatedValidationError as exc:
        acc.merge(exc.accumulator)
        r = None
    except Exception as exc:
        inner = getattr(exc, "accumulator", None)
        if inner is not None:
            acc.merge(inner)
        else:
            acc.add(
                "RECONCILE_BLOCKED",
                str(exc)[:300],
                path="$.handoff_payload",
                fix_hint="Fix the payload or workspace drift reported in the message, then re-run.",
            )
        r = None
    if acc.has_errors:
        write(
            w / "reconciled_handoff.json",
            dict(
                blocking_issues=acc.blocking_issues(),
                error_details=acc.errors,
                fix_hints=acc.fix_hints(),
            ),
        )
        print("BLOCKED", acc.to_bounded_text(1800), file=sys.stderr)
        sys.exit(2)
    r["payload_path"] = str(f)
    write(w / "reconciled_handoff.json", r)
    write(w / "verified_handoff_snippet.md", snippet(r, g))
    trace(w, "handoff_reconcile", digest(g), digest(r))
    if (w / "state.json").exists():
        from harness_core.skill_runner import StateManager

        StateManager(w).record_step_ok(
            "reconcile",
            artifacts={"reconciled_handoff": "reconciled_handoff.json"},
            next_cmd=f'python3 -B "{ROOT / "scripts/skill_runner.py"}" compile --work "$W"',
        )
    print("reconciled", len(r["manifest"]), "boundaries", len(r["blocking_issues"]))


if __name__ == "__main__":
    run(main)
