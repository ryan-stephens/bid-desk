"""HTTP API and static UI.

Anonymous visitors get replay mode: recorded real runs, $0, no model calls, no database writes.
Live mode needs a Microsoft Entra sign-in (Container Apps built-in auth, "Easy Auth") AND the
signed-in name on the LIVE_USERS allow-list, plus a per-user daily cap.
"""
import asyncio
import json
import logging
from collections import defaultdict
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import approvals, invitations, telemetry
from .config import DATA, settings

logging.basicConfig(level=logging.INFO)
for noisy in ("azure", "azure.monitor", "azure.core.pipeline.policies.http_logging_policy", "httpx"):
    logging.getLogger(noisy).setLevel(logging.WARNING)
telemetry.setup()

app = FastAPI(title="Bid Desk", docs_url=None, redoc_url=None)
STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")

LIVE_DAILY_LIMIT = 15
_runs: dict = {}            # run_id -> pipeline.Run (single replica; fine for a demo, see INTERVIEW_NOTES)
_tasks: dict = {}           # run_id -> asyncio.Task
_errors: dict = {}
_daily: dict = defaultdict(int)


def _user(request: Request) -> str | None:
    # Set by the Container Apps auth middleware, which strips any client-supplied X-MS-* headers.
    return request.headers.get("x-ms-client-principal-name")


def _require_live(request: Request) -> str:
    user = _user(request)
    if not user:
        raise HTTPException(401, "Sign in to use live mode.")
    if user.lower() not in settings.live_users:
        raise HTTPException(403, "This account is not on the live-mode allow-list. Replay mode is available.")
    return user


def _itb(itb_id: str) -> str:
    if itb_id not in {m["id"] for m in invitations.list_all()}:
        raise HTTPException(404, "unknown invitation")
    return itb_id


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/api/config")
def config(request: Request):
    user = _user(request)
    return {"user": user, "live_allowed": bool(user and user.lower() in settings.live_users),
            "model": settings.chat_model, "live_daily_limit": LIVE_DAILY_LIMIT, "agent_backend": settings.agent_backend}


@app.get("/api/invitations")
def list_invitations():
    return invitations.list_all()


@app.get("/api/invitations/{itb_id}")
def get_invitation(itb_id: str):
    _itb(itb_id)
    return {"meta": invitations.meta(itb_id), "body": invitations.body(itb_id)}


@app.get("/api/replay/{itb_id}")
def replay(itb_id: str):
    path = DATA / "runs" / f"{_itb(itb_id)}.json"
    if not path.exists():
        raise HTTPException(404, "no recording for this invitation")
    return JSONResponse(json.loads(path.read_text(encoding="utf-8")))


@app.post("/api/live/{itb_id}")
async def start_live(itb_id: str, request: Request):
    user = _require_live(request)
    key = (user.lower(), date.today().isoformat())
    if _daily[key] >= LIVE_DAILY_LIMIT:
        raise HTTPException(429, f"Daily live-run limit ({LIVE_DAILY_LIMIT}) reached.")
    _daily[key] += 1
    from .pipeline import new_run  # imported lazily so replay-only instances never touch Azure SDKs

    run = new_run(_itb(itb_id), user=user)  # BIDDESK_AGENT_BACKEND picks framework or foundry
    _runs[run.id] = run

    async def go():
        try:
            await run.start()
        except Exception as e:  # surfaced to the UI; the trace has the details
            logging.exception("live run failed")
            _errors[run.id] = f"{type(e).__name__}: {e}"

    _tasks[run.id] = asyncio.create_task(go())
    return {"run_id": run.id}


@app.get("/api/live/runs/{run_id}")
def live_status(run_id: str, request: Request):
    user = _require_live(request)
    run = _runs.get(run_id)
    if not run:
        row = _stored(run_id)
        if not row or row["requested_by"] != user:
            raise HTTPException(404, "unknown run")
        return approvals.snapshot(row)  # the app restarted since; the proposal was kept in SQL
    task = _tasks.get(run_id)
    return run.snapshot() | {"done": bool(task and task.done()), "error": _errors.get(run_id)}


class Approval(BaseModel):
    approve: bool


@app.post("/api/live/runs/{run_id}/approval")
async def approve(run_id: str, body: Approval, request: Request):
    user = _require_live(request)
    run = _runs.get(run_id)
    try:
        if run:
            if run.ctx.user != user:
                raise HTTPException(403, "only the user who started the run can approve it")
            return await run.resolve(body.approve)
        row = _stored(run_id)
        if not row:
            raise HTTPException(404, "unknown run")
        if row["requested_by"] != user:
            raise HTTPException(403, "only the user who started the run can approve it")
        # Run lost from memory (restart, new revision, scale to zero): code validates and writes.
        return await asyncio.to_thread(approvals.resolve_restored, row, body.approve)
    except approvals.AlreadyResolved:
        raise HTTPException(409, "this run was already approved or rejected")
    except approvals.Expired:
        raise HTTPException(410, "this proposal is too old to approve: start a new run")


def _stored(run_id: str) -> dict | None:
    if not settings.persist_approvals:
        return None
    return approvals.load(run_id)


@app.get("/api/calendar")
def calendar(request: Request):
    _require_live(request)
    from . import db

    return db.query("SELECT TOP 10 id, itb_id, due_date, estimator, markup_pct, notes, approved_by, created_at "
                    "FROM dbo.bid_calendar ORDER BY id DESC")
