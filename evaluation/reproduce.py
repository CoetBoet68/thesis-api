"""Verify the stored study data and repeat the calculations from individual records."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
if not __debug__:
    sys.exit("Run without -O so the checks are active.")
if sys.version_info < (3, 12):
    sys.exit("Use Python 3.12 or newer.")


def lines(name):
    with (HERE / name).open(encoding="utf-8") as f:
        return [json.loads(row) for row in f]


def run(name, *args, expected=None):
    cmd = [sys.executable, "-B", HERE / name, *args]
    print("Checking", name, flush=True)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", HF_HUB_OFFLINE="1")
    for option in ("KAN43_EVIDENCE", "KAN43_RUN", "INTENT_RUN", "NOTES_RUN", "ANSWER_WORK", "PYTHONPATH"):
        env.pop(option, None)
    if expected is None:
        subprocess.run(cmd, check=True, env=env, cwd=HERE)
        return
    data = subprocess.check_output(cmd, env=env, cwd=HERE)
    reference = (HERE / expected).read_bytes()
    if expected.endswith(".json"):
        assert json.loads(data) == json.loads(reference), name
    else:
        assert data == reference, name


for row in (HERE / "SHA256SUMS").read_text().splitlines():
    digest, filename = row.split("  ", 1)
    target = HERE / filename
    assert target.resolve().is_relative_to(HERE) and not target.is_symlink()
    with target.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != digest:
            raise SystemExit(f"Checksum mismatch: {filename}")
print("Checksums verified.", flush=True)

run("routing/analyse.py", expected="routing/evidence/results.json")
# First 40 cases, then 120 regression cases and 36 further requests.
initial = lines("routing/neural.jsonl")
revised = lines("routing/refined.jsonl")
final = lines("routing/meeting.jsonl")
assert len(initial) == 160 and len(revised) == len(final) == 227
assert [r[2:5:2] for r in initial] == [r[2:5:2] for r in revised[:160]]
assert [r[2:5:2] for r in revised] == [r[2:5:2] for r in final]
for label, rows, expected in [
    ("first set", initial[:40], 34),
    ("revised", revised[:40], 35),
    ("further requests", revised[160:196], 34),
    ("final classifier", final[160:196], 34),
]:
    correct = sum(row[3] == row[4] for row in rows)
    assert correct == expected
    print(f"Table 26, {label}: {correct}/{len(rows)} operations and arguments correct.")
counts = json.loads((HERE / "routing/evidence/results.json").read_text())["scores"]
for name, score in counts.items():
    print(name, score["correct"], "of", score["n"])

print("All checks passed.")
