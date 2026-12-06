import json

import httpx
import pytest

from app.integrations.llm import GenerationError, LLMClient, validate_assessment
from tests.test_generation import assessment


def test_supplied_join_evidence_allowed_but_signal_support_still_required():
    inputs = {
        "candidate_reasons": [{"evidence_ids": ["event1"]}],
        "events": [
            {"event_id": "event1", "event_type": "plan_limit_hit"},
            {"event_id": "joined", "event_type": "teammate_joined"},
        ],
    }
    assert validate_assessment(json.dumps(assessment(["event1", "joined"])), inputs)
    with pytest.raises(ValueError):
        validate_assessment(json.dumps(assessment(["event1", "invented"])), inputs)
    with pytest.raises(ValueError):
        validate_assessment(json.dumps(assessment(["joined"])), inputs)


def test_transient_retry_records_successful_attempt_history(monkeypatch):
    waits, calls = [], []
    monkeypatch.setattr("app.integrations.llm.sleep", waits.append)

    def handle(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"}, json={"private": "secret"})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(assessment()),
                        },
                    }
                ]
            },
        )

    with LLMClient(
        "test",
        "gemini-test",
        provider="gemini",
        max_retries=1,
        transport=httpx.MockTransport(handle),
    ) as client:
        output = client.assess({})
    assert waits == [2]
    assert output["attempts"] == [
        {"http_status": 429, "retry_wait_seconds": 2},
        {"http_status": 200},
    ]


@pytest.mark.parametrize(
    "status,retry_after,attempts",
    [
        (400, None, 1),
        (403, None, 1),
        (429, "30", 1),
        (503, "unknown", 1),
        (502, None, 2),
    ],
)
def test_retry_is_bounded_respects_retry_after_and_redacts_body(
    monkeypatch,
    status,
    retry_after,
    attempts,
):
    monkeypatch.setattr("app.integrations.llm.sleep", lambda seconds: None)
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(
            status,
            headers={"Retry-After": retry_after} if retry_after else {},
            json={"private": "sensitive details"},
        )

    with LLMClient("test", "test", max_retries=1, transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(GenerationError) as error:
            client.assess({})
    assert len(calls) == attempts
    assert str(status) in str(error.value)
    assert "sensitive" not in str(error.value) and "sensitive" not in json.dumps(
        error.value.details
    )
    assert error.value.details["http_status"] == status


def test_transport_retry_is_bounded(monkeypatch):
    monkeypatch.setattr("app.integrations.llm.sleep", lambda seconds: None)
    calls = []

    def handle(request):
        calls.append(request)
        raise httpx.ReadTimeout("private connection details")

    with LLMClient("test", "test", max_retries=1, transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(GenerationError) as error:
            client.assess({})
    assert len(calls) == len(error.value.details["attempts"]) == 2
    assert "private" not in str(error.value)
