"""Authenticated Slack review routing; signature/reviewer checks live in the caller."""

import asyncio

from fastapi import HTTPException
from fastapi.responses import JSONResponse, Response
from sqlalchemy.exc import SQLAlchemyError

from app.integrations.slack import SlackError
from app.services.reviews import (
    ReviewConflict,
    load_displayed,
    parse_reference,
    save_decision,
    sync_review,
)


async def handle_review(request, payload, background):
    kind = payload.get("type")
    actions = payload.get("actions")
    view = payload.get("view")
    action_id = (
        actions[0].get("action_id", "")
        if isinstance(actions, list) and len(actions) == 1 and isinstance(actions[0], dict)
        else ""
    )
    callback = view.get("callback_id", "") if isinstance(view, dict) else ""
    if not (str(action_id).startswith("review_") or str(callback).startswith("review_")):
        return None
    if action_id == "review_hubspot" and kind == "block_actions":
        return Response(status_code=200)
    is_modal = kind == "view_submission"
    error_field = "reason" if callback == "review_reject_modal" else "subject"
    state = request.app.state
    try:
        async with asyncio.timeout(2.2):
            if is_modal:
                if callback not in ("review_edit_modal", "review_reject_modal"):
                    raise ValueError("Unknown review modal.")
                rec_id, version = parse_reference(view.get("private_metadata"))
                values = view.get("state", {}).get("values", {})
                if not isinstance(values, dict):
                    raise ValueError("Invalid modal values.")

                def field(key):
                    value = values.get(key, {}).get("value", {}).get("value")
                    if value is not None and not isinstance(value, str):
                        raise ValueError("Invalid modal field.")
                    return value

                action = "edit" if callback == "review_edit_modal" else "reject"
                review_id = await asyncio.to_thread(
                    save_decision,
                    state.db_engine,
                    rec_id,
                    version,
                    payload["user"]["id"],
                    action,
                    subject=field("subject"),
                    draft=field("draft"),
                    reason=field("reason"),
                )
            elif kind == "block_actions":
                if action_id not in ("review_approve", "review_edit", "review_reject"):
                    raise ValueError("Unknown review action.")
                rec_id, version = parse_reference(actions[0].get("value"))
                channel = (payload.get("channel") or {}).get("id")
                ts = (payload.get("message") or {}).get("ts")
                if not isinstance(channel, str) or not isinstance(ts, str):
                    raise ValueError("Review action requires its posted channel and message.")
                if action_id != "review_approve":
                    trigger = payload.get("trigger_id")
                    if not isinstance(trigger, str) or not trigger:
                        raise ValueError("Missing modal trigger.")
                    data = await asyncio.to_thread(
                        load_displayed,
                        state.db_engine,
                        rec_id,
                        version,
                        channel,
                        ts,
                        state.settings,
                    )
                    await state.slack_client.open_review_modal(
                        trigger,
                        data,
                        "edit" if action_id == "review_edit" else "reject",
                    )
                    return Response(status_code=200)
                review_id = await asyncio.to_thread(
                    save_decision,
                    state.db_engine,
                    rec_id,
                    version,
                    payload["user"]["id"],
                    "approve",
                    channel=channel,
                    ts=ts,
                )
            else:
                raise ValueError("Unsupported review interaction.")
    except (ReviewConflict, ValueError, SlackError, TypeError, AttributeError) as exc:
        message = (
            str(exc) if isinstance(exc, (ValueError, SlackError)) else "Malformed review payload."
        )
        if is_modal:
            return JSONResponse({"response_action": "errors", "errors": {error_field: message}})
        return JSONResponse({"response_type": "ephemeral", "text": message})
    except (TimeoutError, SQLAlchemyError):
        # Slack may retry; a committed review cannot be accepted a second time.
        raise HTTPException(
            503, "Review could not be confirmed. Retry or inspect saved reviews."
        ) from None
    background.add_task(sync_review, state.db_engine, review_id, state.settings, state.slack_client)
    return JSONResponse({"response_action": "clear"}) if is_modal else Response(status_code=200)
