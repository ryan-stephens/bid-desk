from fastapi.testclient import TestClient

from biddesk.api import app

client = TestClient(app)


def test_anonymous_gets_replay_not_live():
    assert client.get("/api/config").json()["live_allowed"] is False
    assert client.post("/api/live/ITB-1001").status_code == 401


def test_spoofed_user_not_on_allow_list_is_refused():
    r = client.post("/api/live/ITB-1001", headers={"x-ms-client-principal-name": "someone@example.com"})
    assert r.status_code == 403


def test_replay_serves_every_invitation():
    for inv in client.get("/api/invitations").json():
        run = client.get(f"/api/replay/{inv['id']}").json()
        assert run["itb_id"] == inv["id"] and run["decision"]["recommendation"] in {"BID", "REVIEW", "NO_BID"}


def test_unknown_invitation_404():
    assert client.get("/api/replay/ITB-9999").status_code == 404
    assert client.get("/api/invitations/..%2Fsecrets").status_code == 404
