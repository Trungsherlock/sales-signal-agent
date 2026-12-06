"""PostgreSQL persistence; workflow state dimensions are deliberately independent."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (
        CheckConstraint("baseline_accepted_members >= 0", name="ck_accounts_nonnegative_members"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    plan: Mapped[str] = mapped_column(Text)
    baseline_accepted_members: Mapped[int] = mapped_column(Integer, server_default="0")
    baseline_pending_invite_ids: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]")
    )
    baseline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    hubspot_company_id: Mapped[str | None] = mapped_column(Text)
    hubspot_contact_id: Mapped[str | None] = mapped_column(Text)
    hubspot_owner_id: Mapped[str | None] = mapped_column(Text)


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('plan_limit_hit','teammate_invited','teammate_joined','feature_used')",
            name="ck_events_event_type",
        ),
        CheckConstraint("payload_hash ~ '^[0-9a-f]{64}$'", name="ck_events_payload_hash"),
        Index("ix_events_account_occurred_at", "account_id", "occurred_at"),
        Index(
            "ix_events_unprocessed",
            "account_id",
            "received_at",
            postgresql_where=text("processed_at IS NULL"),
        ),
    )

    event_id: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    user_id: Mapped[str] = mapped_column(Text)
    event_type: Mapped[str] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    properties: Mapped[dict] = mapped_column(JSONB)
    payload_hash: Mapped[str] = mapped_column(Text)


class SignalRun(Base):
    __tablename__ = "signal_runs"
    __table_args__ = (
        CheckConstraint(
            "gate_result IN ('pass','suppressed','needs_context')",
            name="ck_signal_runs_gate_result",
        ),
        Index("ix_signal_runs_account_as_of", "account_id", "as_of"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    rule_version: Mapped[str] = mapped_column(Text)
    facts: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    candidate_reasons: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    gate_result: Mapped[str | None] = mapped_column(Text)
    crm_snapshot: Mapped[dict | None] = mapped_column(JSONB)
    context_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


def recommendation_marker(context):
    return f"SSA-REC-{context.get_current_parameters()['id']}"


class Recommendation(Base):
    __tablename__ = "recommendations"
    __table_args__ = (
        CheckConstraint(
            "assessment_state IN ('candidate','suppressed','needs_context','recommend_review')",
            name="ck_recommendations_assessment_state",
        ),
        CheckConstraint(
            "review_state IN ('awaiting_review','approved','edited_approved','rejected')",
            name="ck_recommendations_review_state",
        ),
        CheckConstraint(
            "generation_status IN ('pending','succeeded','failed','refused','truncated')",
            name="ck_recommendations_generation_status",
        ),
        CheckConstraint(
            "opportunity_type IN ('upgrade','expansion','none')",
            name="ck_recommendations_opportunity_type",
        ),
        CheckConstraint("draft_version > 0", name="ck_recommendations_draft_version"),
        CheckConstraint("marker = 'SSA-REC-' || id::text", name="ck_recommendations_marker"),
        UniqueConstraint("marker", name="uq_recommendations_marker"),
        Index(
            "uq_recommendations_open_account",
            "account_id",
            unique=True,
            postgresql_where=text("review_state = 'awaiting_review'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    marker: Mapped[str] = mapped_column(Text, default=recommendation_marker)
    signal_run_id: Mapped[UUID] = mapped_column(ForeignKey("signal_runs.id"))
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    assessment_state: Mapped[str] = mapped_column(Text, server_default="candidate")
    # No review exists until a recommendation is actually ready for a reviewer.
    review_state: Mapped[str | None] = mapped_column(Text)
    generation_status: Mapped[str] = mapped_column(Text, server_default="pending")
    opportunity_type: Mapped[str] = mapped_column(Text, server_default="none")
    reason: Mapped[str | None] = mapped_column(Text)
    why_now: Mapped[str] = mapped_column(Text, server_default="")
    subject: Mapped[str] = mapped_column(Text, server_default="")
    email_draft: Mapped[str] = mapped_column(Text, server_default="")
    draft_version: Mapped[int] = mapped_column(Integer, server_default="1")
    evidence_ids: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]")
    )
    missing_context: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]")
    )
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    generation_error: Mapped[str | None] = mapped_column(Text)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hubspot_task_id: Mapped[str | None] = mapped_column(Text)
    slack_channel_id: Mapped[str | None] = mapped_column(Text)
    slack_message_ts: Mapped[str | None] = mapped_column(Text)
    slack_delivery_error: Mapped[str | None] = mapped_column(Text)


class Review(Base):
    __tablename__ = "reviews"
    __table_args__ = (
        UniqueConstraint(
            "recommendation_id", "draft_version", name="uq_reviews_recommendation_version"
        ),
        CheckConstraint(
            "decision IN ('approved','edited_approved','rejected')", name="ck_reviews_decision"
        ),
        CheckConstraint("draft_version > 0", name="ck_reviews_draft_version"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    recommendation_id: Mapped[UUID] = mapped_column(ForeignKey("recommendations.id"))
    draft_version: Mapped[int] = mapped_column(Integer)
    reviewer_id: Mapped[str] = mapped_column(Text)
    reviewer_role: Mapped[str] = mapped_column(Text)
    decision: Mapped[str] = mapped_column(Text)
    edited_subject: Mapped[str | None] = mapped_column(Text)
    edited_text: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    hubspot_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hubspot_error: Mapped[str | None] = mapped_column(Text)
    slack_error: Mapped[str | None] = mapped_column(Text)


class DeliveryJob(Base):
    __tablename__ = "delivery_jobs"
    __table_args__ = (
        UniqueConstraint(
            "recommendation_id", "destination", "operation", name="uq_delivery_jobs_operation"
        ),
        CheckConstraint(
            "status IN ('pending','in_progress','succeeded','retryable_failed',"
            "'needs_reconciliation','permanently_failed')",
            name="ck_delivery_jobs_status",
        ),
        CheckConstraint("destination IN ('hubspot','slack')", name="ck_delivery_jobs_destination"),
        CheckConstraint("attempt_count >= 0", name="ck_delivery_jobs_attempt_count"),
        Index(
            "ix_delivery_jobs_due",
            "next_attempt_at",
            postgresql_where=text("status IN ('pending','retryable_failed')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    recommendation_id: Mapped[UUID] = mapped_column(ForeignKey("recommendations.id"))
    destination: Mapped[str] = mapped_column(Text)
    operation: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    attempt_count: Mapped[int] = mapped_column(Integer, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    depends_on_id: Mapped[UUID | None] = mapped_column(ForeignKey("delivery_jobs.id"))
    external_id: Mapped[str | None] = mapped_column(Text)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
