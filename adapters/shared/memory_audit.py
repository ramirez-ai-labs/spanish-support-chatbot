"""AuditLog in memory, for tests and local runs. `fail` makes every write fail, as a test needs."""

import threading

from core.actions import AuditRecord, AuditUnavailable


class MemoryAuditLog:
    def __init__(self) -> None:
        self.records: list[AuditRecord] = []
        self.fail = False
        self._lock = threading.Lock()

    def record(self, record: AuditRecord) -> None:
        if self.fail:
            raise AuditUnavailable()
        with self._lock:
            self.records.append(record)
