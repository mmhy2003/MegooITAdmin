"""Every model module is imported here, so that Alembic sees all tables on Base.metadata."""

import app.access.models  # noqa: F401
import app.agents.models  # noqa: F401
import app.alerts.models  # noqa: F401
import app.approvals.models  # noqa: F401
import app.audit.models  # noqa: F401
import app.auth.models  # noqa: F401
import app.checks.models  # noqa: F401
import app.decision.models  # noqa: F401
import app.desktop.models  # noqa: F401
import app.embedding.models  # noqa: F401
import app.inventory.models  # noqa: F401
import app.kb.models  # noqa: F401
import app.logs.models  # noqa: F401
import app.metrics.models  # noqa: F401
import app.notify.models  # noqa: F401
import app.processes.models  # noqa: F401
import app.remote.models  # noqa: F401
import app.search.models  # noqa: F401
import app.users.models  # noqa: F401
import app.vault.models  # noqa: F401
