"""Build the same model inputs for live generation and frozen-case evaluation."""

import json


def assessment_inputs(account, events, result, catalog, snapshot):
    return json.loads(
        json.dumps(
            {
                "account": account,
                "facts": result["facts"],
                "candidate_reasons": result["candidate_reasons"],
                "events": [
                    {
                        key: event[key]
                        for key in (
                            "event_id",
                            "user_id",
                            "event_type",
                            "occurred_at",
                            "properties",
                        )
                    }
                    for event in events
                    if event["event_id"] in result["facts"]["window_event_ids"]
                ],
                "catalog": catalog,
                "crm_snapshot": snapshot,
            },
            default=lambda value: value.isoformat(),
        )
    )
