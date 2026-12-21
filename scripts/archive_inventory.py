"""Read-only inventory. Explicit stack with followlinks=False semantics."""

from common import *
from harness_core.bootstrap_skeleton import bootstrap_outputs
from harness_core.skill_runner import StateManager


def _in_materials_scope(rel, prefix, is_dir=False):
    if not prefix or rel == ".":
        return True
    if rel == prefix or rel.startswith(prefix + "/"):
        return True
    if is_dir and prefix.startswith(rel + "/"):
        return True
    return False


def scan(root, exclude, materials_prefix=None):
    real_root = absolute(root)
    stack = [root]
    files = []
    dirs = {}
    empty = []
    exceptions = []
    while stack:
        p = stack.pop()
        rel = str(p.relative_to(root))
        try:
            m = p.lstat().st_mode
            if stat.S_ISDIR(m):
                if rel != "." and (
                    rel in exclude
                    or not _in_materials_scope(rel, materials_prefix, is_dir=True)
                ):
                    continue
                if not materials_prefix or rel == "." or rel == materials_prefix or rel.startswith(materials_prefix + "/"):
                    dirs[rel] = stat.S_IMODE(m)
                if not (m & 0o444 and m & 0o111):
                    raise PermissionError()
                with os.scandir(p) as it:
                    children = sorted([Path(e.path) for e in it], reverse=True)
                if not children and (not materials_prefix or rel == materials_prefix or rel.startswith(materials_prefix + "/")):
                    empty.append(rel)
                stack.extend(children)
                continue
            h = None
            extra = {}
            if rel != "." and (
                rel in exclude
                or not _in_materials_scope(rel, materials_prefix, is_dir=False)
            ):
                continue
            if stat.S_ISLNK(m):
                code = "skipped_symlink"
                try:
                    extra["symlink_escapes_root"] = not p.resolve().is_relative_to(
                        real_root
                    )
                except (OSError, RuntimeError):
                    extra["symlink_escapes_root"] = True
                extra["link"] = os.readlink(p)
            else:
                try:
                    h = sha(p)
                    code = (
                        "skipped_os_noise"
                        if p.name in ("." + "DS_Store", "Thumbs.db")
                        else ""
                    )
                except (OSError, ValueError):
                    code = "file_unreadable"
            st = p.lstat()
            files.append(
                dict(
                    relpath=rel,
                    sha256=h,
                    original_mode=stat.S_IMODE(m),
                    size=st.st_size,
                    mtime_ns=st.st_mtime_ns,
                    issues=[code] if code else [],
                    **extra,
                )
            )
        except OSError:
            exceptions.append(dict(relpath=rel, code="directory_unreadable"))
    return dict(
        files=files, directories=dirs, empty_dirs_detected=empty, boundaries=exceptions
    )


def questions(case):
    out = []

    def visit(x):
        if isinstance(x, list):
            for y in x:
                visit(y)
        for k, v in as_dict(x).items():
            if k.lower() in TAX["skip_keys"]:
                continue
            if k.lower() in (
                "questions",
                "queries",
                "searches",
                "retrieval_questions",
                "qa",
                "search_tasks",
            ):
                items = as_list(v) or [
                    dict(id=i, question=q) for i, q in as_dict(v).items()
                ]
                for q in items:
                    d = as_dict(q)
                    out.append(
                        dict(
                            id=str(
                                d.get("id")
                                or d.get("question_id")
                                or d.get("qid")
                                or f"Q{len(out)+1:02}"
                            ),
                            question=d.get("question")
                            or d.get("query")
                            or d.get("text")
                            or q,
                        )
                    )
            elif isinstance(v, (list, dict)):
                visit(v)

    visit(case)
    return out


def role(name):
    low = name.lower()
    if low.endswith((".bib", ".ris", ".nbib", ".csl.json")):
        return "bibliography"
    if low.endswith((".zip", ".tar", ".tgz", ".tar.gz")):
        return "archive_container"
    if low.endswith((".jsonl", ".ndjson")):
        return "research_data"
    return next(
        (k for k, r in RULES["roles"].items() if re.search(r, name, re.I)),
        "document_manuscript",
    )


def main():
    ap = parser("input", "case", "output", "task")
    ap.add_argument("--exclude", nargs="*")
    ap.add_argument("--bootstrap", action="store_true")
    args = ap.parse_args()
    root, w, o = args.input, args.work, args.output
    separate(root, w, o)
    require(all(not x.is_relative_to("/input") for x in (w, o)), "input boundary")
    casefile = args.case or root / "case.json"
    task = args.task or root / "task.md"
    case = load(casefile)
    cid = case.get("case_id")
    schema, _ = contract(case)
    mgr = StateManager(w)
    mgr.init_or_load(skill_dir=ROOT, input_dir=root, output_dir=o, case_id=cid)
    plan_cmd = f'python3 -B "{ROOT / "scripts/skill_runner.py"}" plan --work "$W" --emit-skeleton'
    bootstrap_outputs(
        w,
        o,
        dict(case_id=cid, assets=[], tables=[]),
        schema,
        current_step="bootstrap",
        next_cmd=plan_cmd,
    )
    mgr.record_step_ok(
        "bootstrap", artifacts={"result": "result.json"}, next_cmd=plan_cmd, case_id=cid
    )
    real_root = absolute(root)
    exclude_set = set()
    for p in (casefile, task):
        for cand_p, cand_r in ((p, root), (p.resolve(), real_root)):
            if cand_p.is_relative_to(cand_r):
                rel_ex = str(cand_p.relative_to(cand_r))
                if rel_ex != ".":
                    exclude_set.add(rel_ex)
    for name in list(args.exclude or []) + as_list(case.get("exclude")) + as_list(case.get("control_files")):
        s_name = str(name or "").strip().strip("/")
        if s_name and s_name != ".":
            exclude_set.add(safe(s_name))
    exclude = sorted(exclude_set)
    materials_prefix = None
    for m_key in ("materials_dir", "materials_subdir", "materials_root"):
        m_val = as_str(case.get(m_key)).strip().strip("/")
        if not m_val or m_val == ".":
            continue
        for base_dir in (casefile.parent, root, real_root):
            cand_dir = (base_dir / m_val).resolve()
            if cand_dir.is_dir() and cand_dir.is_relative_to(real_root):
                rel_mat = str(cand_dir.relative_to(real_root))
                if rel_mat and rel_mat != ".":
                    materials_prefix = rel_mat
                    break
        if materials_prefix:
            break
    snap = scan(root, exclude, materials_prefix=materials_prefix)
    issues = snap["boundaries"][:]
    assets = []
    chunks = []
    names = Counter(Path(x["relpath"]).name for x in snap["files"])
    for i, row in enumerate(snap["files"], 1):
        rel = row["relpath"]
        name = Path(rel).name
        fid = f"F{i:03}"
        a = dict(
            row,
            issues=row["issues"][:],
            asset_id=fid,
            role=role(name),
            display_id=fid + ("-" + digest(rel)[:8] if names[name] > 1 else ""),
        )
        assets.append(a)
        if a["issues"]:
            continue
        p = root / rel
        try:
            if a["role"] == "archive_container":
                dst = (
                    w / "extracted_archives" / fid
                    if case.get("expand_archives") is not False
                    and RULES["expand_archives"]
                    else None
                )
                content = archive(p, dst)
                a["member_count"] = len(content)
                if dst:
                    for j, (n, h) in enumerate(content.items(), 1):
                        child = dict(
                            asset_id=f"{fid}M{j:03}",
                            parent_archive_id=fid,
                            relpath=n,
                            sha256=h,
                            role=role(Path(n).name),
                            issues=[],
                            original_mode=420,
                        )
                        assets.append(child)
                        if child["role"] != "archive_container":
                            try:
                                chunks += read_asset(dst / n, child, args.stdlib_only)
                            except PermissionError:
                                child["issues"].append("file_unreadable")
                            except Exception:
                                child["issues"].append("parse_error")
            else:
                chunks += read_asset(p, a, args.stdlib_only)
        except PermissionError:
            a["issues"].append("file_unreadable")
        except Exception as e:
            a["issues"].append(
                str(e)
                if str(e) in TAX["blocking"]
                else (
                    "corrupt_archive"
                    if a["role"] == "archive_container"
                    else "parse_error"
                )
            )
    for a in assets:
        if names[Path(a["relpath"]).name] > 1:
            a["issues"].append("basename_disambiguated")
        for code in a["issues"]:
            issues.append(dict(asset_id=a["asset_id"], relpath=a["relpath"], code=code))
    write_lines(w / "chunks.json", chunks)
    evidence_ids = {
        a["asset_id"]
        for a in assets
        if a["role"]
        in ("admin_version_note", "companion_metadata_table", "bibliography")
    }
    clues = [
        {"anchor": x["anchor"], "text": x["text"][:250]}
        for x in chunks
        if x["asset_id"] in evidence_ids and not x["in_references"]
    ]
    inv = dict(
        administrative_clues=clues,
        input=str(root),
        output=str(o),
        case_id=cid,
        case_path=str(casefile),
        case_sha256=sha(casefile),
        task_path=str(task),
        task_sha256=sha(task) if task.exists() else None,
        exclude=exclude,
        materials_prefix=materials_prefix,
        snapshot_sha256=digest(snap),
        chunks_sha256=sha(w / "chunks.json"),
        assets=assets,
        exceptions=issues,
        empty_dirs_detected=snap["empty_dirs_detected"],
        directories=snap["directories"],
        questions=questions(case),
        total_discovered_non_control_files=len(snap["files"]),
    )
    write(w / "archive_inventory.json", inv)
    clues = {
        a["asset_id"]
        for a in assets
        if a["role"]
        in ("admin_version_note", "companion_metadata_table", "bibliography")
    }
    brief = [
        "# 快照 " + str(cid)[:80],
        f"原件 {len(snap['files'])}，含展开共 {len(assets)}，空目录 {len(inv['empty_dirs_detected'])}",
        dump(Counter(x["code"] for x in issues))[:230],
        dump([k for k, v in names.items() if v > 1])[:100],
        str(case.get("target_tree_template") or RULES["target_tree_template"])[:150],
        dump(inv["questions"])[:270],
    ]
    brief += [
        x["anchor"] + " " + x["text"][:120] for x in chunks if x["asset_id"] in clues
    ][:6]
    write(w / "archive_digest.md", "\n".join(brief)[:1150])
    brief_path = o / "final_reply_brief.md"
    if brief_path.exists():
        brief_path.unlink()
    bootstrap_outputs(
        w,
        o,
        dict(case_id=cid, assets=assets, tables=[]),
        schema,
        errors=[x["code"] + " " + x["relpath"] for x in issues][:20],
        current_step="inventory",
        next_cmd=plan_cmd,
    )
    mgr.record_step_ok(
        "inventory",
        artifacts={"inventory": "archive_inventory.json"},
        next_cmd=plan_cmd,
        case_id=cid,
    )
    trace(w, "archive_inventory", inv["snapshot_sha256"], digest(inv))
    print("inventory", len(assets), "issues", len(issues))


if __name__ == "__main__":
    run(main)
