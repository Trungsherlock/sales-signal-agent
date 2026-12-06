import hashlib
import hmac
import re

import httpx

SPIKE_ACTION = "setup_open_modal"
SPIKE_CALLBACK = "setup_modal"


def review_blocks(data):
    """Render customer/model text as plain text so it cannot trigger Slack mentions."""
    blocks = []
    for text in (
        f"Sales review: {data['account_name']}",
        f"Brief: {data['why_now']}",
        f"Subject: {data['subject']}\n\n{data['email_draft']}",
        f"Evidence: {', '.join(data['evidence_ids'])}",
        f"HubSpot task: {data['hubspot_task_id']}",
        f"Status: {data['status']}\nDraft only. No email is sent by this application.",
    ):
        for offset in range(0, len(text), 2900):
            blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "plain_text",
                        "text": text[offset : offset + 2900],
                    },
                }
            )
    elements = [
        {
            "type": "button",
            "text": {"type": "plain_text", "text": "Open HubSpot"},
            "url": data["hubspot_url"],
            "action_id": "review_hubspot",
        }
    ]
    if data["review_state"] == "awaiting_review":
        for action, label in (("approve", "Approve"), ("edit", "Edit"), ("reject", "Reject")):
            elements.append(
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": label},
                    "action_id": f"review_{action}",
                    "value": f"{data['id']}:{data['draft_version']}",
                }
            )
    blocks.append({"type": "actions", "elements": elements})
    return blocks


def review_modal(data, action):
    blocks = []
    fields = (
        (
            ("subject", "Subject", data["subject"], 200),
            ("draft", "Email draft", data["email_draft"], 3000),
        )
        if action == "edit"
        else (("reason", "Reason (optional)", "", 500),)
    )
    for key, label, initial, limit in fields:
        if len(initial) > limit:
            raise SlackError("Draft exceeds Slack edit limits; inspect it before reviewing.")
        element = {
            "type": "plain_text_input",
            "action_id": "value",
            "multiline": key != "subject",
            "max_length": limit,
        }
        if initial:
            element["initial_value"] = initial
        blocks.append(
            {
                "type": "input",
                "block_id": key,
                "optional": key == "reason",
                "label": {"type": "plain_text", "text": label},
                "element": element,
            }
        )
    return {
        "type": "modal",
        "callback_id": f"review_{action}_modal",
        "private_metadata": f"{data['id']}:{data['draft_version']}",
        "title": {"type": "plain_text", "text": "Review outreach"},
        "submit": {
            "type": "plain_text",
            "text": "Save and approve" if action == "edit" else "Reject",
        },
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": blocks,
    }


class SlackError(RuntimeError):
    pass


def verify_signature(secret: str, body: bytes, timestamp: str, signature: str, now: float) -> bool:
    if not secret or not re.fullmatch(r"v0=[a-f0-9]{64}", signature):
        return False
    try:
        if abs(now - int(timestamp)) > 300:
            return False
    except ValueError:
        return False
    base = b"v0:" + timestamp.encode() + b":" + body
    expected = "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


class SlackClient:
    def __init__(self, token: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self.http = httpx.AsyncClient(
            base_url="https://slack.com/api/",
            headers={"Authorization": f"Bearer {token}"},
            timeout=2,
            transport=transport,
        )

    async def close(self):
        await self.http.aclose()

    async def call(self, method: str, payload: dict) -> dict:
        try:
            response = await self.http.post(method, json=payload)
        except httpx.TransportError:
            raise SlackError(f"Slack {method} response unavailable; no automatic retry.") from None
        if response.is_error:
            raise SlackError(f"Slack {method} returned HTTP {response.status_code}.")
        try:
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            raise SlackError(f"Slack {method} returned invalid JSON.") from None
        if not data.get("ok"):
            error = str(data.get("error", "unknown_error"))
            code = error if re.fullmatch(r"[a-z_]+", error) else "unknown_error"
            raise SlackError(f"Slack {method}: {code}.")
        return data

    async def auth_test(self) -> dict:
        return await self.call("auth.test", {})

    async def post_review(self, channel, data):
        return await self.call(
            "chat.postMessage",
            {
                "channel": channel,
                "text": "Sales Signal Agent: review a sales draft.",
                "blocks": review_blocks(data),
                "unfurl_links": False,
                "unfurl_media": False,
            },
        )

    async def update_review(self, channel, ts, data):
        return await self.call(
            "chat.update",
            {
                "channel": channel,
                "ts": ts,
                "text": f"Sales review: {data['status']}",
                "blocks": review_blocks(data),
            },
        )

    async def open_review_modal(self, trigger_id, data, action):
        return await self.call(
            "views.open",
            {
                "trigger_id": trigger_id,
                "view": review_modal(data, action),
            },
        )

    async def post_spike(self, channel: str, run_id: str) -> dict:
        return await self.call(
            "chat.postMessage",
            {
                "channel": channel,
                "text": "Sales Signal Agent: open the test modal. No sales action is taken.",
                "blocks": [
                    {
                        "type": "section",
                        "text": {
                            "type": "plain_text",
                            "text": (
                                "Sales Signal Agent — integration check. "
                                "Click to open a test modal."
                            ),
                        },
                    },
                    {
                        "type": "actions",
                        "elements": [
                            {
                                "type": "button",
                                "text": {"type": "plain_text", "text": "Open test modal"},
                                "action_id": SPIKE_ACTION,
                                "value": run_id,
                            }
                        ],
                    },
                ],
            },
        )

    async def open_spike_modal(self, trigger_id: str, run_id: str) -> dict:
        return await self.call(
            "views.open",
            {
                "trigger_id": trigger_id,
                "view": {
                    "type": "modal",
                    "callback_id": SPIKE_CALLBACK,
                    "private_metadata": run_id,
                    "title": {"type": "plain_text", "text": "Integration check"},
                    "submit": {"type": "plain_text", "text": "Confirm"},
                    "close": {"type": "plain_text", "text": "Cancel"},
                    "blocks": [
                        {
                            "type": "section",
                            "text": {
                                "type": "plain_text",
                                "text": (
                                    "The signed button callback reached the API "
                                    "and Slack opened this modal. Confirm to test "
                                    "the submission callback. No review decision "
                                    "is stored by this integration check."
                                ),
                            },
                        }
                    ],
                },
            },
        )
