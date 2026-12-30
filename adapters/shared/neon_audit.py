"""AuditLog that inserts into `audit_log` in Neon, as the insert-only audit_writer role (ADR 0008).

Unlike usage rows, an audit row that isn't stored is an error the caller sees: `record` raises
AuditUnavailable, and an action whose `confirmed` row failed never runs. Errors are logged by type
only, never the row.
"""

import logging
from datetime import UTC, datetime

from adapters.shared.neon_connection import NeonConnection
from core.actions import AuditRecord, AuditUnavailable

logger = logging.getLogger(__name__)

INSERT = """
insert into audit_log (
    action_id, actor_sub, actor_tier, auth_time, tool, target, arguments_sha256, decision, reason,
    cloud, trace_id
) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""  # no RETURNING: audit_writer can't read rows back


class NeonAuditLog:
    def __init__(self, url: str, connect_timeout: int = 15) -> None:
        self._db = NeonConnection(url, connect_timeout)

    def record(self, record: AuditRecord) -> None:
        try:
            self._db.execute(
                INSERT,
                (
                    record.action_id,
                    record.actor_sub,
                    record.actor_tier,
                    datetime.fromtimestamp(record.auth_time, UTC),
                    record.tool,
                    record.target,
                    record.arguments_sha256,
                    record.decision,
                    record.reason,
                    record.cloud,
                    record.trace_id,
                ),
            )
        except Exception as exc:
            logger.warning("audit_write_failed type=%s", type(exc).__name__)
            raise AuditUnavailable() from None
