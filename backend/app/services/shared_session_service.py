"""Shared session service for collaborative work."""

import asyncio
import logging
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional
import uuid

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.database.session import SessionLocal
from app.models.shared_session import SharedSession, SharedSessionMembership, WebSocketSession
from app.services.memory_service import MemoryService

logger = logging.getLogger(__name__)


def _is_not_expired(session: SharedSession, now_iso: str) -> bool:
    return session.expires_at is None or session.expires_at > now_iso


class SharedSessionService:
    """Service for managing shared sessions."""

    def __init__(self, memory_service: Optional[MemoryService] = None) -> None:
        self.memory_service = memory_service or MemoryService()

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
    # Session Management
    # ==========================================

    async def create_shared_session(
        self,
        owner_user_id: str,
        project_id: Optional[int] = None,
        session_name: str = "New Session",
        description: Optional[str] = None,
        permission: str = "read",
        expires_hours: Optional[int] = None
    ) -> SharedSession:
        """Create a new shared session."""
        session_id = f"session_{uuid.uuid4().hex[:16]}"
        now = datetime.now(timezone.utc).isoformat()

        expires_at = None
        if expires_hours is not None:
            expires_at = (datetime.now(timezone.utc) + timedelta(hours=expires_hours)).isoformat()

        def op(db: Session):
            session = SharedSession(
                session_id=session_id,
                owner_user_id=owner_user_id,
                project_id=project_id,
                session_name=session_name,
                description=description,
                permission=permission,
                expires_at=expires_at,
                is_active=True,
                access_count=0,
                created_at=now,
                updated_at=now,
                shared_with=[]
            )
            db.add(session)
            db.commit()
            db.refresh(session)
            logger.info(f"Created shared session: {session_id}")
            return session

        return await self._run_db(op)

    async def get_shared_session(self, session_id: str) -> Optional[SharedSession]:
        """Get an active, non-expired shared session by ID."""
        now = datetime.now(timezone.utc).isoformat()

        def op(db: Session):
            return db.execute(
                select(SharedSession).where(
                    SharedSession.session_id == session_id,
                    SharedSession.is_active == True,
                    or_(SharedSession.expires_at.is_(None), SharedSession.expires_at > now),
                )
            ).scalar_one_or_none()
        return await self._run_db(op)

    async def list_user_sessions(self, user_id: str) -> List[SharedSession]:
        """List active, non-expired sessions owned by or shared with a user."""
        now = datetime.now(timezone.utc).isoformat()

        def op(db: Session):
            rows = db.execute(
                select(SharedSession)
                .where(
                    SharedSession.is_active == True,
                    or_(SharedSession.expires_at.is_(None), SharedSession.expires_at > now),
                )
                .order_by(SharedSession.updated_at.desc())
            ).scalars().all()
            return [
                s for s in rows
                if s.owner_user_id == user_id or user_id in (s.shared_with or [])
            ]
        return await self._run_db(op)

    async def share_session(
        self,
        session_id: str,
        shared_with: List[str],
        permission: str = "read"
    ) -> SharedSession:
        """Share a session with other users and update its permission."""
        def op(db: Session):
            session = db.execute(
                select(SharedSession).where(SharedSession.session_id == session_id)
            ).scalar_one_or_none()

            if not session:
                raise ValueError(f"Session {session_id} not found")

            existing = list(session.shared_with or [])
            merged = list(dict.fromkeys([*existing, *shared_with]))
            session.shared_with = merged
            session.permission = permission
            session.updated_at = datetime.now(timezone.utc).isoformat()

            db.commit()
            db.refresh(session)
            return session

        return await self._run_db(op)

    async def unshare_session(self, session_id: str, user_id: str) -> bool:
        """Remove a user from a shared session."""
        def op(db: Session):
            session = db.execute(
                select(SharedSession).where(SharedSession.session_id == session_id)
            ).scalar_one_or_none()

            if not session:
                return False

            existing = list(session.shared_with or [])
            if user_id in existing:
                session.shared_with = [u for u in existing if u != user_id]
                session.updated_at = datetime.now(timezone.utc).isoformat()
                db.commit()

            return True

        return await self._run_db(op)

    async def end_shared_session(self, session_id: str) -> bool:
        """End a shared session."""
        def op(db: Session):
            session = db.execute(
                select(SharedSession).where(SharedSession.session_id == session_id)
            ).scalar_one_or_none()

            if not session:
                return False

            session.is_active = False
            session.updated_at = datetime.now(timezone.utc).isoformat()
            db.commit()
            return True

        return await self._run_db(op)

    # ==========================================
    # Session Membership
    # ==========================================

    async def join_session(
        self,
        session_id: str,
        user_id: str,
        role: str = "viewer"
    ) -> SharedSessionMembership:
        """Join an active, non-expired shared session."""
        now = datetime.now(timezone.utc).isoformat()

        def op(db: Session):
            session = db.execute(
                select(SharedSession).where(SharedSession.session_id == session_id)
            ).scalar_one_or_none()

            if not session or not session.is_active or not _is_not_expired(session, now):
                raise ValueError(f"Session {session_id} not available")

            if session.owner_user_id != user_id and user_id not in (session.shared_with or []):
                raise ValueError("Access denied")

            existing = db.execute(
                select(SharedSessionMembership).where(
                    SharedSessionMembership.session_id == session_id,
                    SharedSessionMembership.user_id == user_id
                )
            ).scalar_one_or_none()

            if existing:
                return existing

            membership = SharedSessionMembership(
                session_id=session_id,
                user_id=user_id,
                role=role,
                joined_at=now
            )
            db.add(membership)
            db.commit()
            db.refresh(membership)
            return membership

        return await self._run_db(op)

    async def get_session_members(self, session_id: str) -> List[Dict[str, Any]]:
        """Get all members of a session."""
        def op(db: Session):
            memberships = db.execute(
                select(SharedSessionMembership).where(
                    SharedSessionMembership.session_id == session_id
                )
            ).scalars().all()

            return [
                {
                    "user_id": m.user_id,
                    "role": m.role,
                    "joined_at": m.joined_at,
                    "activities": m.activities,
                    "last_seen": m.last_seen
                }
                for m in memberships
            ]
        return await self._run_db(op)

    async def leave_session(self, session_id: str, user_id: str) -> bool:
        """Leave a session."""
        def op(db: Session):
            membership = db.execute(
                select(SharedSessionMembership).where(
                    SharedSessionMembership.session_id == session_id,
                    SharedSessionMembership.user_id == user_id
                )
            ).scalar_one_or_none()

            if not membership:
                return False

            db.delete(membership)
            db.commit()
            return True

        return await self._run_db(op)

    # ==========================================
    # WebSocket Session Tracking
    # ==========================================

    async def create_websocket_session(
        self,
        session_id: str,
        user_id: str,
        channels: Optional[List[str]] = None
    ) -> WebSocketSession:
        """Create a WebSocket session record."""
        ws_id = f"ws_{uuid.uuid4().hex[:16]}"
        now = datetime.now(timezone.utc).isoformat()

        def op(db: Session):
            record = WebSocketSession(
                session_id=session_id,
                connection_id=ws_id,
                user_id=user_id,
                connected_at=now,
                last_ping=now,
                is_active=True,
                channels=list(channels or [])
            )
            db.add(record)
            db.commit()
            db.refresh(record)
            return record

        return await self._run_db(op)

    async def update_websocket_session(self, connection_id: str, **updates) -> Optional[WebSocketSession]:
        """Update a WebSocket session."""
        def op(db: Session):
            record = db.execute(
                select(WebSocketSession).where(WebSocketSession.connection_id == connection_id)
            ).scalar_one_or_none()

            if not record:
                return None

            for key, value in updates.items():
                setattr(record, key, value)

            db.commit()
            db.refresh(record)
            return record

        return await self._run_db(op)

    async def get_active_websocket_sessions(self, session_id: str) -> List[WebSocketSession]:
        """Get all active WebSocket sessions for a session."""
        def op(db: Session):
            return db.execute(
                select(WebSocketSession).where(
                    WebSocketSession.session_id == session_id,
                    WebSocketSession.is_active == True
                )
            ).scalars().all()
        return await self._run_db(op)

    async def end_websocket_session(self, connection_id: str) -> bool:
        """End a WebSocket session."""
        def op(db: Session):
            record = db.execute(
                select(WebSocketSession).where(WebSocketSession.connection_id == connection_id)
            ).scalar_one_or_none()

            if not record:
                return False

            record.is_active = False
            db.commit()
            return True

        return await self._run_db(op)

    # ==========================================
    # Access Tracking
    # ==========================================

    def record_session_access(self, session_id: str, user_id: str) -> None:
        """Atomically record a session access."""
        now = datetime.now(timezone.utc).isoformat()

        def op(db: Session):
            db.execute(
                update(SharedSession)
                .where(SharedSession.session_id == session_id)
                .values(
                    access_count=SharedSession.access_count + 1,
                    last_accessed=now,
                )
            )
            db.commit()

        self._with_db(op)


# Global singleton
_shared_session_service: Optional[SharedSessionService] = None


def get_shared_session_service() -> SharedSessionService:
    """Get the global shared session service."""
    global _shared_session_service
    if _shared_session_service is None:
        _shared_session_service = SharedSessionService()
    return _shared_session_service
