"""Coordinate server-side baseline selection without changing storage contracts."""
import logging
from threading import Lock

from .baseline_score import Snapshot, select_baseline
from .selection import load_map


logger = logging.getLogger("uvicorn.error")


class BaselineHistoryChanged(Exception):
    """The history or baseline changed while selection was in progress."""


class AutoBaselineService:
    def __init__(self, store):
        self._store = store
        # The API runs a single worker. Serialize this process's selection jobs.
        self._lock = Lock()
        self._queue_lock = Lock()
        self._pending_users: set[str] = set()
        self._worker_active = False

    def select_and_update(self, user_id):
        with self._lock:
            selection = load_map()
            history = self._store.history(user_id)
            if history is None:
                return "user_missing", None, None
            snapshots = []
            for item in history.measurements:
                measurement = self._store.get_measurement(
                    user_id, item.measurement_id, selected_ids=list(selection.labels)
                )
                if measurement is None:
                    raise BaselineHistoryChanged()
                snapshots.append(Snapshot(measurement.measurement_id, measurement.user_id,
                                          measurement.captured_at, measurement.features))
            selected = select_baseline(snapshots, selection)
            if selected is None:
                return "no_candidate", None, None
            # Do not knowingly overwrite a change made while snapshots were read.
            if self._store.history(user_id) != history:
                raise BaselineHistoryChanged()
            status, tag = self._store.set_baseline_v3(user_id, selected.measurement_id)
            if status != "ok":
                raise BaselineHistoryChanged()
            return "ok", selected.measurement_id, tag

    def update_after_response(self, user_id):
        # Coalesce requests while the worker is active instead of blocking many
        # response threads on the selection lock. A later request requeues a user.
        with self._queue_lock:
            self._pending_users.add(user_id)
            if self._worker_active:
                return
            self._worker_active = True
        while True:
            with self._queue_lock:
                if not self._pending_users:
                    self._worker_active = False
                    return
                pending_user = self._pending_users.pop()
            try:
                status, _, _ = self.select_and_update(pending_user)
                if status != "ok":
                    logger.info("auto_baseline status=%s", status)
            except Exception as exc:
                # The response was already sent; keep the previous baseline.
                logger.warning("auto_baseline failed=%s", type(exc).__name__)
