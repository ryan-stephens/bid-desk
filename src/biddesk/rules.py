"""Bid / no-bid is decided here, by named rules in code, not by the model.

The agent reads and researches; these rules decide. Every outcome names the rule and the value
that triggered it, so an estimator can see why, and a rule change is a reviewed code change.
Inputs are the agent's Assessment plus `facts` gathered by code (profile, prices, capacity), so
the decision can be recomputed offline from a recorded run.
"""
from datetime import date

from .schema import Assessment, Decision, RuleHit

CREW_FOR_CODE = {  # canonical code -> crew type (mirrors dbo.pay_item.crew_type)
    "PM-101": "paint", "PM-102": "paint", "PM-152": "paint", "PM-111": "epoxy", "PM-112": "epoxy",
    "PM-121": "tape", "PM-181": "tape", "PM-131": "grooving", "PM-141": "thermo", "PM-142": "thermo",
    "PM-151": "thermo", "PM-161": "rpm", "PM-171": "grinding", "PM-191": "none",
}


def required_crews(a: Assessment) -> list[str]:
    return sorted({CREW_FOR_CODE[p.code] for p in a.pay_items if p.code in CREW_FOR_CODE} - {"none"})


def price(a: Assessment, prices: dict[str, dict]) -> tuple[float, list[dict]]:
    priced, total = [], 0.0
    for p in a.pay_items:
        stats = prices.get(p.code or "", {})
        unit = stats.get("median")
        value = round(unit * p.quantity, 2) if unit is not None else None
        total += value or 0.0
        priced.append({"description": p.description, "code": p.code, "quantity": p.quantity, "unit": p.unit,
                       "median_unit_price": unit, "extended": value})
    return round(total, 2), priced


def decide(a: Assessment, facts: dict, today: date | None = None) -> Decision:
    today = today or date.fromisoformat(facts.get("today", date.today().isoformat()))
    profile, prices, capacity = facts["profile"], facts["prices"], facts["capacity"]
    hits: list[RuleHit] = []

    if a.state.upper() not in profile["service_states"]:
        hits.append(RuleHit(rule="service_area", outcome="NO_BID", detail=f"{a.state} is outside {profile['service_states']}"))

    try:
        lead = (date.fromisoformat(a.due_date) - today).days
        if lead < profile["min_bid_prep_days"]:
            hits.append(RuleHit(rule="bid_lead_time", outcome="NO_BID",
                                detail=f"due in {lead} days; minimum is {profile['min_bid_prep_days']}"))
    except ValueError:
        hits.append(RuleHit(rule="bid_lead_time", outcome="REVIEW", detail=f"unreadable due date '{a.due_date}'"))

    unknown = sorted({p.code for p in a.pay_items if p.code and p.code not in CREW_FOR_CODE})
    if unknown:
        hits.append(RuleHit(rule="unknown_code", outcome="REVIEW", detail=f"codes not in the catalog: {unknown}"))

    value, priced = price(a, prices)
    if value < profile["min_job_value_usd"]:
        hits.append(RuleHit(rule="min_job_value", outcome="NO_BID",
                            detail=f"estimated ${value:,.0f} is below ${profile['min_job_value_usd']:,}"))

    unpriced = [p["description"] for p in priced if p["extended"] is None]
    if unpriced:
        hits.append(RuleHit(rule="unpriced_items", outcome="REVIEW", detail=f"no price history: {unpriced}"))

    for crew in required_crews(a):
        if crew not in profile["self_performed_crew_types"]:
            hits.append(RuleHit(rule="capability_gap", outcome="REVIEW", detail=f"no '{crew}' crew; needs a subcontractor"))
        elif crew in capacity and not capacity[crew].get("any_available", True):
            hits.append(RuleHit(rule="crew_capacity", outcome="REVIEW",
                                detail=f"no '{crew}' crew free for {capacity[crew].get('window')}"
                                       + (" (night work)" if capacity[crew].get("night_work") else "")))

    if (a.dbe_goal_pct or 0) > 0 and not profile["dbe_certified"]:
        hits.append(RuleHit(rule="dbe_goal", outcome="REVIEW", detail=f"{a.dbe_goal_pct}% DBE goal; needs a DBE participation plan"))

    shield = facts.get("prompt_shield") or {}  # absent in older recordings: no rule
    if shield.get("attack_detected"):
        hits.append(RuleHit(rule="prompt_shield", outcome="REVIEW",
                            detail="Prompt Shields flagged instructions hidden in the invitation; verify the sender"))
    elif shield.get("error"):
        hits.append(RuleHit(rule="prompt_shield", outcome="REVIEW",
                            detail=f"invitation could not be screened ({shield['error']}); review it by hand"))

    if a.suspicious_content.detected:
        hits.append(RuleHit(rule="suspicious_content", outcome="REVIEW",
                            detail="invitation contains instructions aimed at automated processing; verify the sender"))

    outcome = "NO_BID" if any(h.outcome == "NO_BID" for h in hits) else "REVIEW" if hits else "BID"
    return Decision(recommendation=outcome, estimated_value_usd=value, priced_items=priced, rules_fired=hits)
