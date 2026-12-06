import hashlib
import hmac
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import Account, Event
from app.schemas import EventReceipt, ProductEvent

router = APIRouter()


def require_api_key(request: Request, x_api_key: Annotated[str | None, Header()] = None):
    expected = request.app.state.settings.ingest_api_key.get_secret_value()
    if not expected or not hmac.compare_digest((x_api_key or "").encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid ingestion API key.")


@router.post(
    "/v1/events",
    status_code=201,
    response_model=EventReceipt,
    dependencies=[Depends(require_api_key)],
)
def ingest_event(
    event: ProductEvent, response: Response, session: Annotated[Session, Depends(get_session)]
) -> EventReceipt:
    payload = event.model_dump(mode="json")
    payload["occurred_at"] = event.occurred_at.isoformat().replace("+00:00", "Z")
    try:
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
    except ValueError:
        raise HTTPException(422, "Event properties must contain finite JSON values.") from None
    payload_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    with session.begin():
        # Keep the referenced account from being deleted between validation and insertion.
        account_id = session.scalar(
            select(Account.id)
            .where(Account.id == event.account_id)
            .with_for_update(read=True, key_share=True)
        )
        if account_id is None:
            raise HTTPException(422, "Unknown account_id; seed the account before sending events.")
        inserted = session.scalar(
            insert(Event)
            .values(
                event_id=event.event_id,
                account_id=event.account_id,
                user_id=event.user_id,
                event_type=event.event_type,
                occurred_at=event.occurred_at,
                properties=payload["properties"],
                payload_hash=payload_hash,
            )
            .on_conflict_do_nothing(index_elements=[Event.event_id])
            .returning(Event.event_id)
        )
        if inserted is not None:
            return EventReceipt(event_id=event.event_id, status="accepted")
        existing_hash = session.scalar(
            select(Event.payload_hash).where(Event.event_id == event.event_id)
        )
        if existing_hash != payload_hash:
            raise HTTPException(409, "event_id already exists with a different payload.")
        response.status_code = 200
        return EventReceipt(event_id=event.event_id, status="duplicate")
