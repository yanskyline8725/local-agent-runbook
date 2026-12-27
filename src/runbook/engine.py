"""One DBOS workflow with conservative external-action admission and review gates."""

import json
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path

from dbos import DBOS, DBOSClient, SetWorkflowID

from . import __version__
from .control import Ledger, LimitReached, StaleReview, Stopped
from .evidence import check_demo_output, render_receipt


def database_url(root):
    return "sqlite:///" + (Path(root).resolve() / "execution.sqlite").as_posix()


def emit(root, event, **values):
    entry = {"event": event, **values}
    with (Path(root) / "events.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
    print(json.dumps(entry, ensure_ascii=False), flush=True)


@contextmanager
def owner_lock(root):
    path = Path(root) / "owner.lock"
    with path.open("a+b") as stream:
        stream.seek(0, 2)
        if not stream.tell():
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError("Another worker already owns this run") from error
        try:
            yield
        finally:
            stream.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def perform_phase(root, phase, ordinal, feedback):
    """D3's deterministic offline fixture; no model or semantic-alignment claim."""
    root = Path(root)
    contract = Ledger(root).validate_contract()
    if contract.get("executor", "demo") != "demo":
        raise ValueError("Live executor is not enabled in this D3 prototype")
    artifact = root / "artifacts" / f"{phase}-{ordinal}.md"
    receipt = json.loads((root / "workspace" / "receipt.json").read_text(encoding="utf-8"))
    if phase == "plan":
        text = "# 离线阶段样例\n\n" + contract.get("goal", "") + "\n\n" + render_receipt(receipt)
    elif phase == "implement":
        text = render_receipt(receipt)
        if feedback:
            text += "\n本次阶段反馈（原文保留）：\n" + feedback + "\n"
        (root / "workspace" / "report.md").write_text(text, encoding="utf-8")
    else:
        raise ValueError("Unknown fixed phase")
    artifact.write_text(text, encoding="utf-8")
    return {
        "ok": True,
        "artifact": str(artifact),
        "text": text,
        "scope": "scripted offline fixture, not AI implementation",
    }


@DBOS.step(retries_allowed=False)
def execute_phase(root, phase, ordinal, feedback):
    ledger = Ledger(root)
    try:
        reservation = ledger.reserve(phase, ordinal)
    except Stopped:
        ledger.set_view("STOPPED")
        return {"terminal": True, "state": "STOPPED"}
    except LimitReached as error:
        ledger.set_view("LIMIT_EXHAUSTED")
        emit(root, "limit.reached", reason=str(error))
        return {"terminal": True, "state": "LIMIT_EXHAUSTED"}
    if reservation["kind"] == "saved":
        return reservation["result"]
    if reservation["kind"] == "unknown":
        artifact = Path(root) / "artifacts" / f"unknown-{phase}-{ordinal}.md"
        artifact.write_text(
            "# 外部动作结果未知\n\n该动作可能已经发生，恢复不会自动重复发送。\n"
            f"阶段：{phase}，尝试：{ordinal + 1}\n"
            "允许停止；明确选择 retry 会消耗新尝试，并可能重复外部动作。\n",
            encoding="utf-8",
        )
        emit(root, "action.unknown", phase=phase, ordinal=ordinal)
        return {"ok": False, "unknown": True, "artifact": str(artifact)}
    try:
        result = perform_phase(root, phase, ordinal, feedback)
    except Exception as error:  # noqa: BLE001 -- unknown external outcomes must fail closed.
        # Do not mark an arbitrary external exception as a completed, safely repeatable action.
        artifact = Path(root) / "artifacts" / f"interrupted-{phase}-{ordinal}.md"
        artifact.write_text(f"# 动作未确认\n\n错误类别：{type(error).__name__}\n", encoding="utf-8")
        return {"ok": False, "unknown": True, "artifact": str(artifact)}
    ledger.finish(phase, ordinal, result)
    emit(root, "phase.completed", phase=phase, ordinal=ordinal, artifact=result["artifact"])
    return result


@DBOS.step()
def open_review(root, gate_id, kind, artifact, checks):
    ledger = Ledger(root)
    if ledger.snapshot()["stop_requested"]:
        return None
    gate = ledger.open_gate(gate_id, kind, artifact, checks)
    emit(root, "review.opened", gate=gate)
    return gate


@DBOS.step()
def consume_decision(root, gate, decision):
    ledger = Ledger(root)
    if decision.get("action") == "stop" or ledger.snapshot()["stop_requested"]:
        ledger.stop()
        ledger.complete("STOPPED")
        return {**decision, "action": "stop"}
    if decision.get("gate_id") != gate["id"] or decision.get("digest") != gate["digest"]:
        raise StaleReview("Received decision does not belong to this review")
    ledger.validate_contract()
    current = ledger.snapshot()["gate"]
    if not current or current["id"] != gate["id"]:
        raise StaleReview("Current gate does not match durable decision")
    from .control import file_digest, workspace_digest

    if (
        file_digest(gate["artifact"]) != gate["digest"]
        or workspace_digest(Path(root) / "workspace") != gate["workspace_digest"]
    ):
        raise StaleReview("Review evidence changed before work could continue")
    # Keep the evidence until the next dispatch commits admission. Clearing it here
    # would break replay if killed after this commit but before the DBOS checkpoint.
    ledger.set_view("RUNNING", keep_gate=True)
    return decision


def wait_for_review(root, gate_id, kind, artifact, checks):
    gate = open_review(root, gate_id, kind, artifact, checks)
    if gate is None:
        return {"action": "stop"}
    while True:
        decision = DBOS.recv(topic="review", timeout_seconds=3600)
        if decision is not None:
            return consume_decision(root, gate, decision)


@DBOS.step()
def verify(root):
    result = check_demo_output(root)
    artifact = Path(root) / "artifacts" / "verification.json"
    artifact.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    emit(root, "verification.completed", **result)
    return result


@DBOS.step()
def finish_run(root, state):
    state = Ledger(root).complete(state)
    emit(root, "run.finished", state=state)
    return {"state": state}


@DBOS.workflow()
def pipeline(root):
    feedback = ""
    for phase in ("plan", "implement"):
        ordinal = 0
        while True:
            result = execute_phase(root, phase, ordinal, feedback)
            if result.get("terminal"):
                return result
            if result.get("unknown"):
                kind = "unknown"
                checks = {"ok": False, "scope": "external result unknown"}
            elif not result.get("ok"):
                kind = "failure"
                checks = {"ok": False}
            elif phase == "plan":
                kind = "review"
                checks = {"ok": True}
            else:
                kind = "acceptance"
                checks = verify(root)
            decision = wait_for_review(root, f"{phase}:{ordinal}", kind, result["artifact"], checks)
            action = decision["action"]
            if action == "stop":
                return finish_run(root, "STOPPED")
            if action == "accept":
                return finish_run(root, "ACCEPTED")
            if action == "approve":
                break
            feedback = decision.get("feedback", "")
            ordinal += 1
    raise RuntimeError("Workflow ended without an explicit acceptance decision")


def deliver_pending(root):
    ledger = Ledger(root)
    client = DBOSClient(system_database_url=database_url(root), application_name="local-runbook")
    try:
        for payload in ledger.pending_decisions():
            client.send(Path(root).name, payload, topic="review", idempotency_key=payload["id"])
            ledger.mark_delivered(payload["id"])
    finally:
        client.destroy()


def submit_decision(root, action, feedback="", decision_id=None, expected_digest=None):
    ledger = Ledger(root)
    payload = ledger.decide(action, feedback, decision_id or uuid.uuid4().hex, expected_digest)
    if action == "stop":
        ledger.stop()
    deliver_pending(root)
    return payload


def run(root):
    root = Path(root).resolve()
    ledger = Ledger(root)
    contract = ledger.validate_contract()
    if contract.get("application_version", __version__) != __version__:
        raise ValueError("Application version changed; recovery requires the original version")
    (root / "artifacts").mkdir(exist_ok=True)
    with owner_lock(root):
        DBOS(
            config={
                "name": "local-runbook",
                "system_database_url": database_url(root),
                "executor_id": "local-single-owner",
                "application_version": __version__,
                "enable_otlp": False,
                "log_level": "ERROR",
            }
        )
        try:
            DBOS.launch()
            workflow_id = root.name
            if DBOS.get_workflow_status(workflow_id) is None:
                with SetWorkflowID(workflow_id):
                    handle = DBOS.start_workflow(pipeline, str(root))
            else:
                handle = DBOS.retrieve_workflow(workflow_id)
            deliver_pending(root)
            return handle.get_result()
        finally:
            DBOS.destroy(workflow_completion_timeout_sec=2)
