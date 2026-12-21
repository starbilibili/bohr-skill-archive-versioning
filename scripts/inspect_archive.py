"""Bounded evidence views."""

from common import *
from harness_core.bounded_io import encode_cursor


def main():
    p = parser("questions-out")
    for n in ("file", "table", "rows", "search", "regex"):
        p.add_argument("--" + n)
    for n in ("versions", "collisions", "anomalies", "include-references"):
        p.add_argument("--" + n, action="store_true")
    for k, n in [("page", None), ("limit", 20), ("offset", 0), ("max-chars", 3200)]:
        p.add_argument("--" + k, type=int, default=n)
    p.add_argument("--cursor")
    a = p.parse_args()
    w = a.work
    inv = inventory(w)
    if a.questions_out:
        require(a.questions_out.is_relative_to(w), "work only")
        write(a.questions_out, inv["questions"])
    assets = inv["assets"]
    sel = {
        r["asset_id"]: r
        for r in assets
        if not (a.file or a.table)
        or (a.file or a.table) in (r["asset_id"], r["relpath"], r.get("display_id"))
    }
    chunks = [x for x in lines(w / "chunks.json") if x["asset_id"] in sel]
    skip = sum(not x["sha256"] for x in sel.values())
    scope = dict(
        searched_files=len(sel) - skip,
        skipped_unreadable=skip,
        excluded_references_chunks=sum(
            x["in_references"] and not a.include_references for x in chunks
        ),
    )
    graph = (
        load(w / "version_graph.json") if (w / "version_graph.json").exists() else {}
    )
    data = [
        {k: v for k, v in r.items() if k in ("asset_id", "relpath", "role", "issues")}
        for r in sel.values()
    ]
    if a.anomalies:
        data = inv["exceptions"]
    elif a.versions:
        data = graph.get("lineages") or [
            x
            for x in chunks
            if not x["in_references"]
            and re.search("version|版本|supersed", x["text"], re.I)
        ]
    elif a.collisions:
        groups = defaultdict(list)
        for x in sel.values():
            groups[Path(x["relpath"]).name.casefold()].append(x)
        data = [
            dict(name=k, ids=[x["asset_id"] for x in g])
            for k, g in groups.items()
            if len({x["sha256"] for x in g}) > 1
        ]
    elif any([a.search, a.file, a.regex, a.table, a.page]):
        lo, hi = map(int, (a.rows or "0:100000000").split(":"))
        data = [
            dict(x, version=as_dict(graph.get("statuses")).get(x["asset_id"]))
            for x in chunks
            if (a.include_references or not x["in_references"])
            and (not a.page or x["page"] == a.page)
            and lo <= x["line"] - 1 < hi
            and (not a.search or normalize(a.search) in normalize(x["text"]))
            and (not a.regex or re.search(a.regex, x["text"], re.I))
        ]
    cap = max(256, min(3200, a.max_chars))
    lim = max(1, min(50, a.limit))
    flags = []
    for name in ("file", "table", "rows", "search", "regex"):
        value = getattr(a, name)
        if value:
            flags += ["--" + name, shlex.quote(str(value))]
    for name in ("versions", "collisions", "anomalies", "include_references"):
        if getattr(a, name):
            flags.append("--" + name.replace("_", "-"))
    if a.page:
        flags += ["--page", str(a.page)]
    cmd_prefix = (
        f'python3 -B "{ROOT / "scripts/inspect_archive.py"}" --work "$W" ' + " ".join(flags)
    ).strip()
    page = paginate_items(
        data,
        offset=max(0, a.offset),
        limit=lim,
        max_chars=max(256, cap - 240),
        cursor=a.cursor,
        cmd_prefix=cmd_prefix,
    )
    items = []
    for text in page["items"]:
        try:
            items.append(json.loads(text))
        except ValueError:
            items.append(dict(preview=text, truncated=True))
    result = dict(retrieval_scope=scope, total=page["total"], items=items)
    if not data:
        result.update(
            retrieval_diagnostics="zero matches in scope",
            suggested_relaxations=["remove file/page", "try aliases or shorter query"],
        )

    def finalize():
        nxt = page["offset"] + len(result["items"])
        if nxt < page["total"]:
            result["next"] = f"--offset {nxt}"
            result["next_cursor"] = encode_cursor(nxt)
            result["next_cmd"] = f"{cmd_prefix} --offset {nxt} --limit {lim} --max-chars {cap}"
        else:
            for key in ("next", "next_cursor", "next_cmd"):
                result.pop(key, None)
        return dump(result)

    out = finalize()
    while len(out) > cap and result["items"]:
        result["items"].pop()
        out = finalize()
    if len(out) > cap:
        out = dump(dict(next=f"--offset {page['offset']}", truncated=True))[:cap]
    trace(w, "archive_inspect", digest(inv), (out + "\n").encode())
    print(out)


if __name__ == "__main__":
    run(main)
