"""CLI for the D3 recovery prototype. No model calls in demo mode."""

import argparse
import json
import signal
import sys
import time
import uuid
from pathlib import Path

from . import __version__
from .control import Ledger, file_digest
from .evidence import render_run_report


def output(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def create_run(task_path, data_dir):
    task_path = Path(task_path).resolve()
    task = json.loads(task_path.read_text(encoding="utf-8"))
    if not isinstance(task, dict) or task.get("executor") != "demo":
        raise ValueError("This D3 prototype requires an explicitly declared demo executor")
    source = (task_path.parent / task.get("workspace", "project")).resolve()
    receipt = source / "receipt.json"
    if receipt.is_symlink() or not isinstance(
        json.loads(receipt.read_text(encoding="utf-8")), dict
    ):
        raise ValueError("The offline fixture requires an ordinary JSON object file")
    root = Path(data_dir).resolve() / uuid.uuid4().hex
    root.mkdir(parents=True, exist_ok=False)
    workspace = root / "workspace"
    workspace.mkdir()
    (workspace / "receipt.json").write_bytes(receipt.read_bytes())
    Ledger.create(
        root,
        {
            **task,
            "source_task": str(task_path),
            "source_task_sha": file_digest(task_path),
            "application_version": __version__,
        },
    )
    return root


def root_for(value, data_dir):
    path = Path(value)
    return path.resolve() if path.is_absolute() else (Path(data_dir) / path).resolve()


def worker_active(root):
    if not (Path(root) / "owner.lock").exists():
        return False
    from .engine import owner_lock

    try:
        with owner_lock(root):
            return False
    except RuntimeError:
        return True


def request_stop(root):
    ledger = Ledger(root)
    ledger.stop()
    if (Path(root) / "execution.sqlite").exists():
        from dbos import DBOSClient

        from .engine import database_url

        client = DBOSClient(
            system_database_url=database_url(root), application_name="local-runbook"
        )
        try:
            client.send(
                Path(root).name,
                {"action": "stop"},
                topic="review",
                idempotency_key="stop-" + Path(root).name,
            )
        finally:
            client.destroy()
    return ledger.snapshot()


def parser():
    command = argparse.ArgumentParser(description="Local execution ledger — D3 offline prototype")
    subcommands = command.add_subparsers(dest="command", required=True)
    start = subcommands.add_parser(
        "run", help="Start a fixed offline recovery fixture in foreground"
    )
    start.add_argument("--task", required=True)
    start.add_argument("--data-dir", default=".runbook")
    for name in ("resume", "status", "stop", "report"):
        sub = subcommands.add_parser(name)
        sub.add_argument("run_id", help="Run id under --data-dir, or an absolute run directory")
        sub.add_argument("--data-dir", default=".runbook")
        if name == "resume":
            sub.add_argument("--decision", choices=["approve", "revise", "accept", "retry", "stop"])
            sub.add_argument("--feedback", default="")
            sub.add_argument("--decision-id")
            sub.add_argument("--expected-digest")
        if name == "status":
            sub.add_argument("--watch", action="store_true")
        if name == "report":
            sub.add_argument("--format", choices=["markdown", "json"], default="markdown")
    return command


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parser().parse_args()
    try:
        if args.command == "run":
            root = create_run(args.task, args.data_dir)
            output(
                {
                    "event": "run.created",
                    "run_id": root.name,
                    "run_dir": str(root),
                    "executor": "demo",
                    "model_requested": False,
                }
            )
        else:
            root = root_for(args.run_id, args.data_dir)
        ledger = Ledger(root)
        if args.command == "report":
            snapshot = ledger.snapshot()
            if args.format == "json":
                output(snapshot)
            else:
                print(render_run_report(snapshot))
            return 0
        if args.command == "status":
            previous = None
            while True:
                snapshot = {**ledger.snapshot(), "worker_active": worker_active(root)}
                encoded = json.dumps(snapshot, ensure_ascii=False)
                if encoded != previous:
                    print(encoded, flush=True)
                    previous = encoded
                if not args.watch:
                    return 0
                time.sleep(1)
        if args.command == "stop":
            output(request_stop(root))
            return 0
        from .engine import run, submit_decision

        if args.command == "resume" and args.decision:
            payload = submit_decision(
                root, args.decision, args.feedback, args.decision_id, args.expected_digest
            )
            output({"event": "decision.queued", **payload})
            if worker_active(root):
                return 0
        signal.signal(signal.SIGINT, lambda *_: request_stop(root))
        result = run(root)
        output(result)
        return 0
    except KeyboardInterrupt:
        return 0  # Exiting status --watch is intentionally not stopping execution.
    except (ValueError, OSError, RuntimeError) as error:
        output({"error": type(error).__name__, "message": str(error)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
