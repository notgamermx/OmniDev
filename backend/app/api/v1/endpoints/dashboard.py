"""Web dashboard API endpoints."""

import asyncio
import logging
from typing import Optional
from datetime import datetime, timezone
import uuid

from fastapi import APIRouter, Body, HTTPException
from sqlalchemy import func, select

from app.database.session import SessionLocal
from app.models.conversation import Conversation
from app.services.memory_service import get_memory_service

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Dashboard"])

DASHBOARD_SESSION_KEY = "dashboard_state"


# ==========================================
# Dashboard Session Management (for web UI)
# ==========================================

@router.post("/session", summary="Create dashboard session")
async def create_dashboard_session(
    user_id: str = Body("anonymous", description="User identifier"),
    project_id: Optional[int] = Body(None, description="Active project ID")
):
    """Create a dashboard session for collaborative viewing."""
    session_id = f"dash_{uuid.uuid4().hex[:12]}"

    memory_service = get_memory_service()

    await memory_service.set_session_memory(
        key=DASHBOARD_SESSION_KEY,
        data={
            "user_id": user_id,
            "project_id": project_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "active": True
        },
        session_id=session_id,
    )

    return {
        "session_id": session_id,
        "user_id": user_id,
        "project_id": project_id,
        "status": "active"
    }


@router.get("/session/{session_id}", summary="Get dashboard session")
async def get_dashboard_session(session_id: str):
    """Get dashboard session details."""
    memory_service = get_memory_service()
    mem = await memory_service.get_session_memory(DASHBOARD_SESSION_KEY, session_id=session_id)

    if not mem:
        raise HTTPException(status_code=404, detail="Session not found")

    return {
        "session_id": session_id,
        "data": mem.data
    }


@router.delete("/session/{session_id}", summary="End dashboard session")
async def end_dashboard_session(session_id: str):
    """End a dashboard session."""
    memory_service = get_memory_service()
    await memory_service.delete_session_memory(DASHBOARD_SESSION_KEY, session_id=session_id)
    return {"ended": True, "session_id": session_id}


# ==========================================
# Project Views
# ==========================================

@router.get("/projects", summary="List dashboard projects")
async def list_dashboard_projects():
    """List all projects for the dashboard."""
    from app.services.project_service import ProjectService
    projects = await ProjectService().list_projects()
    memory = get_memory_service()
    counts = await memory.count_project_memories_by_project()
    return {
        "projects": [
            {"id": p.id, "name": p.name, "memories_count": counts.get(p.id, 0)}
            for p in projects
        ]
    }


@router.get("/project/{project_id}/snapshot", summary="Get project snapshot")
async def get_project_snapshot(project_id: int):
    """Get a dashboard-friendly snapshot of a project."""
    memory_service = get_memory_service()

    memories = await memory_service.list_project_memories(project_id)
    understanding = await memory_service.get_project_understanding(project_id)

    return {
        "project_id": project_id,
        "memories": [
            {
                "key": m.key,
                "value": m.value,
                "importance": m.importance
            }
            for m in memories
        ],
        "understanding": understanding.understanding if understanding else None,
        "timestamp": datetime.now(timezone.utc).isoformat()
    }


# ==========================================
# Real-time Status
# ==========================================

def _count_conversations() -> int:
    with SessionLocal() as db:
        return int(db.execute(select(func.count(Conversation.id))).scalar() or 0)


@router.get("/status", summary="Get dashboard status")
async def get_dashboard_status():
    """Get current dashboard system status."""
    from app.services.project_service import ProjectService
    active_sessions = await asyncio.to_thread(_count_conversations)
    projects = await ProjectService().list_projects()
    return {
        "api_available": True,
        "active_sessions": active_sessions,
        "projects_count": len(projects),
        "last_update": datetime.now(timezone.utc).isoformat()
    }
