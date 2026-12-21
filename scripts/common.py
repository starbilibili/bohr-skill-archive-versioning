"""Shared file boundaries, evidence matching and portable readers."""

import gzip
import argparse, base64, csv, datetime, hashlib, io, json, math, os, re, shlex
import shutil, stat, subprocess, sys, tarfile, tempfile, unicodedata, zipfile, zlib
import xml.etree.ElementTree as ET
from collections import defaultdict, Counter
from pathlib import Path
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]

from harness_core.common_schema import (
    DEFAULT_FALLBACK_SCHEMA,
    KEYS,
    TYPES,
    WRAPS,
    build_schema_placeholder,
    deref,
    discover_output_contract,
    property_specs,
    prune_closed,
    schema_choices,
    validate_against_contract,
)
from harness_core.common_schema import status_of as _core_status_of
from harness_core.error_accumulator import AccumulatedValidationError, ErrorAccumulator
from harness_core.bounded_io import (
    BRIEF_MAX_CHARS,
    BRIEF_MAX_TOKENS,
    HARD_MAX_CHARS,
    compile_final_reply_brief,
    estimate_tokens,
    md_bullets,
    md_table,
    paginate_items,
    read_records,
    set_batch_roots,
    write_json_records,
)


def as_dict(v):
    return v if isinstance(v, dict) else {}


def as_list(v):
    return v if isinstance(v, list) else []


def as_str(v):
    return v if isinstance(v, str) else ""


def dump(v):
    return json.dumps(
        v, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    )


def digest(v):
    return hashlib.sha256(v if isinstance(v, bytes) else dump(v).encode()).hexdigest()


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


# Each CLI process handles one batch. Keep the resolved roots for subsequent
# reads and writes, including paths reconstructed from the inventory.
_batch_roots = set()


def absolute(p):
    raw = Path(p).absolute()
    require(not raw.is_symlink(), "symlink boundary " + str(raw))
    require(".." not in raw.parts, "unsafe parent")
    if _batch_roots:
        for parent in raw.parents:
            if parent in _batch_roots:
                require(not parent.is_symlink(), "symlink boundary " + str(parent))
                break
            if parent.is_symlink():
                # Resolve only the prefix preceding this link. An ancestor
                # outside the batch (e.g. the system temp alias) is allowed.
                base = parent.parent.resolve()
                require(
                    not any(base.is_relative_to(root) for root in _batch_roots),
                    "symlink boundary " + str(parent),
                )
    return raw.resolve()


def safe(rel):
    require(
        isinstance(rel, str)
        and rel
        and not re.search(r"(^/|\\|^[A-Za-z]:|[\x00])", rel)
        and all(t not in (".", "..", "") for t in rel.split("/")),
        "unsafe path " + str(rel),
    )
    return rel


def readable(p):
    p = absolute(p)
    m = p.stat().st_mode
    require(stat.S_ISREG(m) and m & 0o444, "file_unreadable " + str(p))
    return p


def sha(p):
    h = hashlib.sha256()
    with readable(p).open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def load(p):
    return json.loads(readable(p).read_text("utf-8-sig"))


def lines(p):
    return read_records(p)


def chmod(p, m):
    try:
        os.chmod(p, m)
    except OSError:
        pass


def mkdir(p):
    p = absolute(p)
    if not p.exists():
        mkdir(p.parent)
        p.mkdir(exist_ok=True)
        chmod(p, 0o755)
    return p


@contextmanager
def atomic(p):
    p = absolute(p)
    require(not p.is_relative_to("/input"), "read-only input")
    mkdir(p.parent)
    fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".tmp")
    os.close(fd)
    try:
        yield Path(tmp)
        try:
            os.chmod(tmp, 0o644)
        except OSError:
            pass
        os.replace(tmp, p)
    finally:
        Path(tmp).unlink(missing_ok=True)


def write(p, v):
    with atomic(p) as t:
        if isinstance(v, bytes):
            t.write_bytes(v)
        else:
            t.write_text(v if isinstance(v, str) else dump(v) + "\n", "utf8")


def copy(src, dst, h):
    with atomic(dst) as t:
        shutil.copyfile(readable(src), t)
        try:
            shutil.copystat(src, t)
        except OSError:
            chmod(t, 0o644)
        chmod(t, 0o644)
        require(sha(t) == h, "HASH_MISMATCH_ABORT")


def publish(src, dst, h):
    # Link only to a private intermediate copy. Export must not alias staging.
    with atomic(dst) as t:
        with tempfile.TemporaryDirectory(dir=t.parent) as d:
            clone = Path(d) / "data"
            copy(src, clone, h)
            t.unlink()
            try:
                os.link(clone, t)
            except OSError:
                shutil.copyfile(clone, t)
            require(sha(t) == h, "HASH_MISMATCH_ABORT")


def write_lines(p, rows):
    write(p, json.dumps(list(rows), ensure_ascii=False, indent=2) + "\n")


def trace(w, tool, inputs, outputs, **extra):
    p = w / "tool_trace.json"
    row = dict(
        tool=tool,
        timestamp=now(),
        input_sha256=digest(inputs),
        output_sha256=digest(outputs),
        replay_cmd=shlex.join(["python3", "-B", *sys.argv]),
        **extra,
    )
    write_lines(p, (read_records(p) if p.exists() else []) + [row])


class BatchParser(argparse.ArgumentParser):
    def parse_args(self, *args, **kwargs):
        opts = super().parse_args(*args, **kwargs)
        _batch_roots.clear()
        for name in ("work", "input", "output"):
            path = getattr(opts, name, None)
            if path:
                _batch_roots.add(absolute(path))
        set_batch_roots(*_batch_roots)
        # Resolve the roots together, independent of argument order. During
        # replay keep auxiliary paths intact until inventory() registers the
        # input and output roots and readable() can check every component.
        for name, value in vars(opts).items():
            if isinstance(value, Path):
                if hasattr(opts, "input") or name in (
                    "work",
                    "output",
                    "questions_out",
                ):
                    setattr(opts, name, absolute(value))
                else:
                    absolute(value)
                    setattr(opts, name, value.absolute())
        return opts


def parser(*names):
    a = BatchParser()
    a.add_argument("--work", type=Path, required=True)
    a.add_argument("--stdlib-only", action="store_true")
    for n in names:
        a.add_argument("--" + n, type=Path)
    return a


def run(main):
    try:
        main()
    except Exception as e:
        print("BLOCKED", str(e)[:390], file=sys.stderr)
        sys.exit(2)


def separate(*paths):
    for a in paths:
        for b in paths:
            if a is not b:
                require(not a.is_relative_to(b), "overlapping roots")
    require(len(set(paths)) == len(paths), "duplicate root")


def inventory(w):
    inv = load(w / "archive_inventory.json")
    roots = (Path(inv["input"]), w, Path(inv["output"]))
    separate(*roots)
    _batch_roots.update(roots)
    set_batch_roots(*roots)
    require(all(absolute(p) == p for p in roots), "batch root changed")
    return inv


def config(n):
    return load(ROOT / "config" / n)


RULES = config("archive_and_version_rules.yaml")
TAX = config("metadata_and_fault_taxonomy.yaml")
REF_HEADING = re.compile(
    r"^(?:references(?:\s+and\s+notes)?|bibliography|works\s+cited|literature\s+cited|参考文献|参考书目|引用文献)[:：]?$",
    re.I,
)
BODY_HEADING = re.compile(
    r"^(?:appendix|appendices|supplement(?:ary)?|acknowledg(?:e)?ments?|author\s+contributions|funding|competing\s+interests|ethics(?:\s+statement)?|declaration|data\s+availability|code\s+availability|methods|results|discussion|conclusions?|附录|补充材料|致谢|作者贡献|基金(?:资助)?|利益冲突|伦理声明|方法|结果|讨论|结论)(?:\b|[一二三四A-Z0-9]|$)",
    re.I,
)


def leaves_references(title, line):
    if not BODY_HEADING.match(title):
        return False
    stripped = line.lstrip()
    is_explicit_heading = bool(
        re.match(r"^(?:#{1,6}\s+|\\(?:sub)*section\*?\{)", stripped)
    )
    if is_explicit_heading and not re.search(r"https?://|doi\b|10\.\d{4,}/", line, re.I):
        return len(line) <= 120
    return bool(
        len(line) <= 80
        and not re.search(
            r"[。.:：]$|https?://|doi\b|10\.\d{4,}/|(?:19|20)\d{2}", line, re.I
        )
    )


def normalize(s, join=False):
    s = (
        unicodedata.normalize("NFKC", s)
        .translate(str.maketrans("–—−‐‑“”’‘", '-----""' + "''"))
        .replace("\xad", "")
    )
    s = re.sub(r"(?<=\w)-[ \t]*\r?\n\s*(?=\w)", "\ue000", s)
    return " ".join(s.replace("\ue000", "" if join else "-").split()).casefold()


def strip_fence_lines(s):
    lines_kept = [
        ln for ln in as_str(s).splitlines()
        if not re.match(r"^[ \t]*(?:`{3,}|~{3,})[^\n]*$", ln)
    ]
    return "\n".join(lines_kept)


def quote_in_text(quote, text):
    if not as_str(quote):
        return False
    candidates = [as_str(quote)]
    if re.search(r"^[ \t]*(?:`{3,}|~{3,})", as_str(quote), re.M):
        stripped = strip_fence_lines(quote)
        if stripped.strip():
            candidates.append(stripped)
    for cand_q in candidates:
        for join in (True, False):
            bits = [
                b.strip()
                for b in re.split(r"\.{3,}|…", normalize(cand_q, join))
                if b.strip()
            ]
            pos = 0
            body = normalize(text, join)
            for b in bits:
                i = body.find(b, pos)
                if i < 0:
                    break
                pos = i + len(b)
            else:
                if bits:
                    return True
    return False


def compact(anchors, max_n=12):
    a = [str(x).strip(" ,|[]–-") for x in anchors]
    return ", ".join(a[:max_n]) + (f" …(+{len(a)-max_n})" if len(a) > max_n else "")


compact_anchors = compact


def decode(b):
    for e in (
        ["utf-8-sig"]
        + (["utf-16"] if b.startswith((b"\xff\xfe", b"\xfe\xff")) else [])
        + ["gb18030", "cp1252"]
    ):
        try:
            return b.decode(e), e
        except UnicodeError:
            pass
    return b.decode("cp1252", "replace"), "cp1252-lossy"


# Empty user password only, PDF Standard Security revisions 2 and 3.
def rc4(key, b):
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) % 256
        s[i], s[j] = s[j], s[i]
    i = j = 0
    out = bytearray()
    for x in b:
        i = (i + 1) % 256
        j = (j + s[i]) % 256
        s[i], s[j] = s[j], s[i]
        out.append(x ^ s[(s[i] + s[j]) % 256])
    return bytes(out)


PAD = bytes.fromhex("28bf4e5e4e758a4164004e56fffa01082e2e00b6d0683e802f0ca9fe6453697a")


def md5(b):
    return hashlib.md5(b).digest()


def empty_key(data):
    m_ref = re.search(rb"/Encrypt\s+(\d+)\s+\d+\s+R", data)
    if m_ref:
        ref = m_ref[1]
        m_obj = re.search(rb"\b" + ref + rb"\s+\d+\s+obj\b(.*?)endobj", data, re.S)
        require(m_obj is not None, "missing encrypt object")
        enc = next(values(pdf_tokens(m_obj[1])))
    else:
        m_inline = re.search(rb"/Encrypt\s*(<<.*?>>)", data, re.S)
        require(m_inline is not None, "missing encrypt dict")
        enc = next(values(pdf_tokens(m_inline[1])))
    fid = next(values(pdf_tokens(data.split(b"/ID", 1)[1])))[0]
    rev = enc["/R"]
    require(rev in (2, 3) and enc["/Filter"] == "/Standard", "unsupported encryption")
    n = 5 if rev == 2 else int(enc["/Length"]) // 8
    key = md5(PAD + enc["/O"] + enc["/P"].to_bytes(4, "little", signed=True) + fid)[:n]
    if rev == 2:
        check = rc4(key, PAD)
    else:
        for _ in range(50):
            key = md5(key)[:n]
        check = md5(PAD + fid)
        for i in range(20):
            check = rc4(bytes(x ^ i for x in key), check)
    require(enc["/U"].startswith(check), "locked")
    return key


def decrypt_stream(key, num, gen, raw, size):
    seed = key + num.to_bytes(3, "little") + gen.to_bytes(2, "little")
    return rc4(md5(seed)[: min(16, len(key) + 5)], raw[:size])


def pdfstr(b):
    if not isinstance(b, bytes):
        return str(b or "")
    if b.startswith((b"\xfe\xff", b"\xff\xfe")):
        return b.decode("utf-16", "replace")
    try:
        return b.decode()
    except UnicodeError:
        return b.decode("cp1252", "replace")


LEX = re.compile(rb"%[^\r\n]*|<<|>>|<[a-fA-F0-9\s]*>|\[|\]|\(|/?[^\s<>\[\]()%/]+")
REF = re.compile(rb"(\d+)\s+\d+\s+R\b")


def pdf_tokens(data):
    i = 0
    while True:
        m = LEX.search(data, i)
        if not m:
            return
        t, i = m[0], m.end()
        if t.startswith(b"%"):
            continue
        if t == b"(":
            depth, buf = 1, bytearray()
            while i < len(data) and depth:
                c = data[i : i + 1]
                i += 1
                if c == b"\\":
                    octal = re.match(rb"[0-7]{1,3}", data[i : i + 3])
                    if octal:
                        buf.append(int(octal[0], 8) % 256)
                        i += len(octal[0])
                        continue
                    c = data[i : i + 1]
                    i += 1
                    if c in (b"\r", b"\n"):
                        i += int(c == b"\r" and data[i : i + 1] == b"\n")
                        continue
                    c = {
                        b"n": b"\n",
                        b"r": b"\r",
                        b"t": b"\t",
                        b"b": b"\b",
                        b"f": b"\f",
                    }.get(c, c)
                else:
                    depth += (c == b"(") - (c == b")")
                if depth:
                    buf.extend(c)
            yield bytes(buf)
        elif t.startswith(b"<") and t != b"<<":
            h = b"".join(t[1:-1].split())
            yield bytes.fromhex((h + b"0" * (len(h) % 2)).decode())
        elif re.fullmatch(rb"[+-]?(?:\d+\.?\d*|\.\d+)", t):
            ref = REF.match(data, m.start())
            if ref:
                yield (int(t),)
                i = ref.end()
            else:
                yield float(t) if b"." in t else int(t)
        else:
            yield t.decode("latin1")


def values(stream):
    for t in stream:
        if t in ("]", ">>"):
            return
        if t in ("[", "<<"):
            a = list(values(stream))
            yield a if t == "[" else dict(zip(a[::2], a[1::2]))
        else:
            yield t


def pdf_lines(stream, maps):
    x = y = ox = oy = leading = 0
    sx = sy = 1
    size, font, stack, spans = 12, "", [], []
    ctm = (1, 0, 0, 1, 0, 0)
    saved = []

    def point(x, y):
        a, b, c, d, e, f = ctm
        return a * x + c * y + e, b * x + d * y + f

    for op in values(pdf_tokens(stream)):
        if not isinstance(op, str) or op.startswith("/"):
            stack.append(op)
            continue
        args, stack = stack, []
        if op == "q":
            saved.append(ctm)
        elif op == "Q" and saved:
            ctm = saved.pop()
        elif op == "cm" and len(args) >= 6:
            a, b, c, d, e, f = args[-6:]
            A, B, C, D, _, _ = ctm
            ctm = (
                a * A + b * C,
                a * B + b * D,
                c * A + d * C,
                c * B + d * D,
                *point(e, f),
            )
        elif op == "BT":
            x = y = ox = oy = 0
            sx = sy = 1
        elif op == "Tf":
            font, size = args[-2:]
        elif op == "Tm":
            sx, sy = args[-6], args[-3]
            x, y = ox, oy = args[-2:]
        elif op in ("Td", "TD"):
            if op == "TD":
                leading = -args[-1]
            x = ox = ox + sx * args[-2]
            y = oy = oy + sy * args[-1]
        elif op == "TL":
            leading = args[-1]
        elif op in ("T*", "'", '"', "Tj", "TJ"):
            if op in ("T*", "'", '"'):
                x = ox
                y = oy = oy - sy * leading
            if op == "T*":
                continue
            cmap = maps.get(font, {})

            def decode(raw):
                if not cmap:
                    return pdfstr(raw)
                n = len(next(iter(cmap)))
                return "".join(
                    cmap.get(raw[i : i + n], "�") for i in range(0, len(raw), n)
                )

            s = "".join(
                decode(v) if isinstance(v, bytes) else (" " if v < -120 else "")
                for v in (args[-1] if op == "TJ" else [args[-1]])
            )
            width = sx * size * sum(1 if ord(c) > 255 else 0.5 for c in s)
            X, Y = point(x, y)
            if s.strip():
                spans.append(
                    (X, Y, s, abs(point(x + width, y)[0] - X), abs(sy * size * ctm[3]))
                )
            x += width
    return spans


def ordered(spans, width):
    rows = sorted(spans, key=lambda s: (-round(s[1], 1), s[0]))
    left = [s for s in rows if s[0] < width * 0.45 and s[0] + s[3] <= width * 0.54]
    right = [s for s in rows if s[0] >= width * 0.48]
    if min(len(left), len(right)) >= 2 and max(
        min(s[1] for s in col) for col in (left, right)
    ) <= min(max(s[1] for s in col) for col in (left, right)):
        top = max(s[1] for s in right)
        return (
            [s for s in rows if s[1] > top]
            + [s for s in left if s[1] <= top]
            + [s for s in right]
            + [s for s in rows if s not in left + right and s[1] <= top]
        ), True
    return rows, False


def cmap_for(data):
    out = {}
    for kind, block in re.findall(rb"beginbf(char|range)(.*?)endbf\1", data, re.S):
        entries = values(pdf_tokens(block))
        for first in entries:
            last = first if kind == b"char" else next(entries)
            dest = next(entries)
            start = int.from_bytes(first, "big")
            count = min(65536, int.from_bytes(last, "big") - start + 1)
            for j in range(count):
                key = (start + j).to_bytes(len(first), "big")
                if isinstance(dest, list):
                    value = dest[j]
                else:
                    value = (int.from_bytes(dest, "big") + j).to_bytes(len(dest), "big")
                out[key] = value.decode("utf-16-be", "replace")
    return out


TEXT_MARKS = ("highlight", "underline", "strikeout", "squiggly")


def pdf_boxes(rect, quads):
    boxes = []
    for i in range(0, len(quads) - 7, 8):
        xx, yy = quads[i : i + 8 : 2], quads[i + 1 : i + 8 : 2]
        boxes.append([min(xx), min(yy), max(xx), max(yy)])
    return boxes or ([rect] if len(rect) == 4 else [])


def parse_pdf(data, path, stdlib):
    if b"%PDF-" not in data[:1024] or b"%%EOF" not in data[-65536:]:
        raise ValueError("truncated_pdf")
    key = empty_key(data) if re.search(rb"/Encrypt\b", data) else None
    budget = 64000000
    objects, streams, issues = {}, {}, []

    def resolve(obj):
        return objects.get(obj[0]) if isinstance(obj, tuple) else obj

    def dictionary(ref):
        obj = resolve(ref)
        return obj if isinstance(obj, dict) else {}

    def numbers(ref):
        seq = resolve(ref)
        if not isinstance(seq, list):
            return []
        try:
            vals = [float(resolve(v)) for v in seq]
            return (
                [int(v) if v.is_integer() else v for v in vals]
                if all(map(math.isfinite, vals))
                else []
            )
        except (TypeError, ValueError, OverflowError):
            return []

    for m in re.finditer(rb"(?s)(\d+)\s+\d+\s+obj\b(.*?)endobj", data):
        num = int(m[1])
        parts = re.split(rb"\bstream\r?\n|\bstream\r", m[2], 1)
        obj = next(values(pdf_tokens(parts[0])), None)
        objects[num] = obj
        if len(parts) > 1:
            raw = parts[1].rsplit(b"endstream", 1)[0]
            if key:
                raw = decrypt_stream(
                    key, num, int(m[0].split()[1]), raw, obj["/Length"]
                )
            filters = obj.get("/Filter", []) if isinstance(obj, dict) else []
            if isinstance(filters, str):
                filters = [filters]
            if isinstance(obj, dict) and obj.get("/Subtype") == "/Image":
                continue
            try:
                for filt in filters:
                    if filt in ("/ASCII85Decode", "/A85"):
                        b85 = raw.strip()
                        if b85.endswith(b"~>") and not b85.startswith(b"<~"):
                            b85 = b"<~" + b85
                        raw = base64.a85decode(b85, adobe=True)
                    elif filt in ("/ASCIIHexDecode", "/AHx"):
                        raw = bytes.fromhex(raw.strip().rstrip(b">").decode("ascii"))
                    elif filt in ("/FlateDecode", "/Fl"):
                        raw = zlib.decompressobj().decompress(raw, budget + 1)
                        require(len(raw) <= budget, "PDF stream limit")
                    else:
                        raise ValueError("unsupported PDF filter")
            except (ValueError, zlib.error):
                issues.append("stream_decode_error")
                continue
            budget -= len(raw)
            require(budget >= 0, "PDF stream limit")
            streams[num] = raw
            if isinstance(obj, dict) and obj.get("/Type") == "/ObjStm":
                try:
                    first = int(obj["/First"])
                    idx = list(map(int, raw[:first].split()))
                    if not 0 < first < len(raw) or not idx or len(idx) % 2:
                        raise ValueError("invalid index")
                    for k, off in zip(idx[::2], idx[1::2]):
                        if not 0 <= off < len(raw) - first:
                            raise ValueError("invalid offset")
                        objects[k] = next(values(pdf_tokens(raw[first + off :])))
                except (
                    KeyError,
                    ValueError,
                    TypeError,
                    OverflowError,
                    StopIteration,
                    RecursionError,
                ):
                    issues.append("invalid_object_stream")
    meta, marks, pages, columns = {}, [], [], []
    for i in re.findall(rb"/Info\s+(\d+)\s+\d+\s+R", data):
        d = dictionary((int(i),))
        for key in [
            "Title",
            "Author",
            "Subject",
            "Keywords",
            "CreationDate",
            "DOI",
            "ModDate",
        ]:
            if d.get("/" + key):
                meta[key.lower()] = pdfstr(resolve(d["/" + key]))
    if key:
        meta.clear()
    tree, seen = [], set()

    def descend(node, inherited):
        d = resolve(node)
        if not isinstance(d, dict) or id(d) in seen:
            return
        seen.add(id(d))
        params = {
            **inherited,
            **{k: d[k] for k in ["/MediaBox", "/Resources", "/Rotate"] if k in d},
        }
        if d.get("/Type") == "/Page":
            tree.append({**params, **d})
        for child in resolve(d.get("/Kids")) or []:
            descend(child, params)

    for d in objects.values():
        if isinstance(d, dict) and d.get("/Type") == "/Catalog":
            descend(d.get("/Pages"), {})
    if not tree:
        tree = [
            d
            for d in objects.values()
            if isinstance(d, dict) and d.get("/Type") == "/Page"
        ]
        issues.append("page_order_unverified")
    if not tree:
        raise ValueError("no_page_tree")
    has_content = False
    for p, d in enumerate(tree, 1):
        media = numbers(d.get("/MediaBox"))
        if len(media) != 4:
            media = [0, 0, 612, 792]
        contents = d.get("/Contents")
        refs = resolve(contents) if isinstance(resolve(contents), list) else [contents]
        spans, maps = [], {}
        resources = dictionary(d.get("/Resources"))
        for name, ref in dictionary(resources.get("/Font")).items():
            font = dictionary(ref)
            to = font.get("/ToUnicode")
            if isinstance(to, tuple):
                try:
                    maps[name] = cmap_for(streams[to[0]])
                except Exception:
                    issues.append("unsupported_cmap")
            elif font.get("/Subtype") == "/Type0":
                issues.append("missing_cmap")
        for ref in refs:
            if isinstance(ref, tuple):
                try:
                    has_content |= bool(streams[ref[0]].strip())
                    spans.extend(pdf_lines(streams[ref[0]], maps))
                except Exception:
                    issues.append("unsupported_page_stream")
        rows, two = ordered(spans, media[2] - media[0])
        if two:
            columns.append(p)
        pages.append("\n".join(s[2] for s in rows))
        for index, ref in enumerate(resolve(d.get("/Annots")) or []):
            a = resolve(ref)
            if not isinstance(a, dict):
                issues.append("missing_annotation_object")
                continue
            subtype = a.get("/Subtype", "/Other")[1:]
            rect = numbers(a.get("/Rect"))
            if len(rect) == 4:
                x0, y0, x1, y1 = rect
                rect = [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
            marks.append(dict(page=p, rect=rect, kind=subtype))
    backend = "stdlib"
    return dict(
        text="\f".join(pages),
        annotations=marks,
        metadata=meta,
        issues=sorted(set(issues)),
        two_column_pages=columns,
        backend=backend,
        empty_pages=[i for i, s in enumerate(pages, 1) if not s.strip()],
    )


PDF_BACKENDS = {
    "fitz": """import fitz
doc=fitz.open(p)
if doc.needs_pass and not doc.authenticate(''): raise ValueError('locked')
pages=[x.get_text('text') for x in doc]""",
    "pdftotext": None,
    "pypdf": """from pypdf import PdfReader
doc=PdfReader(p)
if doc.is_encrypted and not doc.decrypt(''): raise ValueError('locked')
pages=[x.extract_text() or '' for x in doc.pages]""",
    "pdfminer": "from pdfminer.high_level import extract_text\npages=extract_text(p).split('\\f')",
    "pdfplumber": "import pdfplumber\npages=[x.extract_text() or '' for x in pdfplumber.open(p,password='').pages]",
}


BAD_GLYPH = re.compile(r"�|\(cid:\d+\)")
UNSAFE_CONTROL = re.compile(r"[\x00-\x08\x0e-\x1f]")
MIN_READABLE = 20


def clean(s):
    return any(c.isalnum() for c in s) and not (
        BAD_GLYPH.search(s) or UNSAFE_CONTROL.search(s)
    )


def extract_pdf(path, stdlib_only=False):
    path = readable(path)
    raw = path.read_bytes()
    locked = bool(re.search(rb"/Encrypt\s+(?:\d+\s+\d+\s+R\b|<<)", raw))
    images = len(re.findall(rb"/Subtype\s*/Image\b", raw))
    issues = []
    attempts = []
    text = ""
    engine = "none"
    base = {}
    best_fallback = None

    def consider(out, name):
        nonlocal text, engine, best_fallback
        if clean(out):
            text, engine = out, name
            return True
        readable, lost = BAD_GLYPH.subn("", out)
        count = sum(c.isalnum() for c in readable)
        if count >= MIN_READABLE and lost * 10 < count + lost:
            score = (count, -lost)
            if best_fallback is None or score > best_fallback[0]:
                best_fallback = score, name, UNSAFE_CONTROL.sub("", out)
        return False

    if b"%%EOF" not in raw[-2048:] or b"%PDF-" not in raw[:1024]:
        issues.append("truncated_pdf")
    else:
        if not stdlib_only:
            for name, script in PDF_BACKENDS.items():
                cmd = ["pdftotext", "-enc", "UTF-8", str(path), "-"]
                if script:
                    cmd = [
                        sys.executable,
                        "-I",
                        "-B",
                        "-c",
                        "import sys\np=sys.argv[1]\n"
                        + script
                        + "\nsys.stdout.buffer.write('\\f'.join(pages).encode())",
                        str(path),
                    ]
                attempts.append(name)
                try:
                    out = subprocess.run(
                        cmd, capture_output=True, check=True, timeout=30
                    ).stdout.decode("utf8", errors="replace")
                    if consider(out, name):
                        break
                except (subprocess.SubprocessError, OSError):
                    pass
        try:
            base = parse_pdf(raw, path, True)
            issues.extend(base["issues"])
            if not text:
                attempts.append("stdlib")
                consider(base["text"], "stdlib")
        except Exception as exc:
            issues.append("stdlib:" + str(exc)[:120])
    status = "ok"
    if not text and best_fallback:
        _, engine, text = best_fallback
        issues.append("partial_glyph_loss")
    elif not text and (locked or "truncated_pdf" in issues or not images):
        status = "corrupt_or_encrypted"
    elif images and sum(c.isalnum() for c in text) < min(
        MIN_READABLE, max(8, images * 3)
    ):
        status = "unextractable_scan_layer"
    # Stream exporters terminate pages. Page-list backends only join them.
    if engine in ("pdftotext", "pdfminer"):
        text = text.rstrip("\r\n \t")
        n = text.count("\f") + 1
        real_blank = (
            n in base.get("empty_pages", []) and n == base["text"].count("\f") + 1
        )
        if not real_blank:
            text = text.removesuffix("\f")
    pages = (
        [(i, p.splitlines()) for i, p in enumerate(text.split("\f"), 1)]
        if status == "ok"
        else []
    )
    meta = base.get("metadata") or {}

    if status == "ok" and any(not any(s.strip() for s in ls) for _, ls in pages):
        issues.append("empty_pdf_page")
    return dict(
        pages=pages,
        metadata=meta,
        status=status,
        extractor=engine,
        issues=issues,
        encrypted=locked,
        attempts=attempts,
        two_column_pages=base.get("two_column_pages") or [],
        annotations=base.get("annotations") or [],
    )


def archive(p, dest=None, office=False):
    """Validate all paths and budgets before reading data. Never use extractall."""
    ratio = 500 if office else RULES["max_ratio"]
    iszip = office or p.suffix.lower() == ".zip"
    names = set()
    total = 0
    items = []
    if not iszip:
        # Read through the gzip trailer, including CRC, with a bound on tar padding.
        stream = gzip.open if p.name.lower().endswith((".tgz", ".tar.gz")) else open
        with stream(p, "rb") as f:
            count = 0
            tail = b""
            while True:
                block = f.read(1 << 20)
                if not block:
                    break
                count += len(block)
                if count > RULES["max_bytes"] + 4000000:
                    raise ValueError("zip_bomb_blocked")
                tail = (tail + block)[-1024:]
            require(count % 512 == 0 and tail == bytes(1024), "corrupt_archive")
    with zipfile.ZipFile(p) if iszip else tarfile.open(p, "r:*") as arc:
        for i, e in enumerate(arc.infolist() if iszip else arc, 1):
            name = e.filename if iszip else e.name
            if i > RULES["max_members"]:
                raise ValueError("zip_bomb_blocked")
            directory = e.is_dir() if iszip else e.isdir()
            if not iszip:
                name = name.removeprefix("./")
            if directory and name in (".", ""):
                continue
            try:
                name = safe(name.removesuffix("/"))
                require(
                    name.casefold() not in names
                    and (
                        not stat.S_ISLNK(e.external_attr >> 16)
                        if iszip
                        else (directory or e.isfile())
                    ),
                    "link or duplicate",
                )
            except ValueError:
                raise ValueError("zip_slip_blocked")
            names.add(name.casefold())
            if directory:
                continue
            n = e.file_size if iszip else e.size
            total += n
            if (
                n < 0
                or total > RULES["max_bytes"]
                or total > p.stat().st_size * ratio
                or (iszip and n > ratio * e.compress_size)
            ):
                raise ValueError("zip_bomb_blocked")
            items.append((name, e, n))
        out = {}
        for name, e, n in items:
            with arc.open(e) if iszip else arc.extractfile(e) as f:
                b = f.read(n + 1)
            require(len(b) == n, "corrupt_archive")
            if office:
                out[name] = b
            elif dest:
                write(dest / name, b)
            if not office:
                out[name] = digest(b)
    return out


def office_text(p):
    docs = archive(p, office=True)

    def rows(name, tag):
        return ET.fromstring(docs[name]).findall(".//{*}" + tag)

    def txt(el):
        return "".join(t.text or "" for t in el.findall(".//{*}t"))

    if p.suffix.lower() == ".docx":
        return "\n".join(map(txt, rows("word/document.xml", "p")))
    strings = (
        [txt(e) for e in rows("xl/sharedStrings.xml", "si")]
        if "xl/sharedStrings.xml" in docs
        else []
    )
    result = []
    for name in sorted(docs):
        if not re.fullmatch("xl/worksheets/sheet[0-9]+.xml", name):
            continue
        for row in rows(name, "row"):
            cells = []
            for c in row.findall("{*}c"):
                v = c.findtext("{*}v") or txt(c)
                col = 0
                for ch in re.findall("[A-Z]", c.get("r") or ""):
                    col = 26 * col + ord(ch) - 64
                require(col <= 16384, "column bound")
                cells.extend([""] * (col - 1 - len(cells)))
                cells.append(strings[int(v)] if c.get("t") == "s" else v)
            result.append("\t".join(cells))
    return "\n".join(result)


def bibliography(s):
    pos = 0
    while True:
        m = re.search(r"@(\w+)\s*[{(]", s[pos:])
        if not m:
            break
        pos += m.end()
        start = pos
        depth = 1
        while pos < len(s) and depth > 0:
            ch = s[pos]
            if ch == "\\":
                pos += 1
            elif ch == "{":
                depth += 1
            elif ch == "}" or (ch == ")" and s[start - 1] == "(" and depth == 1):
                depth -= 1
            pos += 1
        if m[1].lower() in ("comment", "preamble", "string") or depth:
            continue
        row = {"key": s[start : pos - 1].split(",")[0].strip()}
        for k, v in re.findall(
            r'(?is),\s*(\w+)\s*=\s*(\{(?:[^{}]|\{[^{}]*\})*\}|"[^"]*"|\d+)',
            s[start : pos - 1],
        ):
            row[k.lower()] = v.strip('{}" ')
        for f in (row.get("file") or "").split(";"):
            yield {**row, "file": f.split(":")[-2] if f.count(":") >= 2 else f}


def ris_records(s):
    records = []
    cur = {}
    last_key = None
    tag_map = {
        "TI": "title", "T1": "title",
        "AU": "authors", "A1": "authors",
        "PY": "year", "Y1": "year",
        "DO": "doi",
        "JO": "journal", "JF": "journal", "T2": "journal",
        "L1": "file", "UR": "url",
    }
    for raw_line in s.splitlines():
        m = re.match(r"^([A-Z0-9]{2})\s{1,2}-\s*(.*)$", raw_line)
        if m:
            tag, val = m.group(1), m.group(2).strip()
            if tag == "ER":
                if cur:
                    records.append(cur)
                    cur = {}
                last_key = None
                continue
            key = tag_map.get(tag, tag.lower())
            if tag in ("PY", "Y1"):
                ym = re.search(r"(?:19|20)\d{2}", val)
                val = ym.group(0) if ym else val
            if key == "authors" and key in cur:
                cur[key] = cur[key] + "; " + val
            else:
                cur[key] = val
            last_key = key
        elif last_key and raw_line.startswith(("  ", "\t")) and raw_line.strip():
            cur[last_key] = (cur.get(last_key, "") + " " + raw_line.strip()).strip()
    if cur:
        records.append(cur)
    return records


def nbib_records(s):
    records = []
    cur = {}
    last_key = None
    tag_map = {
        "PMID": "pmid",
        "TI": "title",
        "AB": "abstract",
        "FAU": "authors",
        "AU": "authors",
        "DP": "year",
        "JT": "journal",
        "TA": "journal",
        "AID": "aid",
        "PMC": "pmc",
    }
    for raw_line in s.splitlines():
        if not raw_line.strip():
            if cur:
                records.append(cur)
                cur = {}
                last_key = None
            continue
        m = re.match(r"^([A-Z]{2,4})\s*-\s*(.*)$", raw_line)
        if m:
            tag, val = m.group(1), m.group(2).strip()
            if tag == "PMID" and cur:
                records.append(cur)
                cur = {}
            key = tag_map.get(tag, tag.lower())
            if tag == "DP":
                ym = re.search(r"(?:19|20)\d{2}", val)
                val = ym.group(0) if ym else val
            if tag == "AID":
                if "[doi]" in val.lower():
                    cur["doi"] = re.sub(r"\s*\[doi\].*$", "", val, flags=re.I).strip()
                last_key = None
                continue
            if key == "authors":
                if tag == "AU" and cur.get("authors"):
                    last_key = None
                    continue
                cur["authors"] = (cur["authors"] + "; " + val) if cur.get("authors") else val
            else:
                cur[key] = val
            last_key = key
        elif last_key and raw_line.startswith(("      ", "\t")) and raw_line.strip():
            cur[last_key] = (cur.get(last_key, "") + " " + raw_line.strip()).strip()
    if cur:
        records.append(cur)
    return records


def xml_records(s):
    import xml.etree.ElementTree as ET
    clean_xml = re.sub(r"<!(?:DOCTYPE|ENTITY)\b[^>]*>", "", s, flags=re.I | re.S)
    try:
        root_el = ET.fromstring(clean_xml)
    except ET.ParseError:
        return [], False, []
    def _tag(el):
        return el.tag.split("}")[-1] if "}" in el.tag else el.tag
    def _txt(el):
        return " ".join("".join(el.itertext()).split())
    articles = [el for el in root_el.iter() if _tag(el) in ("PubmedArticle", "MedlineCitation")]
    # Deduplicate when PubmedArticle wraps MedlineCitation
    if any(_tag(el) == "PubmedArticle" for el in articles):
        articles = [el for el in root_el.iter() if _tag(el) == "PubmedArticle"]
    if articles:
        rows = []
        for art in articles:
            rec = {}
            authors = []
            for sub in art.iter():
                t = _tag(sub)
                if t == "PMID" and "pmid" not in rec:
                    rec["pmid"] = _txt(sub)
                elif t == "ArticleTitle" and "title" not in rec:
                    rec["title"] = _txt(sub)
                elif t == "AbstractText":
                    prev = rec.get("abstract", "")
                    part = _txt(sub)
                    if part:
                        rec["abstract"] = (prev + " " + part).strip() if prev else part
                elif t == "Year" and "year" not in rec:
                    ym = re.search(r"(?:19|20)\d{2}", _txt(sub))
                    if ym:
                        rec["year"] = ym.group(0)
                elif t == "MedlineDate" and "year" not in rec:
                    ym = re.search(r"(?:19|20)\d{2}", _txt(sub))
                    if ym:
                        rec["year"] = ym.group(0)
                elif t == "Title" and "journal" not in rec:
                    rec["journal"] = _txt(sub)
                elif t == "ISOAbbreviation" and "journal" not in rec:
                    rec["journal"] = _txt(sub)
                elif t == "ArticleId" and sub.attrib.get("IdType") == "doi" and "doi" not in rec:
                    rec["doi"] = _txt(sub)
                elif t == "Author":
                    ln = next((_txt(c) for c in sub if _tag(c) == "LastName"), "")
                    fn = next((_txt(c) for c in sub if _tag(c) in ("ForeName", "Initials")), "")
                    cn = next((_txt(c) for c in sub if _tag(c) == "CollectiveName"), "")
                    nm = " ".join(x for x in (fn, ln) if x) or cn
                    if nm:
                        authors.append(nm)
            if authors:
                rec["authors"] = "; ".join(authors)
            if rec:
                rows.append(rec)
        return rows, True, []
    jats_articles = [el for el in root_el.iter() if _tag(el) == "article"]
    if jats_articles:
        rows = []
        for art in jats_articles:
            rec = {}
            authors = []
            for sub in art.iter():
                t = _tag(sub)
                if t == "article-title" and "title" not in rec:
                    rec["title"] = _txt(sub)
                elif t == "journal-title" and "journal" not in rec:
                    rec["journal"] = _txt(sub)
                elif t == "article-id" and sub.attrib.get("pub-id-type") == "doi" and "doi" not in rec:
                    rec["doi"] = _txt(sub)
                elif t == "year" and "year" not in rec:
                    ym = re.search(r"(?:19|20)\d{2}", _txt(sub))
                    if ym:
                        rec["year"] = ym.group(0)
                elif t == "abstract" and "abstract" not in rec:
                    rec["abstract"] = _txt(sub)
                elif t == "contrib" and sub.attrib.get("contrib-type", "author") == "author":
                    nm = _txt(sub)
                    if nm:
                        authors.append(nm)
            if authors:
                rec["authors"] = "; ".join(authors)
            if rec:
                rows.append(rec)
        if rows:
            return rows, True, []
    # Generic structured XML text lines
    lines_out = []
    for sub in root_el.iter():
        if len(list(sub)) == 0:
            v = _txt(sub)
            if v:
                lines_out.append(f"{_tag(sub)}: {v}")
    return [], False, lines_out


def body_chunks(a, pages, force_refs=False):
    refs = bool(force_refs)
    fence = False
    section = 0
    for page, ls in pages:
        for line, s in enumerate(ls, 1):
            t = s.strip()
            if t.startswith(("~~~", "```")):
                fence = not fence
                continue
            if fence or not t:
                continue
            title = re.sub(
                r"^(?:#+\s*|\d+[.)]?\s+|\\(?:sub)*section\*?\{)", "", t
            ).strip("} *")
            if force_refs:
                refs = True
            elif REF_HEADING.fullmatch(title):
                refs = True
            elif leaves_references(title, t):
                refs = False
                section += 1
            elif not refs and t.startswith("#"):
                section += 1
            yield dict(
                asset_id=a,
                page=page,
                line=line,
                section=section,
                anchor=f"{a}:p{page}:s{section}:l{line}",
                text=t,
                in_references=refs,
            )


def read_asset(p, a, stdlib):
    ext = p.suffix.lower()
    if p.stat().st_size > (48000000 if ext == ".pdf" else 12000000):
        a["issues"].append("parse_size_limit")
        return []
    if ext == ".pdf":
        pdf = extract_pdf(p, stdlib)
        pages = pdf.pop("pages")
        if pdf["status"] != "ok":
            a["issues"].append(pdf["status"])
        a["issues"] += pdf["issues"]
        a["pdf"] = pdf
    else:
        if ext in (".docx", ".xlsx"):
            s = office_text(p)
        else:
            s, enc = decode(p.read_bytes())
            if "\0" in s:
                a["issues"].append("opaque_binary")
                return []
            if enc != "utf-8-sig":
                a["issues"].append("decoded_as:" + enc)
        if ext in (".csv", ".tsv", ".xlsx"):
            data = list(
                csv.reader(io.StringIO(s), delimiter="," if ext == ".csv" else "\t")
            )
            if data:
                hdr = data[0]
                a["ragged_rows"] = [
                    dict(row=i, actual=len(row), expected=len(hdr))
                    for i, row in enumerate(data[1:], 2)
                    if len(row) != len(hdr)
                ]
                if a["ragged_rows"]:
                    a["issues"].append("ragged_table_warning")
                rows_parsed = []
                for r in data[1:]:
                    rec = dict(zip(hdr, r))
                    if len(r) > len(hdr):
                        rec["_extra"] = r[len(hdr):]
                    rows_parsed.append(rec)
                a["rows"] = rows_parsed
                a["row_lines"] = list(range(2, 2 + len(rows_parsed)))
                s = "\n".join(" | ".join(c.replace("\n", " ") for c in r) for r in data)
        elif ext == ".bib":
            a["rows"] = list(bibliography(s))
            a["row_lines"] = list(range(1, 1 + len(a["rows"])))
            s = "\n".join(dump(x) for x in a["rows"])
        elif ext == ".ris":
            a["rows"] = ris_records(s)
            a["row_lines"] = list(range(1, 1 + len(a["rows"])))
            s = "\n".join(dump(x) for x in a["rows"])
        elif ext == ".nbib":
            a["rows"] = nbib_records(s)
            a["row_lines"] = list(range(1, 1 + len(a["rows"])))
            s = "\n".join(dump(x) for x in a["rows"])
        elif ext == ".xml":
            xrows, is_bib_xml, xlines = xml_records(s)
            if xrows:
                a["rows"] = xrows
                a["row_lines"] = list(range(1, 1 + len(xrows)))
                if is_bib_xml:
                    a["role"] = "bibliography"
                s = "\n".join(dump(x) for x in xrows)
            elif xlines:
                s = "\n".join(xlines)
            else:
                import html
                s = html.unescape(re.sub("<[^>]*>", "\n", s))
        elif ext in (".md", ".markdown") and a["role"] in (
            "admin_version_note",
            "companion_metadata_table",
        ):
            ls = s.splitlines()

            def cells(x):
                return [v.strip() for v in x.strip().strip("|").split("|")]

            for pos, row in enumerate(ls):
                if pos and re.fullmatch(r"[\s|:\-]+", row) and "|" in row:
                    header = cells(ls[pos - 1])
                    if not any(
                        k.lower()
                        in ("file", "filename", "path", "relpath", "文件名", "文件")
                        for k in header
                    ):
                        continue
                    a["rows"], a["row_lines"] = [], []
                    for j, x in enumerate(ls[pos + 1 :], pos + 2):
                        if "|" not in x:
                            break
                        a["rows"].append(dict(zip(header, cells(x))))
                        a["row_lines"].append(j)
                    break
        elif ext in (".jsonl", ".ndjson"):

            def filtered_jl(obj):
                if isinstance(obj, dict):
                    return {
                        k: filtered_jl(v)
                        for k, v in obj.items()
                        if k.lower() not in TAX["skip_keys"]
                    }
                if isinstance(obj, list):
                    return [filtered_jl(v) for v in obj]
                return obj

            items = [
                filtered_jl(json.loads(ln))
                for ln in s.splitlines()
                if ln.strip()
            ]
            a["rows"] = [r for r in items if isinstance(r, dict)]
            if a["rows"]:
                a["row_lines"] = list(range(1, 1 + len(a["rows"])))
            s = "\n".join(dump(x) for x in items)
        elif ext == ".json":

            def filtered(obj):
                if isinstance(obj, dict):
                    return {
                        k: filtered(v)
                        for k, v in obj.items()
                        if k.lower() not in TAX["skip_keys"]
                    }
                if isinstance(obj, list):
                    return [filtered(v) for v in obj]
                return obj

            def normalize_csl(rec):
                if not isinstance(rec, dict):
                    return rec
                out = dict(rec)
                if "issued" in rec and isinstance(rec["issued"], dict):
                    parts = as_list(rec["issued"].get("date-parts"))
                    if parts and isinstance(parts[0], list) and parts[0]:
                        out.setdefault("year", str(parts[0][0]))
                if "container-title" in rec and "journal" not in out:
                    ct = rec["container-title"]
                    out["journal"] = ct[0] if isinstance(ct, list) and ct else ct
                if "author" in rec and isinstance(rec["author"], list) and "authors" not in out:
                    names_list = []
                    for au in rec["author"]:
                        if isinstance(au, dict):
                            full = " ".join(x for x in (au.get("given"), au.get("family")) if x) or au.get("literal", "")
                            if full:
                                names_list.append(full)
                        elif isinstance(au, str):
                            names_list.append(au)
                    if names_list:
                        out["authors"] = "; ".join(names_list)
                if "DOI" in rec and "doi" not in out:
                    out["doi"] = rec["DOI"]
                return out

            data = filtered(json.loads(s))
            s = dump(data)
            raw_list = as_list(data) or (as_list(data.get("items")) if isinstance(data, dict) and isinstance(data.get("items"), list) else [])
            a["rows"] = [normalize_csl(r) for r in raw_list if isinstance(r, dict)]
            if a["rows"]:
                is_csl = any(
                    isinstance(r, dict)
                    and (
                        any(k in r for k in ("issued", "container-title", "DOI", "citation-key", "PMID"))
                        or str(r.get("type") or "").lower() in ("article-journal", "book", "chapter", "paper-conference", "report", "thesis")
                    )
                    for r in raw_list
                ) or bool(re.search(r"(?:^|[._-])(?:csl|bib|references?)(?:$|[._-])", p.stem, re.I))
                if is_csl:
                    a["role"] = "bibliography"
                s = "\n".join(dump(x) for x in a["rows"])
                a["row_lines"] = list(range(1, 1 + len(a["rows"])))
            elif isinstance(data, dict):
                flat_lines = []
                def _emit_dict(d_obj):
                    for k, v in d_obj.items():
                        if str(k).lower() in TAX["skip_keys"]:
                            continue
                        if isinstance(v, dict):
                            _emit_dict(v)
                        else:
                            flat_lines.append(f"{k}: {v}")
                _emit_dict(data)
                s = "\n".join(flat_lines)
        elif ext in (".html", ".htm"):
            import html

            s = html.unescape(re.sub("<[^>]*>", "\n", s))
        pages = [(1, s.splitlines())]
    return list(body_chunks(a["asset_id"], pages, force_refs=(a.get("role") == "bibliography")))


def contract(case):
    return discover_output_contract(
        case, fallback_schema=load(ROOT / "schemas/result_fallback.schema.json")
    )


def status_of(schema, success):
    state = _core_status_of(schema, success)
    if state is not None:
        return state
    if not list(property_specs(schema, "status")):
        return None
    return "complete" if success else "partial"


def with_status(obj, schema, success):
    result = dict(obj)
    state = status_of(schema, success)
    if state is not None:
        result["status"] = state
    return result


def downgrade(obj, schema, errors):
    result = with_status(obj, schema, False)
    msgs = ["blocking_issues " + str(e)[:250] for e in errors[:20]]
    if isinstance(result.get("uncertainty"), list):
        result["uncertainty"] = result["uncertainty"] + msgs
    elif list(property_specs(schema, "uncertainty")):
        result["uncertainty"] = msgs or ["blocking_issues detected"]
    return prune_closed(result, schema, schema)


RESULT_SIZE_BUDGET = 72000


def _bounded_text(s, limit=140):
    t = str(s or "")
    return t if len(t) <= limit else (t[: max(0, limit - 3)] + "...")


def _array_min_items(schema, key):
    for sub in property_specs(schema, key):
        d = deref(sub, schema)
        if isinstance(d, dict) and isinstance(d.get("minItems"), int):
            return max(0, d["minItems"])
    return 0


def _bounded_quote_preserving_value(quote_s, val_s, limit=180):
    t = str(quote_s or "")
    if len(t) <= limit:
        return t
    v = str(val_s or "")
    if v and v in t:
        pos = t.find(v)
        start = max(0, pos - 40)
        end = min(len(t), start + limit - 6)
        snippet = t[start:end]
        return ("..." if start > 0 else "") + snippet + ("..." if end < len(t) else "")
    return _bounded_text(t, limit)


def compress_result(full_obj, schema, notes=None, budget=RESULT_SIZE_BUDGET):
    """Two-tier lossless/bounded-fidelity compressor keeping result <= 72,000 B without zeroing arrays."""
    raw_bytes = len(dump(full_obj).encode("utf-8"))
    if raw_bytes <= budget:
        return full_obj, None

    full_copy = json.loads(dump(full_obj))
    full_sha = digest(full_copy)
    obj = json.loads(dump(full_obj))

    def _size(d):
        return len(dump(d).encode("utf-8"))

    def _attach_meta(d, tier, omitted):
        notice = "Bounded projection applied; full output archived at _index/result_full.json."
        if isinstance(d.get("uncertainty"), list) and notice not in d["uncertainty"]:
            d["uncertainty"] = list(d["uncertainty"]) + [notice]
        if schema.get("additionalProperties", True) is not False or list(property_specs(schema, "compression")):
            d["compression"] = {
                "tier": tier,
                "full_result": "_index/result_full.json",
                "full_sha256": full_sha,
                "full_bytes": raw_bytes,
                "budget_bytes": budget,
                "omitted_counts": omitted,
            }

    # Tier-1: structural lossless/low-loss compaction (deduplicate mirrored blobs, drop empty none-confidence placeholders)
    omitted = {}
    if isinstance(obj.get("inventory"), list):
        obj["inventory"] = [
            {
                k: v
                for k, v in a.items()
                if k in ("asset_id", "relpath", "role", "sha256", "issues", "parent_archive_id", "size")
            }
            if isinstance(a, dict)
            else a
            for a in obj["inventory"]
        ]
    if isinstance(obj.get("change_records"), list):
        obj["change_records"] = [
            {
                k: v
                for k, v in r.items()
                if k in ("asset_id", "action", "source_relpath", "target_relpath", "canonical_ref", "parent_archive_id")
            }
            if isinstance(r, dict)
            else r
            for r in obj["change_records"]
        ]
    vg = obj.get("version_graph")
    if isinstance(vg, dict):
        if isinstance(vg.get("version_diffs"), list):
            compact_diffs = []
            for d in vg["version_diffs"]:
                if not isinstance(d, dict):
                    compact_diffs.append(d)
                    continue
                ch = as_list(d.get("changes"))
                compact_diffs.append(
                    dict(
                        edge=d.get("edge"),
                        hunk_count=len(ch),
                        changes=[
                            {
                                "op": c.get("op"),
                                "old_count": len(as_list(c.get("old"))),
                                "new_count": len(as_list(c.get("new"))),
                                "sample_old": [_bounded_text(x, 80) for x in as_list(c.get("old"))[:1]],
                                "sample_new": [_bounded_text(x, 80) for x in as_list(c.get("new"))[:1]],
                            }
                            if isinstance(c, dict)
                            else c
                            for c in ch[:3]
                        ],
                    )
                )
            vg["version_diffs"] = compact_diffs
        if isinstance(vg.get("metadata_records"), dict):
            for aid, rec in list(vg["metadata_records"].items()):
                if not isinstance(rec, dict):
                    continue
                compact_rec = {}
                for f, ev in rec.items():
                    if isinstance(ev, dict):
                        if not ev.get("value") and ev.get("confidence") == "none":
                            continue
                        ev_copy = dict(ev)
                        if "quote" in ev_copy:
                            ev_copy["quote"] = _bounded_quote_preserving_value(ev_copy["quote"], ev_copy.get("value"), 180)
                        compact_rec[f] = ev_copy
                    else:
                        compact_rec[f] = ev
                vg["metadata_records"][aid] = compact_rec
    if isinstance(obj.get("metadata_records"), dict) and isinstance(vg, dict) and isinstance(vg.get("metadata_records"), dict):
        # Avoid storing full verbose evidence twice when version_graph already carries it
        obj["metadata_records"] = {
            aid: {
                f: (ev.get("value") if isinstance(ev, dict) else ev)
                for f, ev in rec.items()
            }
            if isinstance(rec, dict)
            else rec
            for aid, rec in vg["metadata_records"].items()
        }

    _attach_meta(obj, "L1_structural", omitted)
    obj = prune_closed(obj, schema, schema)
    if _size(obj) <= budget and not validate_against_contract(obj, schema, notes):
        return obj, full_copy

    # Tier-2: salience-ranked array compaction (never zero out non-empty arrays)
    priority_ids = set()
    for ex in as_list(full_copy.get("exceptions")):
        if isinstance(ex, dict) and ex.get("asset_id"):
            priority_ids.add(ex["asset_id"])
    for cf in as_list(full_copy.get("conflicts")):
        if isinstance(cf, dict):
            for k in ("from", "to", "asset_id"):
                if cf.get(k):
                    priority_ids.add(cf[k])
    if isinstance(full_copy.get("version_graph"), dict):
        for e in as_list(full_copy["version_graph"].get("edges")):
            if isinstance(e, dict) and e.get("relation") in ("supersedes", "derived_revision", "ambiguous_version"):
                if e.get("from"):
                    priority_ids.add(e["from"])
                if e.get("to"):
                    priority_ids.add(e["to"])
    for c in as_list(full_copy.get("claims")):
        if isinstance(c, dict):
            for anc in as_list(c.get("anchors")):
                if isinstance(anc, str) and ":" in anc:
                    priority_ids.add(anc.split(":")[0])

    def _salience_key(item):
        if not isinstance(item, dict):
            return (1, "")
        aid = item.get("asset_id") or item.get("from") or ""
        issues = as_list(item.get("issues"))
        act = str(item.get("action") or item.get("relation") or "")
        is_hi = (
            bool(issues)
            or act in ("QUARANTINE_CONFLICT", "SKIP_EXCEPTION", "supersedes", "derived_revision", "ambiguous_version")
            or aid in priority_ids
        )
        return (0 if is_hi else 1, str(aid))

    def _shrink_list(items, cap, min_keep=1):
        if not items:
            return items, 0
        target = max(min_keep, min(len(items), cap))
        if target >= len(items):
            return items, 0
        ranked = sorted(enumerate(items), key=lambda p: (_salience_key(p[1]), p[0]))
        chosen_idx = sorted(idx for idx, _ in ranked[:target])
        return [items[i] for i in chosen_idx], len(items) - target

    base_obj = json.loads(dump(obj))
    for ratio in (0.75, 0.55, 0.35, 0.22, 0.14, 0.08, 0.04, 0.02):
        cand = json.loads(dump(base_obj))
        step_omitted = {}
        # First trim auxiliary arrays before touching core manifest
        aux_keys = ("inventory", "change_records", "sources")
        if ratio <= 0.35:
            aux_keys = ("inventory", "change_records", "sources", "manifest", "exceptions", "conflicts")
        for arr_key in aux_keys:
            arr = cand.get(arr_key)
            if isinstance(arr, list) and arr:
                floor = max(1, _array_min_items(schema, arr_key))
                cap = max(floor, int(len(arr) * ratio))
                if arr_key in ("exceptions", "conflicts") and ratio >= 0.22:
                    cap = len(arr)
                kept, drop_n = _shrink_list(arr, cap, min_keep=floor)
                cand[arr_key] = kept
                if drop_n:
                    step_omitted[arr_key] = drop_n

        cvg = cand.get("version_graph")
        if isinstance(cvg, dict):
            for vg_key in ("version_diffs", "edges", "duplicate_groups"):
                arr = cvg.get(vg_key)
                if isinstance(arr, list) and arr:
                    cap = max(1, int(len(arr) * ratio))
                    kept, drop_n = _shrink_list(arr, cap, min_keep=1)
                    cvg[vg_key] = kept
                    if drop_n:
                        step_omitted[f"version_graph.{vg_key}"] = drop_n
            if isinstance(cvg.get("lineages"), dict) and len(cvg["lineages"]) > 1:
                lin_items = list(cvg["lineages"].items())
                keep_n = max(1, int(len(lin_items) * ratio))
                if keep_n < len(lin_items):
                    cvg["lineages"] = dict(lin_items[:keep_n])
                    step_omitted["version_graph.lineages"] = len(lin_items) - keep_n
            if isinstance(cvg.get("metadata_records"), dict) and ratio <= 0.55:
                md_dict = cvg["metadata_records"]
                keep_ids = [k for k in md_dict if k in priority_ids] or list(md_dict.keys())[:1]
                max_md = max(1, int(len(md_dict) * ratio))
                chosen_ids = list(dict.fromkeys(keep_ids + list(md_dict.keys())))[:max_md]
                if len(chosen_ids) < len(md_dict):
                    step_omitted["version_graph.metadata_records"] = len(md_dict) - len(chosen_ids)
                    cvg["metadata_records"] = {k: md_dict[k] for k in chosen_ids}
                    if "metadata_records" in cand and isinstance(cand["metadata_records"], dict):
                        cand["metadata_records"] = {
                            k: cand["metadata_records"][k]
                            for k in chosen_ids
                            if k in cand["metadata_records"]
                        }
            if ratio <= 0.14:
                if isinstance(cvg.get("statuses"), dict) and len(cvg["statuses"]) > 20:
                    st_dict = cvg["statuses"]
                    keep_st = {k: v for k, v in st_dict.items() if k in priority_ids}
                    for k, v in st_dict.items():
                        if len(keep_st) >= max(5, int(len(st_dict) * ratio)):
                            break
                        keep_st.setdefault(k, v)
                    step_omitted["version_graph.statuses"] = len(st_dict) - len(keep_st)
                    cvg["statuses"] = keep_st
                if isinstance(cvg.get("canonical_ref"), dict) and len(cvg["canonical_ref"]) > 10:
                    cr = cvg["canonical_ref"]
                    keep_cr = dict(list(cr.items())[: max(1, int(len(cr) * ratio))])
                    step_omitted["version_graph.canonical_ref"] = len(cr) - len(keep_cr)
                    cvg["canonical_ref"] = keep_cr

        if ratio <= 0.14 and isinstance(cand.get("claims"), list) and len(cand["claims"]) > max(1, _array_min_items(schema, "claims")):
            claims_list = cand["claims"]
            qa_claims = [c for c in claims_list if isinstance(c, dict) and c.get("question_id")]
            dim_claims = [c for c in claims_list if not (isinstance(c, dict) and c.get("question_id"))]
            floor_c = max(1, _array_min_items(schema, "claims"))
            kept_claims = qa_claims + dim_claims[: max(0, max(floor_c - len(qa_claims), int(len(dim_claims) * ratio)))]
            if len(kept_claims) < len(claims_list):
                step_omitted["claims"] = len(claims_list) - len(kept_claims)
                cand["claims"] = kept_claims

        if ratio <= 0.08 and isinstance(cand.get("uncertainty"), list) and len(cand["uncertainty"]) > 12:
            step_omitted["uncertainty"] = len(cand["uncertainty"]) - 10
            cand["uncertainty"] = cand["uncertainty"][:10]
        if ratio <= 0.08 and isinstance(cand.get("advisory_issues"), list) and len(cand["advisory_issues"]) > 12:
            step_omitted["advisory_issues"] = len(cand["advisory_issues"]) - 10
            cand["advisory_issues"] = cand["advisory_issues"][:10]

        _attach_meta(cand, "L2_tiered", step_omitted)
        cand = prune_closed(cand, schema, schema)
        if _size(cand) <= budget and not validate_against_contract(cand, schema, notes):
            return cand, full_copy

    cand = json.loads(dump(base_obj))
    for arr_key in ("inventory", "change_records", "sources", "manifest", "exceptions", "conflicts", "claims"):
        arr = cand.get(arr_key)
        if isinstance(arr, list) and arr:
            floor = max(1, _array_min_items(schema, arr_key))
            cand[arr_key] = arr[:floor]
    if isinstance(cand.get("version_graph"), dict):
        for k in ("version_diffs", "edges", "duplicate_groups"):
            if isinstance(cand["version_graph"].get(k), list) and cand["version_graph"][k]:
                cand["version_graph"][k] = cand["version_graph"][k][:1]
        for k in ("metadata_records", "statuses", "lineages", "canonical_ref"):
            if isinstance(cand["version_graph"].get(k), dict) and len(cand["version_graph"][k]) > 1:
                first_k = next(iter(cand["version_graph"][k]))
                cand["version_graph"][k] = {first_k: cand["version_graph"][k][first_k]}
        if isinstance(cand.get("metadata_records"), dict) and "metadata_records" in cand["version_graph"]:
            cand["metadata_records"] = cand["version_graph"]["metadata_records"]
    _attach_meta(cand, "L2_tiered_minimal", {"emergency_compact": True})
    cand = prune_closed(cand, schema, schema)
    return cand, full_copy
