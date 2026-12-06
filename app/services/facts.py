from datetime import UTC, datetime, timedelta


def utc(value) -> datetime:
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        number = float(value)
        result = datetime.fromtimestamp(number / 1000 if number > 100_000_000_000 else number, UTC)
    else:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Timestamps must have a timezone.")
    return result.astimezone(UTC)


def iso(value) -> str:
    return utc(value).isoformat().replace("+00:00", "Z")


def build_facts(
    account: dict, events: list[dict], as_of: datetime, policy: dict, since: datetime | None = None
) -> dict:
    as_of = utc(as_of)
    # Frozen cases may contain duplicate deliveries; count source events only once.
    events = sorted(
        {event["event_id"]: event for event in events}.values(),
        key=lambda event: (utc(event["occurred_at"]), event["event_id"]),
    )
    baseline = utc(account["baseline_at"])
    membership_events = [e for e in events if baseline <= utc(e["occurred_at"]) < as_of]
    invited = set(account["baseline_pending_invite_ids"])
    invited.update(
        e["properties"]["invite_id"]
        for e in membership_events
        if e["event_type"] == "teammate_invited"
    )
    joined = {
        e["properties"]["invite_id"]
        for e in membership_events
        if e["event_type"] == "teammate_joined"
    }
    warnings = [
        f"Joined invitation not in baseline/history: {invite}"
        for invite in sorted(joined - invited)
    ]
    start = as_of - timedelta(days=policy["window_days"])
    recent = [
        e
        for e in events
        if start <= utc(e["occurred_at"]) < as_of
        and (since is None or utc(e["occurred_at"]) > since)
    ]
    feature = policy["plan_friction"]["feature"]
    collapse = timedelta(minutes=policy["plan_friction"]["limit_hit_collapse_minutes"])
    groups = {}
    occasions = []
    for event in recent:
        if event["event_type"] != "plan_limit_hit" or event["properties"]["feature"] != feature:
            continue
        key = (event["user_id"], feature)
        at = utc(event["occurred_at"])
        previous = groups.get(key)
        if previous is None or at - previous[0] > collapse:
            occasion = {"occurred_at": iso(at), "event_ids": []}
            occasions.append(occasion)
        else:
            occasion = previous[1]
        occasion["event_ids"].append(event["event_id"])
        groups[key] = (at, occasion)
    invitation_evidence = {}
    for event in recent:
        if event["event_type"] == "teammate_invited":
            invitation_evidence.setdefault(event["properties"]["invite_id"], []).append(
                event["event_id"]
            )
    return {
        "as_of": iso(as_of),
        "accepted_members": account["baseline_accepted_members"] + len(joined),
        "pending_invite_ids": sorted(invited - joined),
        "warnings": warnings,
        "friction_occasions": occasions,
        "recent_invitation_evidence": invitation_evidence,
        "window_event_ids": [event["event_id"] for event in recent],
    }
