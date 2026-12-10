"""Pending approvals survive a restart, and exactly one decision wins. Offline: an in-memory fake of
dbo.pending_approval that applies the same conditional UPDATE the real table does."""
import dataclasses
import json
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from biddesk import api, approvals, tools


class FakeTable:
    def __init__(self):
        self.rows: dict[str, dict] = {}

    def execute(self, sql: str, *p) -> int:
        if sql.startswith("INSERT INTO dbo.pending_approval"):
            run_id, itb_id, user, backend, proposed, snap = p
            assert run_id not in self.rows, "primary key"
            self.rows[run_id] = {"run_id": run_id, "itb_id": itb_id, "requested_by": user, "backend": backend,
                                 "proposed_json": proposed, "snapshot_json": snap, "resolved_at": None,
                                 "approved": None, "resolved_by": None, "result_json": None, "age_minutes": 0}
            return 1
        if "SET resolved_at" in sql:
            approved, resolved_by, run_id, user, approving, ttl_minutes = p
            r = self.rows.get(run_id)
            if not r or r["requested_by"] != user or r["resolved_at"] is not None:
                return 0
            if approving and r["age_minutes"] >= ttl_minutes:
                return 0
            r |= {"resolved_at": "now", "approved": approved, "resolved_by": resolved_by}
            return 1
        if "SET result_json" in sql:
            result, run_id = p
            self.rows[run_id]["result_json"] = result
            return 1
        raise AssertionError(sql)

    def query(self, sql: str, *p) -> list[dict]:
        r = self.rows.get(p[0])
        return [dict(r)] if r else []


ARGS = {"itb_id": "ITB-1001", "due_date": "2027-03-01", "estimator": "IA desk", "markup_pct": 12.0, "notes": "n"}
RECORD = {"run_id": "run-abc", "itb_id": "ITB-1001", "events": [{"type": "tool", "name": "get_invitation"}],
          "proposal": {"requested": [{"tool": "add_to_bid_calendar", "arguments": ARGS}]}}
USER = "estimator@example.com"


@pytest.fixture
def table(monkeypatch):
    t = FakeTable()
    monkeypatch.setattr(approvals, "_db", lambda: t)
    return t


@pytest.fixture
def fake_write(monkeypatch):
    """Stand-in for add_to_bid_calendar: records what our code would write (validation lives in the real one)."""
    written = []

    def func(**args):
        ctx = tools.current.get()
        written.append(args)
        ctx.writes.append(args | {"approved_by": ctx.user})
        ctx.events.append({"type": "tool", "name": "add_to_bid_calendar", "args": args, "status": "ok",
                           "result": {"written": True}})
        return json.dumps({"written": True})

    monkeypatch.setattr(tools, "WRITE_TOOLS", [NS(name="add_to_bid_calendar", func=func)])
    return written


def test_a_saved_proposal_reads_back_as_awaiting_approval(table):
    assert approvals.save(RECORD, USER, "foundry")
    snap = approvals.snapshot(approvals.load("run-abc"))
    assert snap["awaiting_approval"] and snap["restored"] and snap["done"]
    assert snap["proposal"]["requested"][0]["arguments"] == ARGS


def test_only_one_decision_wins(table):
    approvals.save(RECORD, USER, "framework")
    approvals.claim("run-abc", USER, True)
    with pytest.raises(approvals.AlreadyResolved):
        approvals.claim("run-abc", USER, False)  # second click, other replica, retry


def test_another_user_cannot_claim(table):
    approvals.save(RECORD, USER, "framework")
    with pytest.raises(approvals.AlreadyResolved):
        approvals.claim("run-abc", "someone-else@example.com", True)


def test_save_failure_is_logged_not_raised(monkeypatch):
    def boom():
        raise RuntimeError("sql down")
    monkeypatch.setattr(approvals, "_db", lambda: NS(execute=lambda *a: boom()))
    assert approvals.save(RECORD, USER, "framework") is False


def test_restored_approval_writes_through_our_code(table, fake_write):
    approvals.save(RECORD, USER, "foundry")
    snap = approvals.resolve_restored(approvals.load("run-abc"), approve=True)
    assert fake_write == [ARGS]
    assert snap["awaiting_approval"] is False
    assert snap["proposal"]["approved"] is True and snap["proposal"]["approved_by"] == USER
    assert snap["proposal"]["writes"][0]["approved_by"] == USER
    assert snap["events"][-1]["name"] == "add_to_bid_calendar"


def test_restored_rejection_writes_nothing(table, fake_write):
    approvals.save(RECORD, USER, "foundry")
    snap = approvals.resolve_restored(approvals.load("run-abc"), approve=False)
    assert fake_write == []
    assert snap["proposal"]["approved"] is False and snap["events"][-1]["status"] == "rejected"


@pytest.fixture
def live_api(monkeypatch, table):
    monkeypatch.setattr(api, "settings", dataclasses.replace(api.settings, persist_approvals=True, live_users=(USER,)))
    return TestClient(api.app)


def test_api_serves_and_resolves_a_run_lost_from_memory(live_api, fake_write):
    approvals.save(RECORD, USER, "framework")  # as if proposed before a restart: not in api._runs
    h = {"x-ms-client-principal-name": USER}
    status = live_api.get("/api/live/runs/run-abc", headers=h).json()
    assert status["awaiting_approval"] and status["restored"]

    r = live_api.post("/api/live/runs/run-abc/approval", json={"approve": True}, headers=h)
    assert r.status_code == 200 and fake_write == [ARGS]

    again = live_api.post("/api/live/runs/run-abc/approval", json={"approve": True}, headers=h)
    assert again.status_code == 409 and len(fake_write) == 1  # no double write


def test_api_hides_another_users_stored_run(live_api, monkeypatch):
    approvals.save(RECORD, "owner@example.com", "framework")
    monkeypatch.setattr(api, "settings", dataclasses.replace(api.settings, live_users=(USER, "owner@example.com")))
    h = {"x-ms-client-principal-name": USER}
    assert live_api.get("/api/live/runs/run-abc", headers=h).status_code == 404
    assert live_api.post("/api/live/runs/run-abc/approval", json={"approve": True}, headers=h).status_code == 403


def test_a_stale_proposal_cannot_be_approved_but_can_be_rejected(table, fake_write):
    approvals.save(RECORD, USER, "foundry")
    table.rows["run-abc"]["age_minutes"] = 73 * 60  # default limit is 72 hours
    snap = approvals.snapshot(approvals.load("run-abc"))
    assert snap["expired"] and not snap["awaiting_approval"]
    with pytest.raises(approvals.Expired):
        approvals.resolve_restored(approvals.load("run-abc"), approve=True)
    assert fake_write == [] and table.rows["run-abc"]["resolved_at"] is None
    snap = approvals.resolve_restored(approvals.load("run-abc"), approve=False)  # closing it out still works
    assert snap["proposal"]["approved"] is False and fake_write == []


def test_a_fresh_proposal_is_not_expired(table):
    approvals.save(RECORD, USER, "foundry")
    table.rows["run-abc"]["age_minutes"] = 71 * 60
    assert approvals.snapshot(approvals.load("run-abc"))["awaiting_approval"]


def test_api_refuses_to_approve_a_stale_proposal_with_410(live_api, table, fake_write):
    approvals.save(RECORD, USER, "framework")
    table.rows["run-abc"]["age_minutes"] = 100 * 60
    h = {"x-ms-client-principal-name": USER}
    r = live_api.post("/api/live/runs/run-abc/approval", json={"approve": True}, headers=h)
    assert r.status_code == 410 and fake_write == []
