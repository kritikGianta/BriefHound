"""A thin, UI-agnostic driver around the compiled graph.

It turns LangGraph stream chunks into plain JSON-friendly events (step, progress, interrupt,
complete, error) used by both the CLI and the web API, and serialises access per thread so the same run
cannot be resumed twice concurrently.
"""

import logging
import threading
import uuid
from collections.abc import Iterator
from typing import Any

from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from briefhound.schemas import RunEvent

log = logging.getLogger(__name__)

Event = dict[str, Any]


class AgentRunner:
    def __init__(self, graph: CompiledStateGraph, max_concurrency: int = 4):
        self.graph = graph
        self.max_concurrency = max_concurrency
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def config(self, thread_id: str, user_id: str = "anonymous") -> dict:
        return {
            "configurable": {"thread_id": thread_id, "user_id": user_id},
            "max_concurrency": self.max_concurrency,
            "recursion_limit": 60,
        }

    def _lock(self, thread_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(thread_id, threading.Lock())

    def start(
        self,
        request_text: str,
        user_id: str = "anonymous",
        thread_id: str | None = None,
        review_plan: bool = False,
    ) -> tuple[str, Iterator[Event]]:
        thread_id = thread_id or uuid.uuid4().hex
        payload = {"request_text": request_text.strip(), "review_plan": review_plan}
        return thread_id, self._stream(payload, thread_id, user_id)

    def resume(self, thread_id: str, answer: Any, user_id: str = "anonymous") -> Iterator[Event]:
        snapshot = self.snapshot(thread_id, user_id)
        if snapshot["status"] != "awaiting_input":
            raise ValueError(
                f"run {thread_id} is not waiting for input (status: {snapshot['status']})"
            )
        return self._stream(Command(resume=answer), thread_id, user_id)

    def _stream(self, payload: Any, thread_id: str, user_id: str) -> Iterator[Event]:
        lock = self._lock(thread_id)
        config = self.config(thread_id, user_id)
        if not lock.acquire(blocking=False):
            yield {
                "type": "error",
                "thread_id": thread_id,
                "message": "This run is already in progress.",
            }
            return
        try:
            yield {"type": "started", "thread_id": thread_id}
            for chunk in self.graph.stream(payload, config, stream_mode="updates"):
                for node, update in chunk.items():
                    if node == "__interrupt__":
                        for item in update:
                            yield {"type": "interrupt", "thread_id": thread_id, **item.value}
                        continue
                    # One step event per finished graph node (named as in the StateGraph), so a
                    # client can draw the run on the graph; progress events carry the details.
                    yield {"type": "step", "node": node}
                    if isinstance(update, dict):
                        for event in update.get("run_log", []):
                            yield _progress(event)
            snapshot = self.snapshot(thread_id, user_id)
            if snapshot["status"] == "complete":
                yield {
                    "type": "complete",
                    "thread_id": thread_id,
                    "brief": snapshot["brief"],
                    "markdown": snapshot["markdown"],
                }
        except Exception:  # noqa: BLE001 - surface any failure as an event, keep the server up
            log.exception("Run %s failed", thread_id)
            yield {
                "type": "error",
                "thread_id": thread_id,
                "message": "The agent hit an unexpected error. Details are in the server log.",
            }
        finally:
            lock.release()

    def history(self, user_id: str, limit: int = 20) -> list[Event]:
        """The user's most recent runs, newest first, summarised for a list view.

        Every checkpoint carries the run's user_id in its metadata, so the checkpointer can be
        filtered by user. Only the newest checkpoint of each thread is kept.
        """
        checkpointer = self.graph.checkpointer
        if checkpointer is None or isinstance(checkpointer, bool):
            return []
        latest: dict[str, str] = {}
        for item in checkpointer.list(None, filter={"user_id": user_id}):
            thread_id = item.config["configurable"]["thread_id"]
            ts = item.checkpoint.get("ts", "")
            if ts > latest.get(thread_id, ""):
                latest[thread_id] = ts
        newest = sorted(latest, key=latest.__getitem__, reverse=True)[:limit]
        runs = []
        for thread_id in newest:
            snap = self.snapshot(thread_id, user_id)
            brief = snap.get("brief") or {}
            runs.append(
                {
                    "thread_id": thread_id,
                    "status": snap["status"],
                    "request": snap.get("request_text"),
                    "role": brief.get("role"),
                    "location": brief.get("location"),
                    "hiring_outlook": brief.get("hiring_outlook"),
                    "postings": (brief.get("metrics") or {}).get("relevant_postings"),
                    "updated_at": latest[thread_id],
                }
            )
        return runs

    def snapshot(self, thread_id: str, user_id: str = "anonymous") -> Event:
        state = self.graph.get_state(self.config(thread_id, user_id))
        values = state.values or {}
        result: Event = {
            "thread_id": thread_id,
            "request_text": values.get("request_text"),
            "next": list(state.next),
            "log": [_progress(e) for e in values.get("run_log", [])],
        }
        if not values:
            return {**result, "status": "not_found"}
        if state.interrupts:
            return {**result, "status": "awaiting_input", "interrupt": state.interrupts[0].value}
        brief = values.get("brief")
        if brief is not None:
            return {
                **result,
                "status": "complete",
                "brief": brief.model_dump(mode="json"),
                "markdown": values.get("brief_markdown"),
            }
        return {**result, "status": "running" if state.next else "incomplete"}


def _progress(event: RunEvent) -> Event:
    return {
        "type": "progress",
        "node": event.node,
        "message": event.message,
        "level": event.level,
        "model": event.model,
    }
