"""the knowledge base's search: each entry's search vector, the passages with their embeddings, and the embedding
model's settings

Revision ID: 0040
Revises: 0039
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import VECTOR
from sqlalchemy.dialects import postgresql

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"
EXECUTOR = "megooitadmin_executor"
GATEWAY = "megooitadmin_gateway"
OLD_KINDS = (
    "ssh-key",
    "desktop-password",
    "channel-secret",
    "email-password",
    "recording-key",
    "model-key",
    "agent-key",
    "redaction",
    "audit-export-signature",
    "group-redaction",
    "vault-redaction",
)
WORD = re.compile(r"[^\W_]+")
STATE = "last_failure, last_failure_at, retry_at"
SETTINGS = f"id, enabled, model, api_base, key_changed_at, updated_at, generation, {STATE}"


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _kind_check(kinds: tuple[str, ...]) -> None:
    op.drop_constraint("vault_openings_kind_check", "vault_openings", type_="check")
    op.create_check_constraint("vault_openings_kind_check", "vault_openings", f"kind IN ({_in(kinds)})")


def _words(text: str) -> str:
    """As app.kb.terms.searchable at this revision."""
    return " ".join(word.lower() for word in WORD.findall(text))


def _fill() -> None:
    connection = op.get_bind()
    rows = connection.execute(
        sa.text(
            "SELECT e.id, v.title, v.tags, v.body FROM kb_entries e"
            " JOIN kb_versions v ON v.entry_id = e.id AND v.number = e.current_version"
        )
    ).all()
    update = sa.text(
        "UPDATE kb_entries SET search ="
        " setweight(to_tsvector(CAST('simple' AS regconfig), CAST(:title AS text)), 'A')"
        " || setweight(to_tsvector(CAST('simple' AS regconfig), CAST(:tags AS text)), 'B')"
        " || setweight(to_tsvector(CAST('simple' AS regconfig), CAST(:body AS text)), 'D') WHERE id = :id"
    )
    for row in rows:
        values = {"title": _words(row.title), "tags": _words(" ".join(row.tags)), "body": _words(row.body)}
        connection.execute(update, {"id": row.id, **values})


def upgrade() -> None:
    op.create_table(
        "embedding_model",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("api_base", sa.Text(), nullable=True),
        sa.Column("api_key", sa.LargeBinary(), nullable=True),
        sa.Column("key_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("generation", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("last_failure", sa.Text(), nullable=True),
        sa.Column("last_failure_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("id = 1", name="embedding_model_id_check"),
        sa.CheckConstraint(
            "model IS NULL OR char_length(model) BETWEEN 1 AND 200", name="embedding_model_model_check"
        ),
        sa.CheckConstraint("NOT enabled OR model IS NOT NULL", name="embedding_model_ready_check"),
        sa.PrimaryKeyConstraint("id", name="embedding_model_pkey"),
    )
    op.execute("INSERT INTO embedding_model (id) VALUES (1)")
    op.create_table(
        "kb_passages",
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("start_at", sa.Integer(), nullable=False),
        sa.Column("end_at", sa.Integer(), nullable=False),
        sa.Column("embedding", VECTOR(), nullable=False),
        sa.CheckConstraint("start_at >= 0 AND end_at > start_at", name="kb_passages_place_check"),
        sa.ForeignKeyConstraint(
            ["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_passages_entry_id_fkey"
        ),
        sa.PrimaryKeyConstraint("entry_id", "number", name="kb_passages_pkey"),
    )
    op.drop_column("kb_entries", "embedding")
    op.add_column(
        "kb_entries",
        sa.Column("search", postgresql.TSVECTOR(), server_default=sa.text("''::tsvector"), nullable=False),
    )
    _fill()
    op.create_index("kb_entries_search_idx", "kb_entries", ["search"], postgresql_using="gin")

    op.execute(f"GRANT SELECT, UPDATE ON embedding_model TO {API}")
    op.execute(f"GRANT SELECT ON kb_passages TO {API}")
    op.execute(f"GRANT SELECT (id, api_key) ON embedding_model TO {EXECUTOR}")
    op.execute(f"GRANT SELECT ({SETTINGS}) ON embedding_model TO {GATEWAY}")
    op.execute(f"GRANT UPDATE ({STATE}) ON embedding_model TO {GATEWAY}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON kb_entries TO {GATEWAY}")
    op.execute(f"GRANT SELECT, INSERT ON kb_versions TO {GATEWAY}")
    op.execute(f"GRANT SELECT, INSERT, DELETE ON kb_entry_servers, kb_passages TO {GATEWAY}")
    _kind_check((*OLD_KINDS, "embedding-key"))


def downgrade() -> None:
    op.execute("DELETE FROM vault_openings WHERE kind = 'embedding-key'")
    _kind_check(OLD_KINDS)
    op.execute(f"REVOKE SELECT, INSERT, DELETE ON kb_entry_servers, kb_passages FROM {GATEWAY}")
    op.execute(f"REVOKE SELECT, INSERT ON kb_versions FROM {GATEWAY}")
    op.execute(f"REVOKE SELECT, INSERT, UPDATE ON kb_entries FROM {GATEWAY}")
    op.execute(f"REVOKE UPDATE ({STATE}) ON embedding_model FROM {GATEWAY}")
    op.execute(f"REVOKE SELECT ({SETTINGS}) ON embedding_model FROM {GATEWAY}")
    op.execute(f"REVOKE SELECT (id, api_key) ON embedding_model FROM {EXECUTOR}")
    op.execute(f"REVOKE SELECT ON kb_passages FROM {API}")
    op.execute(f"REVOKE SELECT, UPDATE ON embedding_model FROM {API}")
    op.drop_index("kb_entries_search_idx", table_name="kb_entries")
    op.drop_column("kb_entries", "search")
    op.add_column("kb_entries", sa.Column("embedding", VECTOR(), nullable=True))
    op.drop_table("kb_passages")
    op.drop_table("embedding_model")
