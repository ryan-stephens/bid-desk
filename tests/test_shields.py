import dataclasses
import json
import urllib.error

from biddesk import rules, shields
from biddesk.config import settings
from biddesk.schema import Assessment


class _Tok:
    token = "t"


class _Cred:
    def get_token(self, *_):
        return _Tok()


def _setup(monkeypatch, fn):
    monkeypatch.setattr(shields, "settings", dataclasses.replace(settings, content_safety_endpoint="https://x.cognitiveservices.azure.com/"))
    monkeypatch.setattr(shields, "credential", lambda: _Cred())
    monkeypatch.setattr(shields, "_call", fn)


def test_not_configured_is_unchecked(monkeypatch):
    monkeypatch.setattr(shields, "settings", dataclasses.replace(settings, content_safety_endpoint="", openai_endpoint=""))
    assert shields.screen_document("x") == {"checked": False, "attack_detected": None, "error": None}


def test_detected_in_any_chunk(monkeypatch):
    calls = []
    def fake(url, token, docs):
        calls.append(len(docs))
        return [False] * (len(docs) - 1) + ["evil" in docs[-1]]
    _setup(monkeypatch, fake)
    text = "a" * (shields.CHUNK * 6) + "evil"  # 7 chunks -> two calls (5 + 2)
    r = shields.screen_document(text)
    assert r == {"checked": True, "attack_detected": True, "error": None} and calls == [5, 2]


def test_outage_never_raises(monkeypatch):
    def boom(*_):
        raise urllib.error.HTTPError("u", 403, "forbidden", {}, None)
    _setup(monkeypatch, boom)
    assert shields.screen_document("x") == {"checked": False, "attack_detected": None, "error": "HTTP 403"}


def _decide(shield):
    run = json.load(open("data/runs/ITB-1001.json", encoding="utf-8"))
    facts = dict(run["facts"])
    if shield is not None:
        facts["prompt_shield"] = shield
    return rules.decide(Assessment.model_validate(run["assessment"]), facts)


def test_rule_sends_detection_and_outage_to_review():
    assert _decide(None).recommendation == "BID"  # older recordings have no prompt_shield fact
    assert _decide({"checked": True, "attack_detected": False, "error": None}).recommendation == "BID"
    for shield in ({"checked": True, "attack_detected": True, "error": None},
                   {"checked": False, "attack_detected": None, "error": "HTTP 403"}):
        d = _decide(shield)
        assert d.recommendation == "REVIEW" and any(h.rule == "prompt_shield" for h in d.rules_fired)
    unconfigured = {"checked": False, "attack_detected": None, "error": None}
    assert _decide(unconfigured).recommendation == "BID"
