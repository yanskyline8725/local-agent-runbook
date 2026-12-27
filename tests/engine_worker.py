"""Controlled external actor for crash tests; never imported by production code."""

import argparse
import json
import os
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("root", type=Path)
parser.add_argument("--pause-after-effect", action="store_true")
args = parser.parse_args()

from runbook import engine


def controlled_actor(root, phase, ordinal, feedback):
    root = Path(root)
    with (root / "external-calls.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"phase": phase, "ordinal": ordinal}) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    artifacts = root / "artifacts"
    artifacts.mkdir(exist_ok=True)
    artifact = artifacts / f"{phase}-{ordinal}.md"
    artifact.write_text("# Evidence\n" + feedback, encoding="utf-8")
    if phase == "implement":
        (root / "workspace" / "report.md").write_text(
            "# Report\nexecution_complete_unverified\nses_demo\ncontrolled result\n待独立验收\nCost: unknown\n",
            encoding="utf-8",
        )
    if phase == "implement" and args.pause_after_effect:
        (root / "effect-written").write_text("yes", encoding="utf-8")
        sys.stdin.readline()
    return {"ok": True, "artifact": str(artifact), "text": artifact.read_text(encoding="utf-8")}


engine.perform_phase = controlled_actor
engine.run(args.root)
