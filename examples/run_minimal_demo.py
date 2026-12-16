"""Offline example and reusable temporary pipeline driver."""

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
S = BASE.parent / "scripts"
sys.path.insert(0, str(S))
from common import *

TOOLS = [
    "archive_inventory",
    "version_and_metadata_auditor",
    "reorg_planner_and_executor",
    "handoff_reconciler",
    "contract_compiler",
    "consistency_auditor",
    "inspect_archive",
    "tool_runner",
]


class Batch:
    def __init__(self, d, stdlib=False):
        self.d = Path(d)
        self.i = self.d / "in"
        self.w = self.d / "work"
        self.o = self.d / "out"
        self.stdlib = stdlib
        shutil.copytree(BASE / "minimal_case", self.i)
        mkdir(self.i / "empty")
        self.replay = load(BASE / "minimal_case_replay.json")

    def call(self, n, *args, code=0):
        cmd = [sys.executable, "-B", S / (TOOLS[n] + ".py"), "--work", self.w]
        if self.stdlib:
            cmd += ["--stdlib-only"]
        if n == 0:
            cmd += ["--input", self.i]
        if n in (0, 3, 4, 5):
            cmd += ["--case", self.i / "case.json"]
        if n in (0, 4, 5):
            cmd += ["--output", self.o]
        if n == 3:
            cmd += ["--payload", self.w / "handoff_payload.json"]
        r = subprocess.run([*cmd, *args], capture_output=True, text=True, timeout=120)
        require(
            r.returncode == code,
            f"{TOOLS[n]} {r.returncode} {r.stderr} {r.stdout}"[:600],
        )
        return r.stdout

    def get(self, name):
        return load(self.w / (name + ".json"))

    def put(self, name, x):
        write(self.w / (name + ".json"), x)

    def start(self):
        self.call(0)
        self.call(6, "--questions-out", self.w / "extracted_questions.json")
        self.put("curation_plan", self.replay["curation_plan"])
        self.call(1)

    def stage(self):
        self.call(2, "--dry-run")
        require(not (self.w / "staged_archive").exists(), "dry-run wrote tree")
        self.call(2)
        self.call(2, "--rollback-verify")

    def handoff(self):
        payload = self.replay["handoff_payload"]
        for c in as_list(payload.get("claims")):
            if c.get("question_id") == "Q1":
                c["anchor"] = next(
                    x["anchor"]
                    for x in lines(self.w / "chunks.jsonl")
                    if x["text"] == c["quote"]
                    and self.get("version_graph")["statuses"][x["asset_id"]]
                    == "current_effective"
                )
        self.put("handoff_payload", payload)
        self.call(3)
        write(self.w / "draft.md", self.replay["draft"])

    def finish(self, code=0):
        self.call(4, "--append-missing-claims")
        self.call(5, code=code)
        return load(self.o / "result.json")

    def demo(self):
        self.start()
        self.stage()
        self.handoff()
        r = self.finish()
        require(
            r["status"] == "complete"
            and r["rollback_verification"]["hash_match_rate"] == 1,
            "not verified",
        )
        return dict(
            status=r["status"],
            conservation=r["conservation"],
            restored=r["rollback_verification"]["restored_files_count"],
            fingerprint=digest(
                [
                    r["sources"],
                    r["version_graph"]["edges"],
                    r["metadata_records"],
                    r["conservation"],
                    r["claims"],
                ]
            ),
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--stdlib-only", action="store_true")
    p.add_argument("--keep", action="store_true")
    a = p.parse_args()
    temp_root = Path("/tmp").resolve()
    with tempfile.TemporaryDirectory(dir=temp_root) as tmp:
        b = Batch(tempfile.mkdtemp(dir=temp_root) if a.keep else tmp, a.stdlib_only)
        print(dump(b.demo()))
        if a.keep:
            print(b.d)
