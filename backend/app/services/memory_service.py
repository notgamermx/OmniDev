"""Memory service for session, project, and preference storage."""

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import desc, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.database.session import SessionLocal
from app.models.memory import (
    SessionMemory,
    ProjectMemory,
    LongTermPreference,
    ContextRetrieval,
    ProjectUnderstanding,
)

logger = logging.getLogger(__name__)


def _escape_like(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class MemoryService:
    """Service for managing session, project, and preference memory."""

    def __init__(self) -> None:
        self._session_id: Optional[str] = None

    def set_session(self, session_id: str) -> None:
        """Set the current session ID for memory operations."""
        self._session_id = session_id

    def get_session_id(self) -> str:
        """Get or create session ID."""
        if self._session_id is None:
            self._session_id = str(uuid.uuid4())
        return self._session_id

    def _with_db(self, operation):
        """Execute an operation with a database session."""
        db = SessionLocal()
        try:
            return operation(db)
        finally:
            db.close()

    async def _run_db(self, operation):
        return await asyncio.to_thread(self._with_db, operation)

    # ==========================================
    # SESSION MEMORY (transient, per-session)
    # ==========================================

    async def set_session_memory(
        self,
        key: str,
        value: Optional[str] = None,
        data: Optional[dict] = None,
        session_id: Optional[str] = None
    ) -> SessionMemory:
        """Set a session-level memory value atomically."""
        sid = session_id or self.get_session_id()
        now = datetime.now(timezone.utc).isoformat()

        def op(db: Session):
            stmt = sqlite_insert(SessionMemory).values(
                session_id=sid,
                key=key,
                value=value,
                data=data,
                created_at=now,
                updated_at=now,
            ).on_conflict_do_update(
                index_elements=["session_id", "key"],
                set_={"value": value, "data": data, "updated_at": now},
            )
            db.execute(stmt)
            db.commit()
            return db.execute(
                select(SessionMemory).where(
                    SessionMemory.session_id == sid,
                    SessionMemory.key == key,
                )
            ).scalar_one()

        return await self._run_db(op)

    async def get_session_memory(
        self,
        key: str,
        session_id: Optional[str] = None
    ) -> Optional[SessionMemory]:
        """Get a session-level memory value."""
        sid = session_id or self.get_session_id()

        def op(db: Session):
            return db.execute(
                select(SessionMemory).where(
                    SessionMemory.session_id == sid,
                    SessionMemory.key == key
                )
            ).scalar_one_or_none()

        return await self._run_db(op)

    async def list_session_memories(
        self,
        session_id: Optional[str] = None
    ) -> List[SessionMemory]:
        """List all memories for a session."""
        sid = session_id or self.get_session_id()

        def op(db: Session):
            return db.execute(
                select(SessionMemory)
                .where(SessionMemory.session_id == sid)
                .order_by(desc(SessionMemory.updated_at))
            ).scalars().all()

        return await self._run_db(op)

    async def delete_session_memory(
        self,
        key: str,
        session_id: Optional[str] = None
    ) -> bool:
        """Delete a session-level memory."""
        sid = session_id or self.get_session_id()

        def op(db: Session):
            memory = db.execute(
                select(SessionMemory).where(
                    SessionMemory.session_id == sid,
                    SessionMemory.key == key
                )
            ).scalar_one_or_none()

            if not memory:
                return False

            db.delete(memory)
            db.commit()
            return True

        return await self._run_db(op)

    # ==========================================
    # PROJECT MEMORY
    # ==========================================

    async def set_project_memory(
        self,
        project_id: int,
        key: str,
        value: Optional[str] = None,
        data: Optional[dict] = None,
        importance: int = 0
    ) -> ProjectMemory:
        """Set a project-level memory value atomically."""
        now = datetime.now(timezone.utc).isoformat()
        clamped_importance = max(0, min(100, int(importance)))

        def op(db: Session):
            stmt = sqlite_insert(ProjectMemory).values(
                project_id=project_id,
                key=key,
                value=value,
                data=data,
                importance=clamped_importance,
                created_at=now,
                updated_at=now,
            ).on_conflict_do_update(
                index_elements=["project_id", "key"],
                set_={
                    "value": value,
                    "data": data,
                    "importance": clamped_importance,
                    "updated_at": now,
                },
            )
            db.execute(stmt)
            db.commit()
            return db.execute(
                select(ProjectMemory).where(
                    ProjectMemory.project_id == project_id,
                    ProjectMemory.key == key,
                )
            ).scalar_one()

        return await self._run_db(op)

    async def get_project_memory(
        self,
        project_id: int,
        key: str
    ) -> Optional[ProjectMemory]:
        """Get a project-level memory value."""
        def op(db: Session):
            return db.execute(
                select(ProjectMemory).where(
                    ProjectMemory.project_id == project_id,
                    ProjectMemory.key == key
                )
            ).scalar_one_or_none()

        return await self._run_db(op)

    async def get_project_memories_by_prefix(
        self,
        project_id: int,
        prefix: str
    ) -> List[ProjectMemory]:
        """Get all project memories with keys starting with prefix."""
        escaped = _escape_like(prefix)

        def op(db: Session):
            return db.execute(
                select(ProjectMemory).where(
                    ProjectMemory.project_id == project_id,
                    ProjectMemory.key.like(f"{escaped}%", escape="\\")
                ).order_by(desc(ProjectMemory.importance), desc(ProjectMemory.updated_at))
            ).scalars().all()

        return await self._run_db(op)

    async def list_project_memories(
        self,
        project_id: int,
        limit: Optional[int] = None,
    ) -> List[ProjectMemory]:
        """List project memories ordered by importance and recency."""
        def op(db: Session):
            query = (
                select(ProjectMemory)
                .where(ProjectMemory.project_id == project_id)
                .order_by(desc(ProjectMemory.importance), desc(ProjectMemory.updated_at))
            )
            if limit is not None:
                query = query.limit(limit)
            return db.execute(query).scalars().all()

        return await self._run_db(op)

    async def count_project_memories_by_project(self) -> Dict[int, int]:
        """Count memories per project in a single aggregated query."""
        def op(db: Session):
            rows = db.execute(
                select(ProjectMemory.project_id, func.count(ProjectMemory.id))
                .group_by(ProjectMemory.project_id)
            ).all()
            return {int(pid): int(count) for pid, count in rows}

        return await self._run_db(op)

    async def delete_project_memory(
        self,
        project_id: int,
        key: str
    ) -> bool:
        """Delete a project-level memory."""
        def op(db: Session):
            memory = db.execute(
                select(ProjectMemory).where(
                    ProjectMemory.project_id == project_id,
                    ProjectMemory.key == key
                )
            ).scalar_one_or_none()

            if not memory:
                return False

            db.delete(memory)
            db.commit()
            return True

        return await self._run_db(op)

    # ==========================================
    # LONG-TERM PREFERENCES
    # ==========================================

    async def set_preference(
        self,
        user_id: str,
        category: str,
        key: str,
        value: Optional[str] = None,
        data: Optional[dict] = None,
        scope: str = "global"
    ) -> LongTermPreference:
        """Set a long-term preference atomically."""
        now = datetime.now(timezone.utc).isoformat()

        def op(db: Session):
            stmt = sqlite_insert(LongTermPreference).values(
                user_id=user_id,
                category=category,
                key=key,
                value=value,
                data=data,
                scope=scope,
                created_at=now,
                updated_at=now,
            ).on_conflict_do_update(
                index_elements=["user_id", "category", "key"],
                set_={
                    "value": value,
                    "data": data,
                    "scope": scope,
                    "updated_at": now,
                },
            )
            db.execute(stmt)
            db.commit()
            return db.execute(
                select(LongTermPreference).where(
                    LongTermPreference.user_id == user_id,
                    LongTermPreference.category == category,
                    LongTermPreference.key == key,
                )
            ).scalar_one()

        return await self._run_db(op)

    async def get_preference(
        self,
        user_id: str,
        category: str,
        key: str
    ) -> Optional[LongTermPreference]:
        """Get a long-term preference."""
        def op(db: Session):
            return db.execute(
                select(LongTermPreference).where(
                    LongTermPreference.user_id == user_id,
                    LongTermPreference.category == category,
                    LongTermPreference.key == key
                )
            ).scalar_one_or_none()

        return await self._run_db(op)

    async def list_preferences(
        self,
        user_id: str,
        category: Optional[str] = None,
        scope: Optional[str] = None
    ) -> List[LongTermPreference]:
        """List preferences with optional filtering."""
        def op(db: Session):
            query = select(LongTermPreference).where(LongTermPreference.user_id == user_id)
            if category:
                query = query.where(LongTermPreference.category == category)
            if scope:
                query = query.where(LongTermPreference.scope == scope)
            return db.execute(query.order_by(LongTermPreference.category, LongTermPreference.key)).scalars().all()

        return await self._run_db(op)

    async def delete_preference(
        self,
        user_id: str,
        category: str,
        key: str
    ) -> bool:
        """Delete a preference."""
        def op(db: Session):
            pref = db.execute(
                select(LongTermPreference).where(
                    LongTermPreference.user_id == user_id,
                    LongTermPreference.category == category,
                    LongTermPreference.key == key
                )
            ).scalar_one_or_none()

            if not pref:
                return False

            db.delete(pref)
            db.commit()
            return True

        return await self._run_db(op)

    # ==========================================
    # CONTEXT RETRIEVAL
    # ==========================================

    async def record_context_retrieval(
        self,
        query: str,
        results: dict,
        similarity: Optional[float] = None,
        session_id: Optional[str] = None
    ) -> ContextRetrieval:
        """Record a context retrieval for future learning."""
        sid = session_id or self.get_session_id()
        now = datetime.now(timezone.utc).isoformat()

        def op(db: Session):
            record = ContextRetrieval(
                session_id=sid,
                query=query,
                results=results,
                similarity=str(similarity) if similarity is not None else None,
                created_at=now
            )
            db.add(record)
            db.commit()
            db.refresh(record)
            return record

        return await self._run_db(op)

    async def get_recent_context_retrievals(
        self,
        session_id: Optional[str] = None,
        limit: int = 10,
        used_only: bool = False
    ) -> List[ContextRetrieval]:
        """Get recent context retrievals."""
        sid = session_id or self.get_session_id()

        def op(db: Session):
            query = select(ContextRetrieval).where(ContextRetrieval.session_id == sid)
            if used_only:
                query = query.where(ContextRetrieval.used == True)
            return db.execute(query.order_by(desc(ContextRetrieval.created_at)).limit(limit)).scalars().all()

        return await self._run_db(op)

    async def mark_retrieval_as_used(self, retrieval_id: int) -> bool:
        """Mark a retrieval as having been used."""
        def op(db: Session):
            record = db.execute(select(ContextRetrieval).where(ContextRetrieval.id == retrieval_id)).scalar_one_or_none()
            if not record:
                return False
            record.used = True
            db.commit()
            return True

        return await self._run_db(op)

    # ==========================================
    # PROJECT UNDERSTANDING
    # ==========================================

    async def set_project_understanding(
        self,
        project_id: int,
        understanding: dict,
        update_reason: Optional[str] = None
    ) -> ProjectUnderstanding:
        """Set the structured understanding of a project atomically."""
        now = datetime.now(timezone.utc).isoformat()
        trimmed_reason = update_reason[:256] if update_reason else None

        def op(db: Session):
            stmt = sqlite_insert(ProjectUnderstanding).values(
                project_id=project_id,
                understanding=understanding,
                last_updated=now,
                update_reason=trimmed_reason,
            ).on_conflict_do_update(
                index_elements=["project_id"],
                set_={
                    "understanding": understanding,
                    "last_updated": now,
                    "update_reason": trimmed_reason,
                },
            )
            db.execute(stmt)
            db.commit()
            return db.execute(
                select(ProjectUnderstanding).where(ProjectUnderstanding.project_id == project_id)
            ).scalar_one()

        return await self._run_db(op)

    async def get_project_understanding(
        self,
        project_id: int
    ) -> Optional[ProjectUnderstanding]:
        """Get the structured understanding of a project."""
        def op(db: Session):
            return db.execute(
                select(ProjectUnderstanding).where(ProjectUnderstanding.project_id == project_id)
            ).scalar_one_or_none()

        return await self._run_db(op)

    async def update_project_understanding(
        self,
        project_id: int,
        updates: dict,
        update_reason: str
    ) -> Optional[ProjectUnderstanding]:
        """Update specific aspects of project understanding."""
        def op(db: Session):
            pu = db.execute(
                select(ProjectUnderstanding).where(ProjectUnderstanding.project_id == project_id)
            ).scalar_one_or_none()

            if not pu:
                return None

            current = pu.understanding if isinstance(pu.understanding, dict) else {}
            pu.understanding = {**current, **updates}

            pu.last_updated = datetime.now(timezone.utc).isoformat()
            if pu.update_reason:
                combined = f"{pu.update_reason}; {update_reason}"
                pu.update_reason = combined[-256:]
            else:
                pu.update_reason = update_reason[:256]

            db.commit()
            db.refresh(pu)
            return pu

        return await self._run_db(op)

    # ==========================================
    # UTILITY: AI-driven memory operations
    # ==========================================

    async def recall_project_context(
        self,
        project_id: int,
        query: str,
        max_items: int = 10
    ) -> Dict[str, Any]:
        """AI-powered context recall for a project."""
        clamped_max = max(1, min(100, int(max_items)))
        memories = await self.list_project_memories(project_id)

        query_lower = query.lower()
        scored = []

        for mem in memories:
            score = 0
            if mem.key and query_lower in mem.key.lower():
                score += 2
            if mem.data:
                data_str = json.dumps(mem.data).lower()
                if query_lower in data_str:
                    score += 1
            if mem.importance:
                score += mem.importance * 0.5
            if mem.value:
                value_lower = mem.value.lower() if isinstance(mem.value, str) else ""
                if query_lower in value_lower:
                    score += 1

            if score > 0:
                scored.append((score, mem))

        scored.sort(key=lambda x: x[0], reverse=True)
        top_memories = [mem for _, mem in scored[:clamped_max]]

        return {
            "project_id": project_id,
            "query": query,
            "results": [
                {
                    "key": m.key,
                    "value": m.value,
                    "data": m.data,
                    "importance": m.importance,
                }
                for m in top_memories
            ],
            "count": len(top_memories)
        }


# Global singleton
_memory_service: Optional[MemoryService] = None


def get_memory_service() -> MemoryService:
    """Get the global memory service instance."""
    global _memory_service
    if _memory_service is None:
        _memory_service = MemoryService()
    return _memory_service
