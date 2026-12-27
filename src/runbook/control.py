"""Control facts owned by Runbook; DBOS owns workflow execution facts."""

import hashlib
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path


class StaleReview(RuntimeError):
    pass


class LimitReached(RuntimeError):
    pass


class Stopped(RuntimeError):
    pass


def file_digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def workspace_digest(root):
    digest = hashlib.sha256()
    root = Path(root)
    if not root.exists():
        return digest.hexdigest()
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part in {".git", "__pycache__", ".runbook"} for part in relative.parts):
            continue
        if path.is_symlink():
            raise StaleReview("Symlink encountered in the controlled workspace")
        if path.is_file():
            digest.update(relative.as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


class Ledger:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.database = self.root / "control.sqlite"
        if not self.database.is_file():
            raise ValueError("Not an existing Runbook run directory")

    @contextmanager
    def transaction(self):
        connection = sqlite3.connect(self.database, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    @classmethod
    def create(cls, root, contract):
        root = Path(root).resolve()
        root.mkdir(parents=True, exist_ok=True)
        database = root / "control.sqlite"
        if database.exists() or (root / "contract.json").exists():
            raise ValueError("Refusing to overwrite an existing run")
        limits = {
            "max_attempts_per_phase": 2,
            "phase_seconds": 300,
            "active_run_seconds": 1200,
            **contract.get("limits", {}),
        }
        if any(type(value) not in (int, float) or value <= 0 for value in limits.values()):
            raise ValueError("Budget values must be positive numbers")
        if type(limits["max_attempts_per_phase"]) is not int:
            raise ValueError("max_attempts_per_phase must be an integer")
        contract = {**contract, "limits": limits}
        text = json.dumps(contract, ensure_ascii=False, indent=2)
        (root / "contract.json").write_text(text, encoding="utf-8")
        with closing(sqlite3.connect(database)) as connection:
            connection.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE contracts (
                    id INTEGER PRIMARY KEY CHECK(id=1), contract_sha TEXT NOT NULL,
                    contract_json TEXT NOT NULL, view TEXT NOT NULL DEFAULT 'READY',
                    stopped INTEGER NOT NULL DEFAULT 0, gate_json TEXT
                );
                CREATE TABLE attempts (
                    phase TEXT NOT NULL, ordinal INTEGER NOT NULL, state TEXT NOT NULL,
                    result TEXT, reserved_seconds REAL NOT NULL, started REAL NOT NULL,
                    finished REAL, session_id TEXT, PRIMARY KEY(phase,ordinal)
                );
                CREATE TABLE decisions (
                    id TEXT PRIMARY KEY, gate_id TEXT NOT NULL UNIQUE,
                    payload TEXT NOT NULL, delivered INTEGER NOT NULL DEFAULT 0
                );
            """)
            connection.execute(
                "INSERT INTO contracts(id,contract_sha,contract_json) VALUES(1,?,?)",
                (file_digest(root / "contract.json"), text),
            )
            connection.commit()
        return cls(root)

    def validate_contract(self):
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM contracts WHERE id=1").fetchone()
            completed = connection.execute(
                "SELECT result FROM attempts WHERE state='COMPLETE'"
            ).fetchall()
        if file_digest(self.root / "contract.json") != row["contract_sha"]:
            raise StaleReview("Task contract changed; create a new run instead of reusing approval")
        contract = json.loads(row["contract_json"])
        if contract.get("source_task"):
            source = Path(contract["source_task"])
            if not source.is_file() or file_digest(source) != contract["source_task_sha"]:
                raise StaleReview("Original task file changed; old run cannot silently adopt it")
        if row["gate_json"]:
            gate = json.loads(row["gate_json"])
            artifact = Path(gate["artifact"])
            if not artifact.is_file() or file_digest(artifact) != gate["digest"]:
                raise StaleReview("Current review artifact changed; old decision cannot be reused")
            if workspace_digest(self.root / "workspace") != gate["workspace_digest"]:
                raise StaleReview("Reviewed workspace changed; old decision cannot be reused")
        for item in completed:
            result = json.loads(item[0])
            if result.get("artifact_sha"):
                artifact = Path(result["artifact"])
                if not artifact.is_file() or file_digest(artifact) != result["artifact_sha"]:
                    raise StaleReview(
                        "A completed artifact changed; old checkpoints need a new review"
                    )
        return contract

    def reserve(self, phase, ordinal):
        contract = self.validate_contract()
        limits = contract["limits"]
        with self.transaction() as connection:
            if connection.execute("SELECT stopped FROM contracts").fetchone()[0]:
                raise Stopped("Stop requested; refusing another external dispatch")
            previous = connection.execute(
                "SELECT * FROM attempts WHERE phase=? AND ordinal=?", (phase, ordinal)
            ).fetchone()
            if previous:
                if previous["state"] == "COMPLETE":
                    return {"kind": "saved", "result": json.loads(previous["result"])}
                connection.execute(
                    "UPDATE attempts SET state='UNKNOWN' WHERE phase=? AND ordinal=?",
                    (phase, ordinal),
                )
                connection.execute("UPDATE contracts SET view='UNKNOWN' WHERE id=1")
                return {"kind": "unknown", "session_id": previous["session_id"]}
            count = connection.execute(
                "SELECT COUNT(*) FROM attempts WHERE phase=?", (phase,)
            ).fetchone()[0]
            reserved = connection.execute(
                "SELECT COALESCE(SUM(reserved_seconds),0) FROM attempts"
            ).fetchone()[0]
            if count >= limits["max_attempts_per_phase"]:
                raise LimitReached("Total attempt limit reached; resume does not reset it")
            if reserved + limits["phase_seconds"] > limits["active_run_seconds"]:
                raise LimitReached("Conservative reserved-time budget exhausted")
            connection.execute(
                "INSERT INTO attempts VALUES(?,?,'PENDING',NULL,?,?,NULL,NULL)",
                (phase, ordinal, limits["phase_seconds"], time.time()),
            )
            connection.execute("UPDATE contracts SET view='RUNNING',gate_json=NULL WHERE id=1")
        return {"kind": "new"}

    def finish(self, phase, ordinal, result):
        if result.get("artifact"):
            artifact = Path(result["artifact"]).resolve()
            if not artifact.is_relative_to(self.root) or not artifact.is_file():
                raise ValueError("Completed artifact must exist inside the run directory")
            result = {**result, "artifact_sha": file_digest(artifact)}
        encoded = json.dumps(result, ensure_ascii=False)
        with self.transaction() as connection:
            changed = connection.execute(
                "UPDATE attempts SET state='COMPLETE',result=?,finished=? WHERE phase=? AND ordinal=?",
                (encoded, time.time(), phase, ordinal),
            ).rowcount
            if changed != 1:
                raise ValueError("Cannot complete an unreserved action")

    def attach_session(self, phase, ordinal, session_id):
        with self.transaction() as connection:
            connection.execute(
                "UPDATE attempts SET session_id=? WHERE phase=? AND ordinal=?",
                (session_id, phase, ordinal),
            )

    def set_view(self, view, *, keep_gate=False):
        with self.transaction() as connection:
            if keep_gate:
                connection.execute("UPDATE contracts SET view=? WHERE id=1", (view,))
            else:
                connection.execute("UPDATE contracts SET view=?,gate_json=NULL WHERE id=1", (view,))

    def complete(self, requested_state):
        current = self.snapshot()
        terminals = {"ACCEPTED", "STOPPED", "LIMIT_EXHAUSTED"}
        if current["state"] in terminals:
            return current["state"]
        if requested_state == "ACCEPTED" and not current["stop_requested"]:
            self.validate_contract()
        with self.transaction() as connection:
            row = connection.execute("SELECT stopped,view FROM contracts WHERE id=1").fetchone()
            if row["view"] in terminals:
                return row["view"]
            state = "STOPPED" if row["stopped"] else requested_state
            connection.execute("UPDATE contracts SET view=?,gate_json=NULL WHERE id=1", (state,))
        return state

    def stop(self):
        with self.transaction() as connection:
            connection.execute("""UPDATE contracts SET stopped=1,
                view=CASE WHEN view IN ('ACCEPTED','STOPPED','LIMIT_EXHAUSTED')
                THEN view ELSE 'STOP_REQUESTED' END WHERE id=1""")

    def open_gate(self, gate_id, kind, artifact, checks):
        artifact = Path(artifact).resolve()
        if not artifact.is_relative_to(self.root) or not artifact.is_file():
            raise ValueError("A review must reference an existing artifact inside the run")
        gate = {
            "id": gate_id,
            "kind": kind,
            "artifact": str(artifact),
            "digest": file_digest(artifact),
            "workspace_digest": workspace_digest(self.root / "workspace"),
            "checks": checks,
        }
        with self.transaction() as connection:
            connection.execute(
                "UPDATE contracts SET view=?,gate_json=? WHERE id=1",
                (
                    "UNKNOWN" if kind == "unknown" else "WAITING_REVIEW",
                    json.dumps(gate, ensure_ascii=False),
                ),
            )
        return gate

    def decide(self, action, feedback, decision_id, expected_digest=None):
        self.validate_contract()
        allowed = {
            "review": {"approve", "revise", "stop"},
            "acceptance": {"accept", "revise", "stop"},
            "unknown": {"retry", "stop"},
            "failure": {"retry", "stop"},
        }
        with self.transaction() as connection:
            old = connection.execute(
                "SELECT payload FROM decisions WHERE id=?", (decision_id,)
            ).fetchone()
            if old:
                payload = json.loads(old["payload"])
                if payload["action"] != action or payload["feedback"] != feedback:
                    raise StaleReview("Decision id already used for different feedback")
                return payload
            row = connection.execute("SELECT * FROM contracts WHERE id=1").fetchone()
            gate = json.loads(row["gate_json"]) if row["gate_json"] else None
            if not gate or action not in allowed.get(gate["kind"], set()):
                raise StaleReview("Action does not match the current review gate")
            if expected_digest is not None and expected_digest != gate["digest"]:
                raise StaleReview("Decision refers to a different artifact")
            if file_digest(gate["artifact"]) != gate["digest"]:
                raise StaleReview("Artifact changed after the review gate opened")
            if workspace_digest(self.root / "workspace") != gate["workspace_digest"]:
                raise StaleReview("Workspace changed after the review gate opened")
            if action == "accept" and not gate["checks"].get("ok"):
                raise StaleReview("Failed independent checks cannot be accepted")
            if action == "revise" and not feedback.strip():
                raise StaleReview("Revision requires explicit feedback")
            payload = {
                "id": decision_id,
                "gate_id": gate["id"],
                "digest": gate["digest"],
                "action": action,
                "feedback": feedback,
            }
            try:
                connection.execute(
                    "INSERT INTO decisions(id,gate_id,payload) VALUES(?,?,?)",
                    (decision_id, gate["id"], json.dumps(payload, ensure_ascii=False)),
                )
            except sqlite3.IntegrityError as error:
                raise StaleReview("This gate already has a decision") from error
            connection.execute("UPDATE contracts SET view='DECISION_PENDING' WHERE id=1")
        return payload

    def pending_decisions(self):
        with self.transaction() as connection:
            rows = connection.execute(
                "SELECT payload FROM decisions WHERE delivered=0 ORDER BY rowid"
            ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def mark_delivered(self, decision_id):
        with self.transaction() as connection:
            connection.execute("UPDATE decisions SET delivered=1 WHERE id=?", (decision_id,))

    def snapshot(self):
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM contracts WHERE id=1").fetchone()
            attempts = [
                dict(item) for item in connection.execute("SELECT * FROM attempts ORDER BY started")
            ]
            decisions = [
                json.loads(item[0])
                for item in connection.execute("SELECT payload FROM decisions ORDER BY rowid")
            ]
        for attempt in attempts:
            if attempt["result"]:
                attempt["result"] = json.loads(attempt["result"])
        return {
            "run_id": self.root.name,
            "run_dir": str(self.root),
            "state": row["view"],
            "stop_requested": bool(row["stopped"]),
            "contract": json.loads(row["contract_json"]),
            "gate": json.loads(row["gate_json"]) if row["gate_json"] else None,
            "attempts": attempts,
            "decisions": decisions,
            "token_usage": None,
            "cost": None,
            "accepted": row["view"] == "ACCEPTED",
        }
