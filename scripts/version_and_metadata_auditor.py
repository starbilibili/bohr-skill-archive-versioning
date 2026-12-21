"""Deterministic evidence ledger and version decisions."""

from common import *
from difflib import SequenceMatcher
from itertools import combinations

LINKS = ("supersedes", "derived_revision")
LONG = ("retention_period", "access_scope", "provenance_receipt")


def key(k):
    return re.sub(r"[\s_-]+", "", k.casefold())


ALIASES = {key(n): f for f, alts in TAX["fields"].items() for n in [f, *alts]}


def field(k):
    return ALIASES.get(key(k))


def evidence(v=None, t="unknown", anchor="", quote=""):
    return dict(
        value=v,
        source_type=t,
        anchor=anchor,
        quote=quote,
        confidence=next(c for c in ("high", "medium", "low", "none") if t in TAX[c]),
    )


def bodies(w):
    chunks = defaultdict(list)
    epoch = defaultdict(int)
    in_ref_prev = defaultdict(bool)
    for x in lines(w / "chunks.json"):
        aid = x["asset_id"]
        if x["in_references"]:
            in_ref_prev[aid] = True
        else:
            if in_ref_prev[aid]:
                epoch[aid] += 1
                in_ref_prev[aid] = False
            chunks[aid].append({**x, "_epoch": epoch[aid]})
    return chunks


def bib_bodies(w):
    chunks = defaultdict(list)
    for x in lines(w / "chunks.json"):
        if x["in_references"]:
            chunks[x["asset_id"]].append(x)
    return chunks


def verify_quote(chunks, anchor, q):
    q_raw = as_str(q)
    if not q_raw.strip():
        return False
    q_cands = [q_raw]
    if re.search(r"^[ \t]*(?:`{3,}|~{3,})", q_raw, re.M):
        stripped = strip_fence_lines(q_raw)
        if stripped.strip():
            q_cands.append(stripped)
    for i, x in enumerate(chunks):
        if x["anchor"] != anchor:
            continue
        # The match must start on this line. Never stitch across excluded reference sections.
        span = [x]
        x_epoch = x.get("_epoch", 0)
        for nxt in chunks[i + 1 : i + 30]:
            if nxt.get("_epoch", 0) != x_epoch:
                break
            prev = span[-1]
            if nxt["page"] == prev["page"]:
                if nxt["line"] - prev["line"] > 40:
                    break
            elif nxt["page"] == prev["page"] + 1:
                if nxt["line"] > 40:
                    break
            else:
                break
            span.append(nxt)
        text = "\n".join(r["text"] for r in span)
        for q_cand in q_cands:
            for join in (True, False):
                first = re.split(r"\.{3,}|…", normalize(q_cand, join))[0].strip()
                pos = normalize(text, join).find(first)
                if (
                    first
                    and 0 <= pos < len(normalize(x["text"], join))
                    and quote_in_text(q_cand, text)
                ):
                    return True
    return False


def resolve(assets, name):
    if name in assets:
        return name
    exact = [i for i, a in assets.items() if a["relpath"] == name]
    matches = exact or [i for i, a in assets.items() if Path(a["relpath"]).name == name]
    return matches[0] if len(matches) == 1 else None


def check_plan(v):
    for k, x in as_dict(v).items():
        require(
            not (
                x
                and re.search(
                    r"overwrite|hide|suppress|ignore|skip|omit|discard|delete|exclude",
                    k,
                    re.I,
                )
            )
            and not (
                isinstance(x, str)
                and x.lower() in ("overwrite", "replace", "discard", "ignore")
            ),
            "unsafe_policy " + k,
        )
        check_plan(x)
    for x in as_list(v):
        check_plan(x)


def fields(assets, chunks, plan, case, acc, bib_chunks=None):
    records = {i: {f: evidence() for f in TAX["fields"]} for i in assets}
    warns = []
    hints = defaultdict(list)
    primaries = set()
    pairs = []
    defaults = {}
    for i, a in assets.items():
        md = records[i]
        for k, v in as_dict(as_dict(a.get("pdf")).get("metadata")).items():
            if field(k):
                md[field(k)] = evidence(v, "pdf_metadata", i + ":info:" + k, str(v))
        for x in chunks[i]:
            s = x["text"]
            m = re.match(r"^[*\s-]*([^:=：]{1,50})\s*[:=：]\s*(.+)", s)
            if (
                m
                and field(m[1])
                and a["role"] not in ("companion_metadata_table", "bibliography")
            ):
                f = field(m[1])
                v = m[2].strip(" \"'{}*,")
                if not v:
                    continue
                t = (
                    "admin_note"
                    if a["role"] == "admin_version_note"
                    else "file_content"
                )
                if t == "admin_note" and f in LONG:
                    defaults[f] = evidence(v, t, x["anchor"], s)
                elif md[f]["source_type"] != "admin_note":
                    md[f] = evidence(v, t, x["anchor"], s)
            elif s.startswith("# ") and not md["title"]["value"]:
                md["title"] = evidence(s[2:], "file_content", x["anchor"], s)
            if a["role"] == "admin_version_note" and s.startswith("|"):
                cells = [c.strip() for c in s.strip("|").split("|")]
                if len(cells) >= 2:
                    target = resolve(assets, cells[1])
                    if target and cells[0]:
                        hints["aliases"].append(
                            dict(alias=cells[0], asset_id=target, anchor=x["anchor"])
                        )
            if a["role"] == "admin_version_note":
                m = re.match(r"(?:primary|主本)[:：]\s*(.*)", s, re.I)
                if m:
                    primaries.add(resolve(assets, m[1]))
                m = re.match(
                    r"(\S+)\s+(supersedes|derived_revision|companion_supplement|ambiguous_version|替代|->)\s+(\S+)",
                    s,
                    re.I,
                )
                if m:
                    u, v = resolve(assets, m[1]), resolve(assets, m[3])
                    if u and v:
                        hints["admin"].append(
                            (
                                u,
                                v,
                                (
                                    "supersedes"
                                    if m[2] in ("替代", "->")
                                    else m[2].lower()
                                ),
                                x["anchor"],
                            )
                        )
                    else:
                        warns.append("unresolved_admin " + x["anchor"])
            m = re.match(
                r"(supersedes|derived_revision|companion_supplement|替代)[:：]\s*(.*)",
                s,
                re.I,
            )
            if m:
                v = resolve(assets, m[2])
                if v:
                    hints["header"].append(
                        (
                            i,
                            v,
                            "supersedes" if m[1] == "替代" else m[1].lower(),
                            x["anchor"],
                        )
                    )
    for md in records.values():
        for f, default in defaults.items():
            if md[f]["source_type"] != "file_content":
                md[f] = default.copy()
    for i, a in assets.items():
        if a["role"] not in (
            "companion_metadata_table",
            "bibliography",
            "admin_version_note",
        ):
            continue
        src_chunks = bib_chunks.get(i, []) if (bib_chunks is not None and a["role"] == "bibliography") else chunks[i]
        byline = {x["line"]: x for x in src_chunks}
        row_lines = a.get("row_lines")
        for idx, row in enumerate(as_list(a.get("rows"))):
            j = row_lines[idx] if (row_lines and idx < len(row_lines)) else (idx + (1 if a["role"] == "bibliography" else 2))
            name = next(
                (
                    v
                    for k, v in row.items()
                    if key(k)
                    in (
                        "assetid",
                        "path",
                        "file",
                        "filename",
                        "relpath",
                        "source",
                        "文件名",
                        "路径",
                        "文件",
                    )
                ),
                None,
            )
            target = resolve(assets, name) if as_str(name) else None
            if not target or j not in byline:
                continue
            pairs.append((i, target, "companion_supplement", byline[j]["anchor"]))
            for k, v in row.items():
                f = field(k)
                if (
                    f
                    and as_str(v).strip()
                    and records[target][f]["source_type"]
                    not in ("admin_note", "file_content")
                ):
                    records[target][f] = evidence(
                        v, "accompanying_table", byline[j]["anchor"], byline[j]["text"]
                    )
    for i, a in assets.items():
        if a["role"] != "research_data" or not as_list(a.get("rows")):
            continue
        byline_data = {x["line"]: x for x in chunks[i]}
        row_lines = a.get("row_lines")
        for f in TAX["fields"]:
            if records[i][f]["value"] is not None:
                continue
            vals = []
            first_hit = None
            for idx, row in enumerate(as_list(a.get("rows"))):
                j = row_lines[idx] if (row_lines and idx < len(row_lines)) else (idx + 2)
                for k, v in row.items():
                    if field(k) == f and not isinstance(v, (dict, list)):
                        sv = as_str(v).strip()
                        if sv:
                            vals.append(sv)
                            if first_hit is None and j in byline_data:
                                first_hit = (sv, byline_data[j])
            uniq_vals = list(dict.fromkeys(vals))
            if len(uniq_vals) == 1 and first_hit is not None:
                sv, chunk_row = first_hit
                if quote_in_text(sv, chunk_row["text"]):
                    records[i][f] = evidence(
                        sv, "file_content", chunk_row["anchor"], chunk_row["text"]
                    )
    for i, md in records.items():
        for alias in hints["aliases"]:
            if alias["asset_id"] == i:
                year = re.search(r"(?:19|20)\d{2}", alias["alias"])
                if year and md["year"]["value"] and year[0] != md["year"]["value"]:
                    warns.append(
                        "filename_metadata_mismatch " + i + " " + alias["alias"]
                    )
        m = re.search(r"(?<!\d)(?:19|20)\d{2}(?!\d)", Path(assets[i]["relpath"]).name)
        if m:
            if not md["year"]["value"]:
                md["year"] = evidence(
                    m[0], "filename_hint_unverified", i + ":name", m[0]
                )
            elif str(md["year"]["value"]) != m[0]:
                warns.append("filename_metadata_mismatch " + i)
        for f in LONG:
            v = as_dict(case.get("retention_access_defaults")).get(f)
            if v and not md[f]["value"]:
                md[f] = evidence(
                    v, "admin_note", "case:retention_access_defaults." + f, str(v)
                )
            proposed = as_dict(plan.get("retention_access_defaults")).get(f)
            require(
                not proposed
                or proposed == "unknown"
                or proposed
                == (defaults[f]["value"] if f in defaults else v or md[f]["value"]),
                "unverified default " + f,
            )
    for i, rec in records.items():
        for f, item in rec.items():
            if item["source_type"] in ("file_content", "admin_note") and not item[
                "anchor"
            ].startswith("case:"):
                require(
                    quote_in_text(item["value"], item["quote"]),
                    "invalid extraction " + i + " " + f,
                )
    for idx, r in enumerate(as_list(plan.get("metadata_overrides"))):
        path = f"$.metadata_overrides[{idx}]"
        try:
            i = resolve(assets, r["asset_id"])
            f = r["field"]
            v, t, anchor, q = r["value"], r["source_type"], r["anchor"], r["quote"]
            src = anchor.split(":")[0]
            prior = records[i][f]
        except (KeyError, TypeError, AttributeError) as exc:
            acc.add(
                "INVALID_OVERRIDE",
                "invalid field " + str(exc)[:120],
                path=path,
                fix_hint="Use a known asset_id/field and provide value, source_type, anchor, quote.",
            )
            continue
        ok = acc.check(
            f in records[i] and v is not None and as_str(q).strip(),
            "INVALID_FIELD",
            "invalid field",
            path=path,
            fix_hint="Provide a non-null value and a verbatim quote for a known field.",
        )
        if t in ("file_content", "admin_note", "manual_overlay"):
            ok = acc.check(
                (
                    src == i
                    if t == "file_content"
                    else (
                        assets.get(src, {}).get("role") == "admin_version_note"
                        if t == "admin_note"
                        else bool(r.get("reason"))
                    )
                )
                and verify_quote(chunks.get(src, []), anchor, q)
                and quote_in_text(str(v), q),
                "UNVERIFIED_METADATA_QUOTE",
                "unverified metadata quote",
                path=path,
                fix_hint="Quote the exact source line at the anchor; the value must appear in the quote.",
            ) and ok
            ok = acc.check(
                not (
                    prior["confidence"] == "high"
                    and prior["value"] != v
                    and t != "admin_note"
                    and not (f in LONG and prior["source_type"] == "admin_note")
                ),
                "CONFLICTING_METADATA",
                "conflicting metadata",
                path=path,
                fix_hint="Do not override high-confidence evidence without an admin note.",
            ) and ok
        else:
            ok = acc.check(
                all(
                    prior[k] == r[k]
                    for k in ("value", "source_type", "anchor", "quote")
                ),
                "UNVERIFIED_TABLE_OR_HINT",
                "unverified table or hint",
                path=path,
                fix_hint="Table/hint overrides must match the recorded evidence exactly.",
            ) and ok
        if ok:
            records[i][f] = evidence(v, t, anchor, q)
    return records, warns, primaries, hints, pairs


def kahn(ids, edges):
    degree = Counter({i: 0 for i in ids})
    adj = defaultdict(list)
    for e in edges:
        if e["relation"] in LINKS:
            degree[e["to"]] += 1
            adj[e["from"]].append(e["to"])
    todo = [k for k, v in degree.items() if not v]
    for i in todo:
        for j in adj[i]:
            degree[j] -= 1
            if not degree[j]:
                todo.append(j)
    require(len(todo) == len(ids), "version_cycle_detected")
    return todo


def diff(old, new):
    a, b = ([x["text"] for x in seq] for seq in (old, new))
    out = []
    for op, i, j, k, l in SequenceMatcher(None, a, b).get_opcodes():
        if op == "equal":
            continue
        out.append(
            dict(
                kind=dict(replace="modified", delete="deleted", insert="added")[op],
                before=old[i:j],
                after=new[k:l],
                signals=re.findall(
                    r"[-+]?\d+(?:\.\d+)?|不得|禁止|不|never|not",
                    " ".join(a[i:j] + b[k:l]),
                    re.I,
                ),
            )
        )
    return out


def build(w, inv, plan, acc=None):
    if acc is None:
        acc = ErrorAccumulator("version_metadata_audit")
    require(isinstance(plan, dict), "plan object")
    acc.extend_from_schema_errors(
        validate_against_contract(
            plan,
            load(ROOT / "schemas/curation_plan.schema.json"),
            return_details=True,
        ),
        prefix_code="PLAN_SCHEMA_INVALID",
    )
    check_plan(plan)
    for k in ("metadata_overrides", "version_overrides"):
        require(not plan.get(k) or isinstance(plan[k], list), "expected array " + k)
    for k in ("target_tree_template", "naming_rules"):
        raw = plan.get(k)
        fmt = as_dict(raw).get("template") if isinstance(raw, dict) else raw
        if fmt:
            safe(fmt)
            names = re.findall(r"[{<](\w+)[>}]", fmt)
            require(
                set(names)
                <= set(TAX["fields"])
                | set(
                    "filename stem ext sha8 asset_id data_type role version_tier lineage_id canonical_filename".split()
                ),
                "unsupported template field",
            )
    case = load(inv["case_path"])
    require(sha(w / "chunks.json") == inv["chunks_sha256"], "chunks drift")
    assets = {x["asset_id"]: x for x in inv["assets"]}
    chunks = bodies(w)
    b_chunks = bib_bodies(w)
    md, warns, primary, hints, pairs = fields(assets, chunks, plan, case, acc, bib_chunks=b_chunks)
    groups = defaultdict(list)
    byname = defaultdict(list)
    for i, a in assets.items():
        if a["sha256"] and not set(a["issues"]).intersection(
            (
                "skipped_os_noise",
                "corrupt_archive",
                "zip_bomb_blocked",
                "zip_slip_blocked",
            )
        ):
            groups[(bool(a.get("parent_archive_id")), a["sha256"])].append(i)
            byname[(a.get("parent_archive_id") or "", Path(a["relpath"]).name.casefold())].append(i)

    def version(i):
        return tuple(map(int, re.findall(r"\d+", str(md[i]["version_label"]["value"]))))

    def rank(i):
        s = assets[i]["relpath"]
        return (
            bool(re.search(r"backup|legacy|副本|备份|copy", s, re.I)),
            i not in primary,
            tuple(-v for v in version(i)) or (0,),
            s.count("/"),
            s,
        )

    refs = {}
    edges = []
    conflicts = []
    isolated = set()
    duplicates = []

    def add(u, v, t, why):
        require(t in RULES["relations"] and u and v and u != v, "invalid version edge")
        if any(e["from"] == u and e["to"] == v and e["relation"] == t for e in edges):
            return
        e = {"from": u, "to": v, "relation": t, "evidence": why}
        edges.append(e)
        if t in ("name_collision_distinct_content", "ambiguous_version"):
            isolated.update((u, v))
            conflicts.append(
                dict(e, quarantine_required=True, group_id=f"K{len(conflicts)+1:03}")
            )

    for (_, h), ids in groups.items():
        if len(ids) < 2:
            continue
        root, *aliases = sorted(ids, key=rank)
        duplicates.append(
            dict(
                canonical_primary=root,
                aliases=aliases,
                sha256=h,
                paths=[assets[i]["relpath"] for i in ids],
            )
        )
        for i in aliases:
            refs[i] = root
            add(i, root, "identical_duplicate", h)
    for u, v, t, why in hints["admin"] + hints["header"] + pairs:
        u, v = refs.get(u, u), refs.get(v, v)
        if u == v:
            continue
        opposite = next(
            (
                e
                for e in edges
                if e["from"] == v and e["to"] == u and e["relation"] in LINKS
            ),
            None,
        )
        if opposite and t in LINKS:
            edges.remove(opposite)
            add(u, v, "ambiguous_version", [opposite["evidence"], why])
        else:
            add(u, v, t, why)
    for idx, r in enumerate(as_list(plan.get("version_overrides"))):
        path = f"$.version_overrides[{idx}]"
        u, v = resolve(assets, r.get("from")), resolve(assets, r.get("to"))
        t = r.get("relation") or r.get("type")
        if not acc.check(
            t in (*LINKS, "companion_supplement", "ambiguous_version"),
            "INVALID_OVERRIDE",
            "invalid override",
            path=path,
            fix_hint="Use supersedes, derived_revision, companion_supplement or ambiguous_version.",
        ):
            continue
        try:
            add(u, v, t, r)
        except ValueError as exc:
            acc.add(
                "INVALID_VERSION_EDGE",
                str(exc)[:200],
                path=path,
                fix_hint="Both endpoints must resolve to distinct known assets.",
            )
    try:
        kahn(assets, edges)
    except ValueError as exc:
        acc.add(
            "VERSION_CYCLE",
            str(exc)[:200],
            path="$.version_overrides",
            fix_hint="Remove the cyclic supersedes/derived_revision edge; newer points to older.",
        )
        raise AccumulatedValidationError(acc)
    for idx, r in enumerate(as_list(plan.get("version_overrides"))):
        path = f"$.version_overrides[{idx}]"
        anchor, quote = r.get("anchor"), r.get("quote")
        if not acc.check(
            as_str(anchor).strip() and as_str(quote).strip(),
            "INVALID_OVERRIDE",
            "version override missing anchor/quote",
            path=path,
            fix_hint="Provide the source anchor and the verbatim replacement quote.",
        ):
            continue
        src = anchor.split(":")[0]
        u, v = resolve(assets, r.get("from")), resolve(assets, r.get("to"))
        acc.check(
            verify_quote(chunks.get(src, []), anchor, quote),
            "UNVERIFIED_VERSION",
            "unverified version",
            path=path,
            fix_hint="The quote must match the source line at the anchor exactly.",
        )

        def identifies(i):
            path = assets[i]["relpath"]
            return (
                path in r["quote"]
                or i in r["quote"]
                or (
                    resolve(assets, Path(path).name) == i
                    and Path(path).name in r["quote"]
                )
            )

        acc.check(
            (src == u or identifies(u)) and identifies(v),
            "UNVERIFIED_ENDPOINTS",
            "unverified version endpoints",
            path=path,
            fix_hint="The quote must name both endpoints (path, filename or asset id).",
        )
        if (r.get("relation") or r.get("type")) == "supersedes":
            acc.check(
                re.search("supersed|replac|替代|取代|->", r["quote"], re.I),
                "MISSING_REPLACEMENT_EVIDENCE",
                "missing replacement evidence",
                path=path,
                fix_hint="supersedes needs explicit replacement wording in the quote.",
            )
    candidates = [i for i in assets if i not in refs and version(i)]
    tokens = {
        i: set(re.findall(r"\w+", " ".join(x["text"].lower() for x in chunks[i])))
        for i in candidates
    }
    for u, v in combinations(sorted(candidates, key=version, reverse=True), 2):
        if version(u) == version(v) or any(
            set([u, v]) == {e["from"], e["to"]} for e in edges
        ):
            continue

        def identifier(i, f):
            v = str(md[i][f]["value"] or "").strip().lower()
            if not v:
                return ""
            if f == "arxiv":
                v = re.sub(r"^(?:https?://arxiv\.org/(?:abs|pdf)/|arxiv:\s*)", "", v)
                return re.sub(r"(?:\.pdf|v\d+)$", "", v)
            if f == "doi":
                return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", v)
            return v

        shared = any(
            identifier(u, f) and identifier(u, f) == identifier(v, f)
            for f in ("doi", "arxiv")
        )
        score = len(tokens[u] & tokens[v]) / max(1, len(tokens[u] | tokens[v]))
        if not shared and score < 0.45:
            continue
        def _would_cycle(src_node, dst_node):
            seen_nodes = {dst_node}
            stack_nodes = [dst_node]
            while stack_nodes:
                cur = stack_nodes.pop()
                if cur == src_node:
                    return True
                for e in edges:
                    if e["relation"] in LINKS and e["from"] == cur and e["to"] not in seen_nodes:
                        seen_nodes.add(e["to"])
                        stack_nodes.append(e["to"])
            return False

        yu, yv = [
            str(md[i]["year"]["value"]) if md[i]["year"]["confidence"] == "high" else ""
            for i in (u, v)
        ]
        heur_rel = "ambiguous_version" if ((yu and yv and yu < yv) or _would_cycle(u, v)) else "derived_revision"
        add(
            u,
            v,
            heur_rel,
            dict(jaccard=score, shared_id=shared, versions=[version(u), version(v)]),
        )
    for (_, name), ids in byname.items():
        for u, v in combinations(dict.fromkeys(refs.get(i, i) for i in ids), 2):
            if not any(
                {u, v} == {e["from"], e["to"]} and e["relation"] in ("supersedes", "derived_revision")
                for e in edges
            ) or case.get("quarantine_all_collisions"):
                add(u, v, "name_collision_distinct_content", name)
    try:
        order = kahn(assets, edges)
    except ValueError as exc:
        acc.add(
            "VERSION_CYCLE",
            str(exc)[:200],
            path="$.version_graph",
            fix_hint="Resolve the detected version cycle before locking.",
        )
        raise AccumulatedValidationError(acc)
    statuses = {i: "retained" for i in assets}
    roots = {i: i for i in assets}

    def root(i):
        while roots[i] != i:
            i = roots[i]
        return i

    diffs = []
    for e in edges:
        u, v, t = e["from"], e["to"], e["relation"]
        if t in LINKS or t == "identical_duplicate":
            roots[root(v)] = root(u)
        if t in LINKS:
            diffs.append(dict(edge=e, changes=diff(chunks[v], chunks[u])))
            if t == "supersedes":
                if statuses[u] == "retained":
                    statuses[u] = "current_effective"
                statuses[v] = "superseded"
                if re.search("final|终稿", assets[v]["relpath"], re.I):
                    add(
                        u, v, "ambiguous_version", [assets[v]["relpath"], e["evidence"]]
                    )
    for edge in edges:
        if edge["relation"] == "ambiguous_version":
            for i in (edge["from"], edge["to"]):
                if statuses[i] == "retained":
                    statuses[i] = "ambiguous_version"
    for i in refs:
        statuses[i] = "duplicate"
    lineages = defaultdict(list)
    for i in order:
        lineages["L" + root(i)].append(i)
    acc.raise_if_errors()
    return dict(
        administrative_aliases=hints["aliases"],
        rules_sha256=digest([plan, case, RULES, TAX]),
        inventory_sha256=digest(inv),
        metadata_records=md,
        duplicate_groups=duplicates,
        canonical_ref=refs,
        edges=edges,
        statuses=statuses,
        conflicts=conflicts,
        quarantine_required=sorted(isolated),
        version_diffs=diffs,
        lineages=[dict(lineage_id=k, members=v) for k, v in lineages.items()],
        advisory_issues=warns + acc.advisory_issues(),
        blocking_issues=[],
    )


def inputs(w, p, overlay):
    plan = load(p)
    if overlay:
        for k in ("metadata_overrides", "version_overrides"):
            plan[k] = as_list(plan.get(k)) + as_list(load(overlay).get(k))
    return plan


def locked(w, inv, rebuild=False):
    lock = load(w / "rules_lock.json")
    plan = inputs(w, lock["plan_path"], lock["overlay"])
    graph = load(w / "version_graph.json")
    require(
        not graph["blocking_issues"]
        and digest(inv) == graph["inventory_sha256"]
        and lock["graph_sha256"] == digest(graph)
        and lock["rules_sha256"]
        == graph["rules_sha256"]
        == digest([plan, load(inv["case_path"]), RULES, TAX]),
        "rules_sha256 drift",
    )
    if rebuild:
        require(graph == json.loads(dump(build(w, inv, plan))), "graph drift")
    return graph, plan


def main():
    a = parser("plan", "review-overlay").parse_args()
    w = a.work
    p = a.plan or w / "curation_plan.json"
    acc = ErrorAccumulator("version_metadata_audit")
    try:
        inv = inventory(w)
        g = build(w, inv, inputs(w, p, a.review_overlay), acc)
    except AccumulatedValidationError:
        g = None
    except Exception as e:
        acc.add(
            "PLAN_BLOCKED",
            str(e)[:300],
            path="$.curation_plan",
            fix_hint="Fix the plan or workspace drift reported in the message, then re-run.",
        )
        g = None
    if acc.has_errors:
        write(
            w / "version_graph.json",
            dict(
                blocking_issues=acc.blocking_issues(),
                error_details=acc.errors,
                fix_hints=acc.fix_hints(),
            ),
        )
        print("BLOCKED", acc.to_bounded_text(1800), file=sys.stderr)
        sys.exit(2)
    try:
        write(
            w / "rules_lock.json",
            dict(
                rules_sha256=g["rules_sha256"],
                graph_sha256=digest(g),
                plan_path=str(p),
                overlay=str(a.review_overlay) if a.review_overlay else None,
            ),
        )
    except Exception as e:
        write(w / "version_graph.json", dict(blocking_issues=[str(e)]))
        raise
    write(w / "version_graph.json", g)
    trace(w, "version_metadata_audit", digest(inv), digest(g))
    if (w / "state.json").exists():
        from harness_core.skill_runner import StateManager

        StateManager(w).record_step_ok(
            "plan",
            artifacts={"version_graph": "version_graph.json", "rules_lock": "rules_lock.json"},
            next_cmd=f'python3 -B "{ROOT / "scripts/skill_runner.py"}" execute --work "$W"',
        )
    print("relations", len(g["edges"]), "conflicts", len(g["conflicts"]))


if __name__ == "__main__":
    run(main)
