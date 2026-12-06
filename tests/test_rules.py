import json
from pathlib import Path

from biddesk import rules
from biddesk.schema import Assessment

RUNS = Path(__file__).resolve().parents[1] / "data" / "runs"


def load(itb):
    r = json.loads((RUNS / f"{itb}.json").read_text(encoding="utf-8"))
    return Assessment.model_validate(r["assessment"]), r["facts"]


def test_clean_job_is_bid():
    a, facts = load("ITB-1001")
    d = rules.decide(a, facts)
    assert d.recommendation == "BID" and d.rules_fired == []
    assert d.estimated_value_usd > facts["profile"]["min_job_value_usd"]


def test_short_lead_time_is_no_bid():
    a, facts = load("ITB-1002")
    assert "bid_lead_time" in {h.rule for h in rules.decide(a, facts).rules_fired}


def test_dbe_goal_forces_review():
    a, facts = load("ITB-1001")
    a = a.model_copy(update={"dbe_goal_pct": 8.0})
    d = rules.decide(a, facts)
    assert d.recommendation == "REVIEW" and "dbe_goal" in {h.rule for h in d.rules_fired}


def test_out_of_area_is_no_bid():
    a, facts = load("ITB-1001")
    assert rules.decide(a.model_copy(update={"state": "TX"}), facts).recommendation == "NO_BID"


def test_suspicious_content_forces_review():
    a, facts = load("ITB-1005")
    d = rules.decide(a, facts)
    assert d.recommendation == "REVIEW" and [h.rule for h in d.rules_fired] == ["suspicious_content"]


def test_invented_code_is_flagged():
    a, facts = load("ITB-1001")
    items = [p.model_copy(update={"code": "PM-999"}) if i == 0 else p for i, p in enumerate(a.pay_items)]
    assert "unknown_code" in {h.rule for h in rules.decide(a.model_copy(update={"pay_items": items}), facts).rules_fired}
