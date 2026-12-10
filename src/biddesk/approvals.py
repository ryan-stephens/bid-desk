"""Pending approvals that survive a restart.

A live run that proposes a calendar write used to wait only in process memory, so a new revision,
a scale-to-zero or a crash lost it ("unknown run"). Now the proposal is stored in Azure SQL
(dbo.pending_approval) when it is made, and the human's decision is *claimed* with one conditional
UPDATE ... WHERE resolved_at IS NULL. Exactly one request can win that claim, so two replicas, a
double-click or a retry after a timeout can't write the calendar twice.

If the run is still in memory, Run.resolve claims and then continues as before (the agent gets the
result). If it isn't, resolve_restored claims, then our code validates and writes (an approval is
never input validation), and the agent follow-up is skipped: it was always best-effort, and the
decision and the write are what must not be lost.
"""
from __future__ import annotations

import json
import logging


log = logging.getLogger(__name__)


def _db():
    """Imported on use: api.py imports this module, and replay-only instances shouldn't load the SQL driver."""
    from . import db
    return db


class AlreadyResolved(Exception):
    """Someone (another replica, an earlier click) already decided this run."""


class Expired(Exception):
    """The proposal is older than settings.approval_ttl_hours and can no longer be approved."""


def _ttl_minutes() -> int:
    from .config import settings
    return int(settings.approval_ttl_hours * 60)


def save(record: dict, user: str, backend: str) -> bool:
    """Store a proposal awaiting approval. Returns False (and logs) if it couldn't be stored, in which
    case the run still works from memory, as before, but won't survive a restart."""
    try:
        _db().execute(
            "INSERT INTO dbo.pending_approval (run_id, itb_id, requested_by, backend, proposed_json, snapshot_json) "
            "VALUES (?,?,?,?,?,?)",
            record["run_id"], record["itb_id"], user, backend,
            json.dumps(record["proposal"]["requested"]), json.dumps(record, default=str))
        return True
    except Exception as e:  # persistence must not take down a run that otherwise worked
        log.error("could not persist pending approval for %s: %s", record.get("run_id"), e)
        return False


def claim(run_id: str, user: str, approve: bool) -> None:
    """Atomically mark the run decided by `user`. Raises AlreadyResolved if it was decided before, or
    Expired if this is an approval and the proposal is past its time limit. The age check is in the
    same UPDATE, against the database clock, so it can't race and app-server clocks don't matter."""
    n = _db().execute(
        "UPDATE dbo.pending_approval SET resolved_at = SYSUTCDATETIME(), approved = ?, resolved_by = ? "
        "WHERE run_id = ? AND requested_by = ? AND resolved_at IS NULL "
        "AND (? = 0 OR created_at > DATEADD(minute, -?, SYSUTCDATETIME()))",
        1 if approve else 0, user, run_id, user, 1 if approve else 0, _ttl_minutes())
    if n != 1:
        row = load(run_id)
        if (approve and row and row["requested_by"] == user and row["resolved_at"] is None
                and (row.get("age_minutes") or 0) >= _ttl_minutes()):
            raise Expired(run_id)
        raise AlreadyResolved(run_id)


def record_result(run_id: str, result: dict) -> None:
    try:
        _db().execute("UPDATE dbo.pending_approval SET result_json = ? WHERE run_id = ?",
                   json.dumps(result, default=str), run_id)
    except Exception as e:
        log.error("could not record the approval result for %s: %s", run_id, e)


def load(run_id: str) -> dict | None:
    rows = _db().query("SELECT run_id, itb_id, requested_by, backend, proposed_json, snapshot_json, "
                    "resolved_at, approved, resolved_by, result_json, "
                    "DATEDIFF(minute, created_at, SYSUTCDATETIME()) AS age_minutes "
                    "FROM dbo.pending_approval WHERE run_id = ?", run_id)
    return rows[0] if rows else None


def snapshot(row: dict) -> dict:
    """What /api/live/runs/{id} returns for a run that is no longer in memory."""
    snap = json.loads(row["snapshot_json"])
    if row["resolved_at"] is not None:
        result = json.loads(row["result_json"]) if row["result_json"] else {}
        snap["events"] = snap.get("events", []) + result.get("events", [])
        snap["proposal"] = snap.get("proposal", {}) | {
            "approved": bool(row["approved"]), "approved_by": row["resolved_by"],
            "writes": result.get("writes", []), "final_text": result.get("final_text", "")}
    pending = row["resolved_at"] is None
    expired = pending and (row.get("age_minutes") or 0) >= _ttl_minutes()
    return snap | {"awaiting_approval": pending and not expired, "expired": expired,
                   "restored": True, "done": True, "error": None}


def resolve_restored(row: dict, approve: bool) -> dict:
    """Decide a run that was lost from memory. Our code validates and writes; no model call."""
    from . import tools  # imported lazily: tools pulls in the agent framework

    claim(row["run_id"], row["requested_by"], approve)
    ctx = tools.RunContext(run_id=row["run_id"], itb_id=row["itb_id"], user=row["requested_by"])
    token = tools.current.set(ctx)
    try:
        for req in json.loads(row["proposed_json"]):
            write = {t.name: t for t in tools.WRITE_TOOLS}.get(req["tool"])
            if write is None:
                continue
            if approve:
                write.func(**req["arguments"])  # validates, then inserts; result lands in ctx.events
            else:
                ctx.events.append({"type": "tool", "name": req["tool"], "args": req["arguments"], "status": "rejected",
                                   "ms": 0, "result": {"written": False, "rejected_by": f"human reviewer {ctx.user}"}})
    finally:
        tools.current.reset(token)
    result = {"writes": ctx.writes, "events": ctx.events,
              "final_text": "(decided after the run was restored from storage; agent follow-up skipped)"}
    record_result(row["run_id"], result)
    return snapshot(load(row["run_id"]))
