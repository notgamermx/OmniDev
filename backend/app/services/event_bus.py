"""Event bus for application events and messaging."""
import asyncio
import inspect
import logging
from typing import Callable, Dict, List

logger = logging.getLogger(__name__)


class EventBus:
    """Simple async event bus for decoupled event publishing and subscription."""

    def __init__(self) -> None:
        self._handlers: Dict[str, List[Callable]] = {}
        self._pattern_handlers: Dict[str, List[Callable]] = {}
        self._lock = asyncio.Lock()

    async def subscribe(self, event_type: str, handler: Callable[[dict], object]) -> None:
        """Subscribe a handler to an event type."""
        async with self._lock:
            handlers = self._handlers.setdefault(event_type, [])
            if handler not in handlers:
                handlers.append(handler)
                logger.debug(f"Subscribed handler to event: {event_type}")

    async def unsubscribe(self, event_type: str, handler: Callable[[dict], object]) -> None:
        """Unsubscribe a handler from an event type."""
        async with self._lock:
            if event_type in self._handlers:
                remaining = [h for h in self._handlers[event_type] if h != handler]
                if remaining:
                    self._handlers[event_type] = remaining
                else:
                    self._handlers.pop(event_type, None)
                logger.debug(f"Unsubscribed handler from event: {event_type}")

    async def subscribe_pattern(self, pattern: str, handler: Callable[[dict], object]) -> None:
        """Subscribe a handler to events matching a pattern (substring)."""
        async with self._lock:
            handlers = self._pattern_handlers.setdefault(pattern, [])
            if handler not in handlers:
                handlers.append(handler)
                logger.debug(f"Subscribed pattern handler for: {pattern}")

    async def unsubscribe_pattern(self, pattern: str, handler: Callable[[dict], object]) -> None:
        """Unsubscribe a handler from a pattern."""
        async with self._lock:
            if pattern in self._pattern_handlers:
                remaining = [h for h in self._pattern_handlers[pattern] if h != handler]
                if remaining:
                    self._pattern_handlers[pattern] = remaining
                else:
                    self._pattern_handlers.pop(pattern, None)
                logger.debug(f"Unsubscribed pattern handler for: {pattern}")

    async def publish(self, event_type: str, payload: dict) -> None:
        """Publish an event to all matching direct and pattern handlers."""
        async with self._lock:
            matched: List[Callable] = []
            seen: set[int] = set()
            for handler in self._handlers.get(event_type, []):
                if id(handler) not in seen:
                    seen.add(id(handler))
                    matched.append(handler)
            for pattern, handlers in self._pattern_handlers.items():
                if pattern in event_type:
                    for handler in handlers:
                        if id(handler) not in seen:
                            seen.add(id(handler))
                            matched.append(handler)

        if not matched:
            return

        async def _invoke(handler: Callable) -> None:
            result = handler(payload)
            if inspect.isawaitable(result):
                await result

        outcomes = await asyncio.gather(
            *(_invoke(h) for h in matched),
            return_exceptions=True,
        )
        for outcome in outcomes:
            if isinstance(outcome, Exception):
                logger.warning("EventBus handler error for %s: %s", event_type, outcome)

    def get_subscribers(self, event_type: str) -> List[Callable]:
        """Get a copy of all handlers subscribed to an event type."""
        return list(self._handlers.get(event_type, []))

    def get_pattern_subscribers(self, pattern: str) -> List[Callable]:
        """Get a copy of all pattern handlers matching a pattern."""
        return list(self._pattern_handlers.get(pattern, []))
