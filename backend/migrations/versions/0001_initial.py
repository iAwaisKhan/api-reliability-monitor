"""Create the V1 database schema.

Revision ID: 0001_initial
Revises:
"""
from alembic import op
import sqlalchemy as sa

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("email", sa.String(320), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(512), nullable=False),
        sa.Column("session_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "monitors",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("owner_id", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("expected_status", sa.Integer(), nullable=False),
        sa.Column("interval_seconds", sa.Integer(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("current_state", sa.String(12), nullable=False, server_default="UNKNOWN"),
        sa.Column("failure_streak", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("success_streak", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_run_at", sa.DateTime(timezone=True)),
        sa.Column("last_checked_at", sa.DateTime(timezone=True)),
        sa.Column("last_check_requested_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("expected_status BETWEEN 100 AND 599", name="expected_status_range"),
        sa.CheckConstraint("interval_seconds BETWEEN 60 AND 3600", name="interval_range"),
        sa.CheckConstraint("timeout_seconds BETWEEN 2 AND 30", name="timeout_range"),
        sa.CheckConstraint("current_state IN ('UNKNOWN','UP','DOWN')", name="state_values"),
    )
    op.create_index("ix_monitors_enabled_next_run", "monitors", ["enabled", "next_run_at"])
    op.create_table(
        "checks",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("monitor_id", sa.Uuid(as_uuid=True), sa.ForeignKey("monitors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("success", sa.Boolean(), nullable=False),
        sa.Column("duration_ms", sa.Integer()),
        sa.Column("http_status", sa.Integer()),
        sa.Column("error_type", sa.String(40)),
        sa.Column("error_summary", sa.String(200)),
    )
    op.create_index("ix_checks_monitor_checked_at", "checks", ["monitor_id", "checked_at"])
    op.create_table(
        "incidents",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("monitor_id", sa.Uuid(as_uuid=True), sa.ForeignKey("monitors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recovered_at", sa.DateTime(timezone=True)),
        sa.Column("recovery_confirmed_at", sa.DateTime(timezone=True)),
        sa.Column("trigger_check_id", sa.Uuid(as_uuid=True), sa.ForeignKey("checks.id", ondelete="SET NULL")),
        sa.Column("recovery_check_id", sa.Uuid(as_uuid=True), sa.ForeignKey("checks.id", ondelete="SET NULL")),
        sa.Column("state", sa.String(8), nullable=False),
        sa.Column("closure_reason", sa.String(40)),
        sa.CheckConstraint("state IN ('OPEN','CLOSED')", name="incident_state_values"),
    )
    op.create_index("uq_incidents_one_open", "incidents", ["monitor_id"], unique=True, postgresql_where=sa.text("state = 'OPEN'"))
    op.create_table(
        "notifications",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("incident_id", sa.Uuid(as_uuid=True), sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_type", sa.String(12), nullable=False),
        sa.Column("delivery_state", sa.String(12), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column("error_summary", sa.String(200)),
        sa.UniqueConstraint("incident_id", "event_type", name="uq_notifications_incident_event"),
    )
    op.create_index("ix_notifications_delivery_next_attempt", "notifications", ["delivery_state", "next_attempt_at"])
    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_name", sa.String(80), primary_key=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.String(40)),
    )


def downgrade() -> None:
    op.drop_table("worker_heartbeats")
    op.drop_table("notifications")
    op.drop_table("incidents")
    op.drop_table("checks")
    op.drop_table("monitors")
    op.drop_table("users")
