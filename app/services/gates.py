from datetime import timedelta

from app.services.facts import build_facts, utc
from app.services.signals import evaluate_rules, history_policy


def apply_gates(account, snapshot, reasons, as_of, catalog, policy):
    if not snapshot or snapshot.get("error"):
        return "needs_context", "crm_unavailable", ["crm_snapshot"], None
    for task in snapshot.get("tasks", []):
        if task.get("properties", {}).get("hs_task_status") != "COMPLETED":
            return "suppressed", "existing_open_task", [], str(task["id"])
    for deal in snapshot.get("deals", []):
        if str(deal.get("properties", {}).get("hs_is_closed", "false")).lower() != "true":
            return "suppressed", "active_deal", [], None
    start = utc(as_of) - timedelta(days=policy["recent_outreach_days"])
    for outreach in snapshot.get("outreach", []):
        if start <= utc(outreach["occurred_at"]) < utc(as_of):
            return "suppressed", "recent_outreach", [], None
    missing = [
        key
        for key in ("hubspot_company_id", "hubspot_contact_id", "hubspot_owner_id")
        if not account.get(key)
    ]
    for key, mapping in (
        ("company", "hubspot_company_id"),
        ("contact", "hubspot_contact_id"),
        ("owner", "hubspot_owner_id"),
    ):
        record = snapshot.get(key)
        if not record or str(record.get("id")) != str(account.get(mapping)):
            missing.append(key)
        elif record.get("archived"):
            missing.append(f"active_{key}")
    for key in ("tasks", "deals", "outreach", "notes"):
        if key not in snapshot:
            missing.append(key)
    contact = snapshot.get("contact") or {}
    if not contact.get("properties", {}).get("email"):
        missing.append("contact_email")
    owner = snapshot.get("owner") or {}
    if owner.get("archived") or owner.get("userId") is None:
        missing.append("active_owner")
    if missing:
        return "needs_context", "missing_context", sorted(set(missing)), None
    current = catalog["plans"].get(account["plan"])
    if not current:
        return "needs_context", "unknown_plan", ["product_plan"], None
    metrics = {
        "plan_friction": "exports_per_calendar_month",
        "team_expansion": "accepted_member_limit",
    }
    supported = any(
        any(
            plan[metrics[r["signal"]]] > current[metrics[r["signal"]]]
            for plan in catalog["plans"].values()
        )
        for r in reasons
    )
    if not supported:
        return "suppressed", "no_relevant_upgrade", [], None
    return "candidate", "eligible_for_assessment", [], None


def evaluate_account(account, events, snapshot, as_of, catalog, policy, history=None):
    blocked, since = history_policy(history or [], as_of, policy)
    facts = build_facts(account, events, as_of, policy, since=since)
    reasons = evaluate_rules(account, facts, catalog, policy)
    if blocked:
        state, reason, missing, task_id = "suppressed", blocked, [], None
        task_id = next(
            (
                str(item["hubspot_task_id"])
                for item in history or []
                if item.get("review_state") == "awaiting_review" and item.get("hubspot_task_id")
            ),
            None,
        )
    elif not reasons:
        state, reason, missing, task_id = "suppressed", "no_fresh_signal", [], None
    else:
        state, reason, missing, task_id = apply_gates(
            account, snapshot, reasons, as_of, catalog, policy
        )
    return {
        "account_id": account["id"],
        "state": state,
        "reason": reason,
        "missing_context": missing,
        "existing_task_id": task_id,
        "facts": facts,
        "candidate_reasons": reasons,
    }
