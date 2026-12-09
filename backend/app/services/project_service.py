"""Project service for managing projects and workspaces."""
import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional, List

from sqlalchemy import select, delete

from app.core.config import settings
from app.core.security import resolve_within_root
from app.database.session import SessionLocal
from app.models.memory import ProjectMemory, ProjectUnderstanding
from app.models.metadata import Project, Workspace
from app.services.event_bus import EventBus

logger = logging.getLogger(__name__)


class ProjectService:
    """Service for managing projects and workspaces."""

    def __init__(self, event_bus: Optional[EventBus] = None) -> None:
        self.event_bus = event_bus or EventBus()

    def _with_db(self, operation):
        """Execute an operation with a database session."""
        db = SessionLocal()
        try:
            return operation(db)
        finally:
            db.close()

    async def _run_db(self, operation):
        return await asyncio.to_thread(self._with_db, operation)

    async def create_project(self, name: str, description: Optional[str] = None) -> Project:
        """Create a new project."""
        def op(db):
            project = Project(
                name=name,
                description=description,
                created_at=datetime.now(timezone.utc).isoformat(),
                updated_at=datetime.now(timezone.utc).isoformat(),
            )
            db.add(project)
            db.commit()
            db.refresh(project)
            logger.info(f"Created project: {project.id} - {project.name}")
            return project

        project = await self._run_db(op)

        await self.event_bus.publish("project.created", {
            "project_id": project.id,
            "project_name": project.name,
        })
        return project

    async def get_project(self, project_id: int) -> Optional[Project]:
        """Get a project by ID."""
        def op(db):
            return db.execute(select(Project).where(Project.id == project_id)).scalar_one_or_none()
        return await self._run_db(op)

    async def list_projects(self) -> List[Project]:
        """List all projects."""
        def op(db):
            return db.execute(select(Project).order_by(Project.name)).scalars().all()
        return await self._run_db(op)

    async def update_project(self, project_id: int, name: Optional[str] = None, description: Optional[str] = None) -> Optional[Project]:
        """Update a project."""
        def op(db):
            project = db.execute(select(Project).where(Project.id == project_id)).scalar_one_or_none()
            if not project:
                return None
            if name is not None:
                project.name = name
            if description is not None:
                project.description = description
            project.updated_at = datetime.now(timezone.utc).isoformat()
            db.commit()
            db.refresh(project)
            return project
        return await self._run_db(op)

    async def delete_project(self, project_id: int) -> bool:
        """Delete a project, its workspaces, and its project-scoped memory."""
        def op(db):
            result = db.execute(select(Project).where(Project.id == project_id))
            project = result.scalar_one_or_none()
            if not project:
                return False
            db.execute(delete(Workspace).where(Workspace.project_id == project_id))
            db.execute(delete(ProjectMemory).where(ProjectMemory.project_id == project_id))
            db.execute(delete(ProjectUnderstanding).where(ProjectUnderstanding.project_id == project_id))
            db.delete(project)
            db.commit()
            logger.info(f"Deleted project: {project_id}")
            return True
        return await self._run_db(op)

    async def create_workspace(
        self,
        project_id: int,
        name: str,
        path: str,
    ) -> Workspace:
        """Create a new workspace within a project."""
        project = await self.get_project(project_id)
        if not project:
            raise ValueError(f"Project {project_id} does not exist")

        resolve_within_root(settings.PROJECT_ROOT, path)

        def op(db):
            workspace = Workspace(
                project_id=project_id,
                name=name,
                path=path,
                created_at=datetime.now(timezone.utc).isoformat(),
                updated_at=datetime.now(timezone.utc).isoformat(),
            )
            db.add(workspace)
            db.commit()
            db.refresh(workspace)
            logger.info(f"Created workspace: {workspace.id} - {name}")
            return workspace

        workspace = await self._run_db(op)

        await self.event_bus.publish("workspace.created", {
            "workspace_id": workspace.id,
            "project_id": project_id,
            "workspace_name": name,
        })
        return workspace

    async def get_workspace(self, workspace_id: int) -> Optional[Workspace]:
        """Get a workspace by ID."""
        def op(db):
            return db.execute(select(Workspace).where(Workspace.id == workspace_id)).scalar_one_or_none()
        return await self._run_db(op)

    async def list_workspaces(self, project_id: Optional[int] = None) -> List[Workspace]:
        """List workspaces, optionally filtered by project."""
        def op(db):
            query = select(Workspace).order_by(Workspace.name)
            if project_id is not None:
                query = query.where(Workspace.project_id == project_id)
            return db.execute(query).scalars().all()
        return await self._run_db(op)

    async def update_workspace(
        self,
        workspace_id: int,
        name: Optional[str] = None,
        path: Optional[str] = None,
    ) -> Optional[Workspace]:
        """Update a workspace."""
        if path is not None:
            resolve_within_root(settings.PROJECT_ROOT, path)

        def op(db):
            workspace = db.execute(select(Workspace).where(Workspace.id == workspace_id)).scalar_one_or_none()
            if not workspace:
                return None
            if name is not None:
                workspace.name = name
            if path is not None:
                workspace.path = path
            workspace.updated_at = datetime.now(timezone.utc).isoformat()
            db.commit()
            db.refresh(workspace)
            return workspace
        return await self._run_db(op)

    async def delete_workspace(self, workspace_id: int) -> bool:
        """Delete a workspace."""
        def op(db):
            workspace = db.execute(select(Workspace).where(Workspace.id == workspace_id)).scalar_one_or_none()
            if not workspace:
                return False
            db.delete(workspace)
            db.commit()
            logger.info(f"Deleted workspace: {workspace_id}")
            return True
        return await self._run_db(op)
