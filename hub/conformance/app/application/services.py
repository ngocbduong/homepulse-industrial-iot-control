from __future__ import annotations

from datetime import timedelta

from ..process import hub

TELEMETRY_KEPT_FOR = timedelta(days=7)


def purge_old_telemetry(store) -> int:
    return hub.do("purge", batch=store.PURGE_BATCH)
