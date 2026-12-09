"""Background task manager for managing async tasks."""

import asyncio
import inspect
import logging
import uuid
from collections import OrderedDict
from typing import Dict, Any, Optional, Callable, Coroutine

logger = logging.getLogger(__name__)

MAX_COMPLETED_TASKS = 1000


class BackgroundTaskManager:
    """Manages background async tasks with lifecycle tracking."""

    def __init__(self, max_completed: int = MAX_COMPLETED_TASKS) -> None:
        self._tasks: Dict[str, asyncio.Task] = {}
        self._results: OrderedDict[str, Any] = OrderedDict()
        self._lock = asyncio.Lock()
        self._states: OrderedDict[str, str] = OrderedDict()
        self._max_completed = max(10, max_completed)

    def _prune_completed_unlocked(self) -> None:
        completed_ids = [
            tid for tid, state in self._states.items() if state != "running" and tid not in self._tasks
        ]
        overflow = len(completed_ids) - self._max_completed
        for tid in completed_ids[: max(0, overflow)]:
            self._states.pop(tid, None)
            self._results.pop(tid, None)

    async def submit(
        self,
        name: str,
        coro: Coroutine,
        callback: Optional[Callable[[Any], Any]] = None,
    ) -> str:
        """Submit a background task and return its ID."""
        async with self._lock:
            task_id = str(uuid.uuid4())
            started = False

            async def run():
                nonlocal started
                started = True
                await self._run_task(task_id, name, coro, callback)

            def finished(task: asyncio.Task):
                # A task cancelled before its first turn never enters the runner.
                if not started:
                    coro.close()
                self._tasks.pop(task_id, None)
                if task.cancelled():
                    self._states[task_id] = "cancelled"
                    self._results[task_id] = {"cancelled": True}
                self._prune_completed_unlocked()

            task = asyncio.create_task(run(), name=name)
            task.add_done_callback(finished)
            self._states[task_id] = "running"
            self._tasks[task_id] = task
            self._prune_completed_unlocked()
            logger.info(f"Submitted background task: {task_id} - {name}")
            return task_id

    async def _run_task(
        self,
        task_id: str,
        name: str,
        coro: Coroutine,
        callback: Optional[Callable[[Any], Any]],
    ) -> None:
        """Run a background task with error handling and result capture."""
        try:
            result = await coro
        except asyncio.CancelledError:
            async with self._lock:
                self._states[task_id] = "cancelled"
                self._results[task_id] = {"cancelled": True}
            raise
        except Exception as e:
            async with self._lock:
                self._states[task_id] = "failed"
                self._results[task_id] = {"error": str(e), "type": type(e).__name__}
            logger.error(f"Background task failed: {task_id} - {name}: {e}")
            return

        async with self._lock:
            self._results[task_id] = result
            self._states[task_id] = "completed"
        if callback:
            try:
                cb_result = callback(result)
                if inspect.isawaitable(cb_result):
                    await cb_result
            except Exception as cb_exc:
                logger.warning(f"Background task callback failed for {task_id} - {name}: {cb_exc}")
        logger.debug(f"Background task completed: {task_id} - {name}")

    async def get_result(self, task_id: str) -> Optional[Any]:
        """Get the result of a completed task."""
        async with self._lock:
            return self._results.get(task_id)

    async def cancel(self, task_id: str) -> bool:
        """Cancel a background task."""
        async with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task.done():
                return False
            task.cancel()
        # Await cleanup without holding the lock needed by other callers.
        await asyncio.gather(task, return_exceptions=True)
        logger.info(f"Cancelled background task: {task_id}")
        return True

    async def list_tasks(self) -> Dict[str, str]:
        """List submitted tasks, including completed and cancelled tasks."""
        async with self._lock:
            return dict(self._states)

    async def shutdown(self) -> None:
        """Cancel and drain all active background tasks."""
        async with self._lock:
            active = [t for t in self._tasks.values() if not t.done()]
            for task in active:
                task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)


_background_task_manager: Optional[BackgroundTaskManager] = None


def get_background_task_manager() -> BackgroundTaskManager:
    global _background_task_manager
    if _background_task_manager is None:
        _background_task_manager = BackgroundTaskManager()
    return _background_task_manager
