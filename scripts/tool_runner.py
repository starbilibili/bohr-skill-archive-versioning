"""Bounded read-only file tools without a shell."""

from common import *
from harness_core.bounded_io import truncate_text_bounded


def main():
    p = parser()
    p.add_argument("--timeout", type=int, default=30)
    p.add_argument("--retries", type=int, default=1)
    p.add_argument("command", nargs=argparse.REMAINDER)
    a = p.parse_args()
    cmd = a.command
    if cmd[:1] == ["--"]:
        cmd = cmd[1:]
    require(
        cmd
        and cmd[0] in ("wc", "head", "tail", "sha256sum", "file")
        and len(cmd) >= 2,
        "choose a read-only tool and files",
    )
    inv = inventory(a.work)
    args = []
    hashes = {}
    for x in cmd[1:]:
        if re.fullmatch(r"-(?:[clw]+|[0-9]+)", x):
            args.append(x)
            continue
        q = absolute(x)
        require(
            q.is_relative_to(inv["input"]) or q.is_relative_to(a.work), "outside scope"
        )
        hashes[str(q)] = sha(q)
        args.append(str(q))
    require(hashes, "no files")
    for attempt in range(min(4, max(1, a.retries + 1))):
        try:
            proc = subprocess.run(
                ["/usr/bin/" + cmd[0], *args],
                capture_output=True,
                timeout=max(1, a.timeout),
            )
            code, out, err = proc.returncode, proc.stdout, proc.stderr
            if not code:
                break
        except subprocess.TimeoutExpired:
            code, out, err = 124, b"", b"timeout"
    d = a.work / "_audit" / digest([cmd, now()])[:16]
    write(d / "stdout.txt", out[:200000])
    write(d / "stderr.txt", err[:200000])
    trace(
        a.work,
        "tool_runner",
        hashes,
        [digest(out), digest(err)],
        directory=str(d),
        exit_code=code,
        attempts=attempt + 1,
    )
    preview = out[:400].decode("utf8", "replace")
    print("exit", code, "logs", str(d)[:300])
    print(truncate_text_bounded(preview, 600) if preview else "(no stdout)")
    sys.exit(code)


if __name__ == "__main__":
    run(main)
