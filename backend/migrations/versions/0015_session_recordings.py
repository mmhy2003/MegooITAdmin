"""session recordings: encrypted pieces of terminal sessions, their keys and a group's retention

Revision ID: 0015
Revises: 0014
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"


def upgrade() -> None:
    op.add_column(
        "server_groups",
        sa.Column("session_recording_days", sa.SmallInteger(), server_default=sa.text("90"), nullable=False),
    )
    op.create_check_constraint(
        "server_groups_session_recording_days_check", "server_groups", "session_recording_days BETWEEN 1 AND 3650"
    )

    op.add_column("remote_sessions", sa.Column("recording_key", sa.LargeBinary(), nullable=True))
    op.add_column("remote_sessions", sa.Column("recording_bytes", sa.BigInteger(), nullable=True))
    op.add_column("remote_sessions", sa.Column("recording_deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("remote_sessions", sa.Column("ended_by_name", sa.Text(), nullable=True))
    op.add_column("remote_sessions", sa.Column("end_note", sa.Text(), nullable=True))
    op.create_check_constraint(
        "remote_sessions_end_note_check", "remote_sessions", "char_length(end_note) BETWEEN 1 AND 500"
    )
    # The audit list, newest first.
    op.create_index("remote_sessions_started_idx", "remote_sessions", ["started_at"])
    # The sessions that still hold a recording, for the retention sweeper.
    op.create_index(
        "remote_sessions_recording_idx",
        "remote_sessions",
        ["ended_at"],
        postgresql_where=sa.text("recording_key IS NOT NULL"),
    )

    op.create_table(
        "session_recording_chunks",
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["remote_sessions.id"],
            ondelete="CASCADE",
            name="session_recording_chunks_session_id_fkey",
        ),
        sa.PrimaryKeyConstraint("session_id", "seq", name="session_recording_chunks_pkey"),
    )

    # The pieces of a recording are written while its session runs and deleted by retention.
    op.execute(f"GRANT SELECT, INSERT, DELETE ON session_recording_chunks TO {API}")


def downgrade() -> None:
    op.drop_table("session_recording_chunks")
    op.drop_index("remote_sessions_recording_idx", table_name="remote_sessions")
    op.drop_index("remote_sessions_started_idx", table_name="remote_sessions")
    op.drop_constraint("remote_sessions_end_note_check", "remote_sessions", type_="check")
    op.drop_column("remote_sessions", "end_note")
    op.drop_column("remote_sessions", "ended_by_name")
    op.drop_column("remote_sessions", "recording_deleted_at")
    op.drop_column("remote_sessions", "recording_bytes")
    op.drop_column("remote_sessions", "recording_key")
    op.drop_constraint("server_groups_session_recording_days_check", "server_groups", type_="check")
    op.drop_column("server_groups", "session_recording_days")
