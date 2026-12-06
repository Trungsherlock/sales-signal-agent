import asyncio
import hashlib
import hmac
import json
import time
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.integrations.slack import SlackClient, SlackError
from app.main import create_app

RUN_ID = "SSA-SETUP-" + "a" * 32
SECRET = "test-signing-secret"


def signed_request(client, payload, *, age=0, secret=SECRET):
    raw = urlencode({"payload": json.dumps(payload)}).encode()
    timestamp = str(int(time.time()) - age)
    signature = (
        "v0="
        + hmac.new(
            secret.encode(), b"v0:" + timestamp.encode() + b":" + raw, hashlib.sha256
        ).hexdigest()
    )
    return client.post(
        "/v1/slack/interactions",
        content=raw,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Slack-Request-Timestamp": timestamp,
            "X-Slack-Signature": signature,
        },
    )


def action():
    return {
        "type": "block_actions",
        "team": {"id": "T_DEMO"},
        "user": {"id": "U_REVIEWER"},
        "trigger_id": "one-use-trigger",
        "actions": [
            {
                "action_id": "setup_open_modal",
                "value": RUN_ID,
            }
        ],
    }


@pytest.fixture
def slack_app():
    settings = Settings(
        _env_file=None,
        slack_bot_token="test-token",
        slack_signing_secret=SECRET,
        slack_team_id="T_DEMO",
        slack_reviewer_ids="U_REVIEWER",
        demo_mode=True,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        mock = AsyncMock(return_value={"view": {"id": "V_TEST"}})
        app.state.slack_client.open_spike_modal = mock
        yield client, mock


@pytest.mark.parametrize("age,secret", [(301, SECRET), (-301, SECRET), (0, "wrong-secret")])
def test_invalid_signature_or_timestamp_does_not_open_modal(slack_app, age, secret):
    client, modal = slack_app
    assert signed_request(client, action(), age=age, secret=secret).status_code == 401
    modal.assert_not_awaited()


@pytest.mark.parametrize("field,bad_id", [("team", "T_OTHER"), ("user", "U_OTHER")])
def test_unauthorized_team_or_reviewer_has_no_side_effect(slack_app, field, bad_id):
    client, modal = slack_app
    payload = action()
    payload[field]["id"] = bad_id
    assert signed_request(client, payload).status_code == 403
    modal.assert_not_awaited()


def test_signed_button_opens_modal_and_acknowledges(slack_app, caplog):
    client, modal = slack_app
    with caplog.at_level("INFO", logger="uvicorn.error.slack"):
        response = signed_request(client, action())
    assert response.status_code == 200
    modal.assert_awaited_once_with("one-use-trigger", RUN_ID)
    assert "Slack modal opened" in caplog.text
    assert RUN_ID in caplog.text
    assert "one-use-trigger" not in caplog.text


def test_submission_clears_modal_without_another_api_call(slack_app, caplog):
    client, modal = slack_app
    payload = action()
    payload.update(
        {
            "type": "view_submission",
            "view": {
                "callback_id": "setup_modal",
                "private_metadata": RUN_ID,
            },
        }
    )
    with caplog.at_level("INFO", logger="uvicorn.error.slack"):
        result = signed_request(client, payload)
    assert result.json() == {"response_action": "clear"}
    assert "Slack modal submitted" in caplog.text
    modal.assert_not_awaited()


@pytest.mark.parametrize("payload", [[], {"team": []}, {"type": "unknown"}])
def test_malformed_payload_has_no_api_side_effect(slack_app, payload):
    client, modal = slack_app
    assert signed_request(client, payload).status_code in (400, 403)
    modal.assert_not_awaited()


def test_unconfigured_callback_fails_closed():
    with TestClient(create_app(Settings(_env_file=None))) as client:
        assert signed_request(client, action()).status_code == 503


def test_non_ascii_signature_is_rejected_without_server_error(slack_app):
    client, modal = slack_app
    assert (
        client.post(
            "/v1/slack/interactions",
            content=b"payload=%7B%7D",
            headers={
                "X-Slack-Request-Timestamp": str(int(time.time())),
                "X-Slack-Signature": b"v0=\xff",
            },
        ).status_code
        == 401
    )
    modal.assert_not_awaited()


def test_slow_modal_call_is_cancelled_before_ack_deadline(slack_app):
    client, modal = slack_app

    async def slow_modal(*args):
        await asyncio.sleep(10)

    modal.side_effect = slow_modal
    started = time.monotonic()
    response = signed_request(client, action())
    assert response.status_code == 200
    assert response.json()["response_type"] == "ephemeral"
    assert time.monotonic() - started < 3


@pytest.mark.parametrize("error", [SlackError("invalid_trigger"), TimeoutError()])
def test_modal_failure_still_acknowledges_with_feedback(slack_app, error):
    client, modal = slack_app
    modal.side_effect = error
    result = signed_request(client, action())
    assert result.status_code == 200
    assert result.json()["response_type"] == "ephemeral"


def test_slack_checks_ok_even_when_http_is_200():
    async def run():
        client = SlackClient(
            "test-token",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"ok": False, "error": "missing_scope"})
            ),
        )
        try:
            with pytest.raises(SlackError, match="missing_scope"):
                await client.auth_test()
        finally:
            await client.close()

    asyncio.run(run())
