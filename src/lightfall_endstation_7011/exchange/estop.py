"""Emergency stop for the exchanger: one process-wide latch.

``trip()`` stops every registered axis at once and latches. While latched, the
commissioning session refuses every action, a running queue or sweep ends at its next
action, and ``CatalogIO.move`` refuses to start a move (and reports a move that was
interrupted as stopped by the emergency stop). Only ``reset()`` clears it, and only the
operator calls that (the Sample Transfer panel's Reset button): the agent tools can trip
the latch but never reset it.

Stoppers are callables that send a stop to hardware. They must not block: they run on
whatever thread trips the latch, which is usually the Qt main thread (the panel button).
Each one is called even if an earlier one raised.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from lightfall.utils.logging import logger


class EmergencyStopLatched(RuntimeError):
    """An action was attempted while the emergency stop is latched."""


@dataclass(frozen=True)
class EStopState:
    tripped: bool
    reason: str = ""
    source: str = ""
    t: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"tripped": self.tripped, "reason": self.reason, "source": self.source,
                "t": self.t}

    def message(self) -> str:
        if not self.tripped:
            return "emergency stop clear"
        who = f" by {self.source}" if self.source else ""
        why = f": {self.reason}" if self.reason else ""
        return (f"EMERGENCY STOP latched{who}{why}; the operator must reset it on the "
                "Sample Transfer panel before anything moves")


Listener = Callable[[EStopState, str], None]  # (state, event: "trip" | "reset")


class EmergencyStop:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = EStopState(tripped=False)
        self._stoppers: dict[str, Callable[[], Any]] = {}
        self._listeners: list[Listener] = []

    # --- registration ---------------------------------------------------------------

    def register_stopper(self, key: str, fn: Callable[[], Any]) -> None:
        """Add (or replace, by key) a callable that stops hardware."""
        with self._lock:
            self._stoppers[key] = fn

    def unregister_stopper(self, key: str) -> None:
        with self._lock:
            self._stoppers.pop(key, None)

    def add_listener(self, fn: Listener) -> None:
        with self._lock:
            if fn not in self._listeners:
                self._listeners.append(fn)

    def remove_listener(self, fn: Listener) -> None:
        with self._lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    # --- state ----------------------------------------------------------------------

    @property
    def tripped(self) -> bool:
        return self._state.tripped

    def state(self) -> EStopState:
        return self._state

    def check(self) -> None:
        """Raise EmergencyStopLatched when latched."""
        state = self._state
        if state.tripped:
            raise EmergencyStopLatched(state.message())

    def trip(self, reason: str = "", source: str = "") -> dict[str, Any]:
        """Stop every registered axis now and latch. Safe to call repeatedly: each call
        sends the stops again (a second press must still stop something that moved)."""
        with self._lock:
            if not self._state.tripped:
                self._state = EStopState(True, reason, source, time.time())
            stoppers = list(self._stoppers.items())
            listeners = list(self._listeners)
            state = self._state
        results: dict[str, str] = {}
        for key, fn in stoppers:
            try:
                fn()
                results[key] = "stop sent"
            except Exception as exc:  # noqa: BLE001 - every stopper must get its turn
                results[key] = f"FAILED: {exc}"
                logger.error("Emergency stop: stopper {} failed: {}", key, exc)
        logger.warning("EMERGENCY STOP ({}): {} | {}", source or "?", reason or "-", results)
        self._notify(listeners, state, "trip")
        return {**state.as_dict(), "stoppers": results}

    def reset(self, source: str = "") -> dict[str, Any]:
        with self._lock:
            was = self._state
            self._state = EStopState(tripped=False)
            listeners = list(self._listeners)
        if was.tripped:
            logger.warning("Emergency stop reset by {}", source or "?")
            self._notify(listeners, EStopState(False, was.reason, source, time.time()),
                         "reset")
        return {"tripped": False, "was": was.as_dict(), "reset_by": source}

    @staticmethod
    def _notify(listeners: list[Listener], state: EStopState, event: str) -> None:
        for fn in listeners:
            try:
                fn(state, event)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Emergency stop listener failed: {}", exc)


ESTOP = EmergencyStop()


def stop_device(dev: Any) -> None:
    """Send a stop to an ophyd positioner without waiting."""
    stop = getattr(dev, "stop", None)
    if stop is None:
        raise RuntimeError(f"{getattr(dev, 'name', dev)!r} has no stop()")
    try:
        stop(success=False)
    except TypeError:
        stop()
