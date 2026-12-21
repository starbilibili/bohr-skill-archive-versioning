"""Package hygiene and isolated smoke probes. No external service."""

import py_compile
from common import *

sys.path.insert(0, str(ROOT / "examples"))
from run_minimal_demo import Batch


def package(root, strict=False):
    items = list(root.rglob("*"))
    files = [p for p in items if p.is_file()]
    url = root / "GITHUB_URL.txt"
    expected = 43 + int(url.is_file())
    require(
        len(files) == expected and len(files) <= 50,
        "package count " + str(len(files)),
    )
    require(sum(p.stat().st_size for p in files) <= 2000000, "size")
    require(
        not any(
            p.is_symlink() or p.name in (".git", "__py" + "cache__", "." + "DS_Store")
            for p in items
        ),
        "link or cache",
    )
    with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as tmp:
        for i, p in enumerate(files):
            require(
                p.stat().st_size <= 500000
                and (
                    p.name == "LICENSE"
                    or p.suffix
                    in (".md", ".py", ".csv", ".txt", ".bib", ".json", ".yaml", ".yml", ".tex")
                ),
                "extension/size " + p.name,
            )
            s = p.read_text("utf8")
            require(
                not any(
                    x in s
                    for x in ("\x00", "/Use" + "rs/", "/ho" + "me/", "C:" + chr(92))
                ),
                "private path " + p.name,
            )
            require(
                not re.search(
                    r'(?i)(?:sk-|ghp_|github_pat_|AKIA)[a-z0-9_-]{16,}|(?:api_key|password|token)\s*[:=]\s*["\x27][A-Za-z0-9_-]{12,}|[\w.-]+@[\w.-]+\.[a-z]{2,}',
                    s,
                ),
                "credential " + p.name,
            )
            if p.suffix == ".py":
                py_compile.compile(str(p), cfile=str(Path(tmp) / str(i)), doraise=True)
            if p.suffix in (".json", ".yaml"):
                json.loads(s)
    skill = (root / "SKILL.md").read_text()
    sub = (root / "SUBMISSION.md").read_text()
    require(
        re.match(
            r"^---\nname: research-archive-versioning-handoff\ndescription: [^\n]+\n---\n",
            skill,
        )
        and len(skill.encode("utf8")) <= 6800
        and "Use when" in skill
        and "Do not use for" in skill
        and "set -euo" not in skill
        and not re.search(r"^cat ", skill, re.M)
        and all(
            "export S=" in block and "${S:-" in block
            for block in re.findall(r"```sh\n(.*?)```", skill, re.S)
        ),
        "SKILL format",
    )
    require(
        re.findall("^## .*", sub, re.M) == ["## 好任务", "## 好作品", "## 好效果"]
        and 50 <= len(sub.splitlines()) <= 70,
        "submission format",
    )
    require(
        load(root / "examples/sample_outputs/expected_result_example.json")[
            "_example_notice"
        ]
        == "ILLUSTRATIVE_SYNTHETIC_EXAMPLE_ONLY",
        "notice",
    )
    if strict or url.is_file():
        require(url.is_file(), "missing GitHub URL")
        parts = url.read_text().splitlines()
        require(
            len(parts) == 1
            and re.fullmatch(
                r"https://github\.com/[\w.-]+/[\w.-]+(?:/[^ \n]*)?", parts[0]
            ),
            "invalid GitHub reference",
        )
    return len(files)


def pdf_sample(mode="normal"):
    # Tiny, valid cross-reference table with optional Standard R2 security.
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
    ]
    page = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>"
    objects.extend(
        [page, page, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    )
    body = b"BT /F1 10 Tf 1 0 0 1 30 700 Tm (Left top laboratory data) Tj 1 0 0 1 30 680 Tm (Left bottom) Tj 1 0 0 1 330 700 Tm (Right top) Tj 1 0 0 1 330 680 Tm (Right bottom) Tj ET"
    if mode == "glyph":
        body = body.replace(b"data", b"data (cid:32)")
    if mode == "scan":
        body = b""
    enc = b""
    if mode in ("empty", "locked"):
        fid = md5(b"fixture")
        password = PAD if mode == "empty" else (b"private" + PAD)[:32]
        owner = rc4(md5((b"owner" + PAD)[:32])[:5], password)
        k = md5(password + owner + (-4).to_bytes(4, "little", signed=True) + fid)[:5]
        user = rc4(k, PAD)
        body = decrypt_stream(k, 6, 0, body, len(body))
        enc = b" /Encrypt 7 0 R /ID [<%s><%s>]" % ((fid.hex().encode(),) * 2)
    objects.append(b"<< /Length %d >>\nstream\n" % len(body) + body + b"\nendstream")
    if enc:
        objects.append(
            b"<< /Filter /Standard /V 1 /R 2 /P -4 /O <%s> /U <%s> >>"
            % (owner.hex().encode(), user.hex().encode())
        )
    if mode == "scan":
        objects.append(
            b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /Length 1 >>\nstream\nX\nendstream"
        )
    data = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    start = len(data)
    data += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(
        b"%010d 00000 n \n" % x for x in offsets
    )
    return (
        data
        + b"trailer\n<< /Size %d /Root 1 0 R" % (len(objects) + 1)
        + enc
        + b" >>\nstartxref\n%d\n" % start
        + b"%%EOF\n"
        + b" " * 1500
    )


@contextmanager
def hazards(b):
    d = b.i / "z"
    deep = d / ("/".join("层" + str(i) for i in range(12)))
    write(deep / "科研_原始#1 (final)&v2%.csv", "a,b\n1\n2,3,4\n")
    for mode in ("normal", "glyph", "empty", "locked", "scan"):
        write(d / (mode + ".pdf"), pdf_sample(mode))
    write(d / "bad.pdf", b"%PDF-1.4")
    for name, member in [
        ("good", "数据/a.csv"),
        ("slip", "../escape.txt"),
        ("bomb", "many.txt"),
    ]:
        with zipfile.ZipFile(d / (name + ".zip"), "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(member, b"X" * 80000 if name == "bomb" else b"a,b\n7,5")
    write(d / "bad.zip", (d / "good.zip").read_bytes()[:-16])
    with tarfile.open(d / "good.tar.gz", "w:gz") as t:
        info = tarfile.TarInfo("data/run.txt")
        info.size = 5
        t.addfile(info, io.BytesIO(b"hello"))
    write(d / "readonly.txt", "read only")
    (d / "readonly.txt").chmod(0o444)
    write(d / "closed", "secret")
    write(d / "hidden/a", "hidden")
    (d / "escape").symlink_to(b.d / "external")
    (d / "inside").symlink_to(d / "closed")
    try:
        (d / "closed").chmod(0)
        (d / "hidden").chmod(0)
        yield d
    finally:
        (d / "closed").chmod(0o644)
        (d / "hidden").chmod(0o755)
        (d / "readonly.txt").chmod(0o644)


def probe(stdlib):
    with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as tmp:
        b = Batch(tmp, stdlib)
        with hazards(b) as d:
            b.start()
            require(
                all(
                    p.is_file()
                    for p in (
                        b.w / "partial_diagnostics.json",
                        b.w / "state.json",
                        b.o / "final_reply_brief.md",
                        b.o / "result.json",
                    )
                ),
                "bootstrap artifacts",
            )
            inv = b.get("archive_inventory")
            links = {
                a["relpath"]: a["symlink_escapes_root"]
                for a in inv["assets"]
                if "skipped_symlink" in a["issues"]
            }
            require(
                links == {"z/inside": False, "z/escape": True}, "link classification"
            )
            codes = {x["code"] for x in inv["exceptions"]}
            require(
                {
                    "file_unreadable",
                    "directory_unreadable",
                    "skipped_symlink",
                    "corrupt_archive",
                    "zip_bomb_blocked",
                    "zip_slip_blocked",
                    "ragged_table_warning",
                    "unextractable_scan_layer",
                    "corrupt_or_encrypted",
                    "partial_glyph_loss",
                }
                <= codes,
                "diagnostics " + str(codes),
            )
            require(
                sum(bool(a.get("parent_archive_id")) for a in inv["assets"]) == 2,
                "safe unpack",
            )
            for mode, status in [
                ("empty", "ok"),
                ("locked", "corrupt_or_encrypted"),
                ("scan", "unextractable_scan_layer"),
            ]:
                require(
                    extract_pdf(d / (mode + ".pdf"), stdlib)["status"] == status, mode
                )
            b.stage()
            require(
                not list(b.w.rglob("*.jsonl")) and not list(b.o.rglob("*.jsonl")),
                "jsonl artifacts",
            )
            require(
                all(
                    stat.S_IMODE(p.stat().st_mode) == 0o644
                    for p in b.w.rglob("*")
                    if p.is_file()
                ),
                "mode",
            )
            return b.get("rollback_verification")["restored_files_count"]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--strict-github", action="store_true")
    p.add_argument("--stdlib-only", action="store_true")
    a = p.parse_args()
    n = package(ROOT, a.strict_github)
    count = probe(a.stdlib_only)
    demos = [
        json.loads(
            subprocess.check_output(
                [sys.executable, "-B", ROOT / "examples/run_minimal_demo.py", *flags]
            )
        )
        for flags in ([], ["--stdlib-only"])
    ]
    require(demos[0] == demos[1], "mode fingerprint drift")
    print(dump(dict(files=n, modes_match=True, hazard_restored=count, **demos[0])))


if __name__ == "__main__":
    run(main)
