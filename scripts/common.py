"""Shared file boundaries, evidence matching and portable readers."""

import gzip
import argparse, base64, csv, datetime, hashlib, io, json, math, os, re, shlex
import shutil, stat, subprocess, sys, tarfile, tempfile, unicodedata, zipfile, zlib
import xml.etree.ElementTree as ET
from collections import defaultdict, Counter
from pathlib import Path
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]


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
    return [json.loads(l) for l in readable(p).read_text().splitlines() if l]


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
    write(p, "".join(dump(x) + "\n" for x in rows))


def trace(w, tool, inputs, outputs, **extra):
    p = w / "tool_trace.jsonl"
    row = dict(
        tool=tool,
        timestamp=now(),
        input_sha256=digest(inputs),
        output_sha256=digest(outputs),
        replay_cmd=shlex.join(["python3", "-B", *sys.argv]),
        **extra,
    )
    write_lines(p, (lines(p) if p.exists() else []) + [row])


class BatchParser(argparse.ArgumentParser):
    def parse_args(self, *args, **kwargs):
        opts = super().parse_args(*args, **kwargs)
        _batch_roots.clear()
        for name in ("work", "input", "output"):
            path = getattr(opts, name, None)
            if path:
                _batch_roots.add(absolute(path))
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
    require(all(absolute(p) == p for p in roots), "batch root changed")
    return inv


def config(n):
    return load(ROOT / "config" / n)


RULES = config("archive_and_version_rules.yaml")
TAX = config("metadata_and_fault_taxonomy.yaml")
BODY_HEADING = re.compile(
    r"^(?:appendix|appendices|supplement(?:ary)?|acknowledg(?:e)?ments?|data availability|methods|results|discussion|conclusions?|附录|补充材料|致谢|方法|结果)(?:\b|[一二三四A-Z])",
    re.I,
)


def leaves_references(title, line):
    return bool(
        BODY_HEADING.match(title)
        and len(line) <= 80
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


def quote_in_text(quote, text):
    if not as_str(quote):
        return False
    for join in (True, False):
        bits = [
            b.strip()
            for b in re.split(r"\.{3,}|…", normalize(quote, join))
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
    ref = re.search(rb"/Encrypt\s+(\d+)\s+\d+\s+R", data)[1]
    enc = next(
        values(
            pdf_tokens(
                re.search(rb"\b" + ref + rb"\s+\d+\s+obj\b(.*?)endobj", data, re.S)[1]
            )
        )
    )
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
    if b"%PDF-" not in data[:1024] or b"%%EOF" not in data[-2048:]:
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


def body_chunks(a, pages):
    refs = False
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
            if re.fullmatch(
                r"(references|bibliography|works cited|参考文献)[:：]?", title, re.I
            ):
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
                a["ragged_rows"] = [
                    dict(row=i, actual=len(row), expected=len(data[0]))
                    for i, row in enumerate(data[1:], 2)
                    if len(row) != len(data[0])
                ]
                if a["ragged_rows"]:
                    a["issues"].append("ragged_table_warning")
                a["rows"] = [dict(zip(data[0], r)) for r in data[1:]]
                s = "\n".join(" | ".join(c.replace("\n", " ") for c in r) for r in data)
        elif ext == ".bib":
            a["rows"] = list(bibliography(s))
            s = "\n".join(dump(x) for x in a["rows"])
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

            data = filtered(json.loads(s))
            s = dump(data)
            a["rows"] = [r for r in as_list(data) if isinstance(r, dict)]
            if a["rows"]:
                s = "\n".join(dump(x) for x in a["rows"])
                a["row_lines"] = list(range(1, 1 + len(a["rows"])))
            if isinstance(data, dict):
                s = "\n".join(
                    f"{k}: {v}" for k, v in data.items() if k not in TAX["skip_keys"]
                )
        elif ext in (".html", ".htm"):
            import html

            s = html.unescape(re.sub("<[^>]*>", "\n", s))
        pages = [(1, s.splitlines())]
    return list(body_chunks(a["asset_id"], pages))


WRAPS = (
    "schema",
    "json_schema",
    "output_schema",
    "result_schema",
    "result_json",
    "response_schema",
    "result_json_schema",
)
TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "integer": int,
    "number": (int, float),
    "null": type(None),
}
KEYS = set(
    "type properties required enum const nullable anyOf oneOf allOf items additionalProperties $schema $defs definitions $ref pattern minimum maximum minItems maxItems minLength maxLength title default description examples format".split()
)


def contract(case):
    v = case.get("output_contract")
    notes = []
    for _ in range(16):
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except ValueError:
                break
        if not isinstance(v, dict) or not v:
            break
        inner = None
        for k in WRAPS:
            x = v.get(k)
            if isinstance(x, str) and x.lstrip().startswith("{"):
                try:
                    x = json.loads(x)
                except ValueError:
                    continue
            if isinstance(x, dict) and set(x) & (KEYS | set(WRAPS)):
                inner = x
                break
        if inner is not None:
            v = inner
            continue
        if set(v) == {"result_json"} and v["result_json"] == "result.json":
            break
        if (
            "properties" in v
            or "$ref" in v
            or v.get("type") == "object"
            or "anyOf" in v
            or "oneOf" in v
        ):
            return v, notes
        props = {
            k: {"type": t} for k, t in v.items() if isinstance(t, str) and t in TYPES
        }
        if props:
            return (
                dict(
                    type="object", properties=props, required=as_list(v.get("required"))
                ),
                notes,
            )
        break
    if v:
        notes.append("text_spec: review original instructions")
    return load(ROOT / "schemas/result_fallback.schema.json"), notes


def deref(s, root):
    seen = set()
    while "$ref" in s:
        ref = s["$ref"]
        require(ref.startswith("#/") and ref not in seen, "unsupported reference")
        seen.add(ref)
        item = root
        for k in ref[2:].split("/"):
            item = item[k.replace("~1", "/").replace("~0", "~")]
        s = {**item, **{k: v for k, v in s.items() if k != "$ref"}}
    return s


def validate_against_contract(value, schema, notes=None):
    def validate(v, s, path):
        if isinstance(s, bool):
            return [] if s else [path + " prohibited"]
        s = deref(s, schema)
        if notes is not None:
            for k in sorted(set(s) - KEYS):
                if "annotation " + k not in notes:
                    notes.append("annotation " + k)
        if v is None and s.get("nullable"):
            return []
        errors = []
        for key in ("anyOf", "oneOf", "allOf"):
            if key in s:
                xs = [not validate(v, b, path) for b in s[key]]
                if not dict(anyOf=any(xs), oneOf=sum(xs) == 1, allOf=all(xs))[key]:
                    errors.append(path + " " + key)
        if "enum" in s and v not in s["enum"] or "const" in s and v != s["const"]:
            errors.append(path + " enum/const")
        ty = s.get("type")
        if ty and not any(
            t in TYPES
            and isinstance(v, TYPES[t])
            and not (isinstance(v, bool) and t in ("number", "integer"))
            for t in (ty if isinstance(ty, list) else [ty])
        ):
            return errors + [path + " type"]
        if isinstance(v, dict):
            props = as_dict(s.get("properties"))
            errors.extend(
                path + "." + k + " required"
                for k in as_list(s.get("required"))
                if k not in v
            )
            for k, x in v.items():
                child = props[k] if k in props else s.get("additionalProperties", True)
                if child is not True:
                    errors += validate(x, child, path + "." + k)
        elif isinstance(v, list) and "items" in s:
            for i, x in enumerate(v):
                errors += validate(x, s["items"], path + f"[{i}]")
        if isinstance(v, str) and s.get("pattern") and not re.search(s["pattern"], v):
            errors.append(path + " pattern")
        if isinstance(v, (str, list, int, float)):
            n = len(v) if isinstance(v, (str, list)) else v
            low, high = (
                ("minLength", "maxLength")
                if isinstance(v, str)
                else (
                    ("minItems", "maxItems")
                    if isinstance(v, list)
                    else ("minimum", "maximum")
                )
            )
            if (low in s and n < s[low]) or (high in s and n > s[high]):
                errors.append(path + " bounds")
        return errors

    return validate(value, schema, "$")


def status_of(schema, success):
    root = deref(schema, schema)
    props = as_dict(root.get("properties"))
    if "status" not in props and root.get("additionalProperties") is False:
        return None
    s = deref(as_dict(props.get("status")), schema)
    words = (
        (
            "complete",
            "completed",
            "ok",
            "success",
            "succeeded",
            "done",
            "完成",
            "已完成",
        )
        if success
        else (
            "partial",
            "incomplete",
            "partial_success",
            "in_progress",
            "degraded",
            "failed",
            "部分完成",
            "未完成",
        )
    )
    choices = as_list(s.get("enum"))[:]
    for branch in as_list(s.get("anyOf")) + as_list(s.get("oneOf")):
        b = deref(branch, schema)
        choices.extend(as_list(b.get("enum")))
        if "const" in b:
            choices.append(b["const"])
    return next((x for x in choices if str(x).lower() in words), words[0])


def with_status(obj, schema, success):
    result = dict(obj)
    state = status_of(schema, success)
    if state is not None:
        result["status"] = state
    return result


def downgrade(obj, schema, errors):
    result = with_status(obj, schema, False)
    for k in ("uncertainty", "change_records"):
        if isinstance(result.get(k), list):
            result[k] = result[k] + [
                "blocking_issues " + str(e)[:250] for e in errors[:20]
            ]
    return result
