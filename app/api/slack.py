import asyncio
import json
import logging
import re
import time
from urllib.parse import parse_qs

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from app.api.reviews import handle_review
from app.integrations.slack import SlackError, verify_signature

router = APIRouter()
logger = logging.getLogger("uvicorn.error").getChild("slack")


@router.post("/v1/slack/interactions")
async def interactions(request: Request, background_tasks: BackgroundTasks) -> Response:
    settings = request.app.state.settings
    if not (
        settings.slack_signing_secret.get_secret_value()
        and settings.slack_bot_token.get_secret_value()
        and settings.slack_team_id
        and settings.reviewer_ids
        and settings.demo_mode
    ):
        raise HTTPException(503, "Slack demo integration is not configured.")
    body = await request.body()
    if not verify_signature(
        settings.slack_signing_secret.get_secret_value(),
        body,
        request.headers.get("x-slack-request-timestamp", ""),
        request.headers.get("x-slack-signature", ""),
        time.time(),
    ):
        raise HTTPException(401, "Invalid Slack signature or timestamp.")
    try:
        fields = parse_qs(body.decode("utf-8"), strict_parsing=True)
        payload = json.loads(fields["payload"][0])
        if not isinstance(payload, dict):
            raise ValueError
        team = payload.get("team") or {}
        user = payload.get("user") or {}
        if not isinstance(team, dict) or not isinstance(user, dict):
            raise ValueError
    except (ValueError, KeyError, UnicodeError):
        raise HTTPException(400, "Malformed Slack payload.") from None
    if (
        team.get("id") != settings.slack_team_id
        or not isinstance(user.get("id"), str)
        or user["id"] not in settings.reviewer_ids
    ):
        raise HTTPException(403, "Reviewer or workspace is not authorized.")

    review_response = await handle_review(request, payload, background_tasks)
    if review_response is not None:
        return review_response

    if payload.get("type") == "block_actions":
        actions = payload.get("actions")
        if not isinstance(actions, list) or len(actions) != 1 or not isinstance(actions[0], dict):
            raise HTTPException(400, "Expected one integration-check action.")
        action = actions[0]
        run_id = action.get("value", "")
        trigger_id = payload.get("trigger_id")
        if (
            not re.fullmatch(r"(?:setup|m\d+)_open_modal", str(action.get("action_id", "")))
            or not isinstance(run_id, str)
            or not re.fullmatch(r"SSA-(?:SETUP|M\d+)-[a-f0-9]{32}", run_id)
            or not isinstance(trigger_id, str)
            or not trigger_id
        ):
            raise HTTPException(400, "Invalid integration-check action.")
        try:
            # Keep both the modal trigger and interaction ACK within Slack's 3-second deadline.
            async with asyncio.timeout(2.2):
                result = await request.app.state.slack_client.open_spike_modal(trigger_id, run_id)
        except (SlackError, TimeoutError):
            logger.warning("Slack modal failed; no review state changed.")
            return JSONResponse(
                {
                    "response_type": "ephemeral",
                    "text": (
                        "Could not open the test modal. Check the API logs and Slack configuration."
                    ),
                }
            )
        logger.info("Slack modal opened: run=%s view=%s", run_id, result["view"]["id"])
        return Response(status_code=200)

    if payload.get("type") == "view_submission":
        view = payload.get("view")
        if (
            not isinstance(view, dict)
            or not re.fullmatch(r"(?:setup|m\d+)_modal", str(view.get("callback_id", "")))
            or not isinstance(view.get("private_metadata"), str)
            or not re.fullmatch(r"SSA-(?:SETUP|M\d+)-[a-f0-9]{32}", view["private_metadata"])
        ):
            raise HTTPException(400, "Invalid integration-check modal submission.")
        logger.info("Slack modal submitted: run=%s", view["private_metadata"])
        return JSONResponse({"response_action": "clear"})
    raise HTTPException(400, "Unsupported integration-check interaction type.")
