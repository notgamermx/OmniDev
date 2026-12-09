"""Agent, tool, task, and task-step models for the Phase 3 agent engine."""
from sqlalchemy import String, Text, Integer, Boolean, JSON, ForeignKey, Index
from sqlalchemy.ext.mutable import MutableDict, MutableList
from sqlalchemy.orm import Mapped, mapped_column
from datetime import datetime, timezone

from app.database.base import Base


class Agent(Base):
    """An agent definition: a named LLM-backed worker with a toolset."""

    __tablename__ = "agents"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(Text, nullable=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="ollama")
    model: Mapped[str] = mapped_column(String(200), nullable=False, default="llama3.1:8b")
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tool_names: Mapped[list] = mapped_column(MutableList.as_mutable(JSON), nullable=False, default=list)
    max_steps: Mapped[int] = mapped_column(Integer, nullable=False, default=25)
    temperature: Mapped[float] = mapped_column(nullable=False, default=0.0)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)


class Tool(Base):
    """A tool that agents can invoke, with a permission level."""

    __tablename__ = "tools"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    permission: Mapped[str] = mapped_column(String(32), nullable=False, default="read")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)


class Task(Base):
    """A unit of work assigned to an agent, with full lifecycle state."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    agent_id: Mapped[int] = mapped_column(Integer, ForeignKey("agents.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[int] = mapped_column(Integer, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True)
    workspace_id: Mapped[int] = mapped_column(Integer, ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    priority: Mapped[str] = mapped_column(String(32), nullable=False, default="normal")
    plan: Mapped[list] = mapped_column(MutableList.as_mutable(JSON), nullable=False, default=list)
    result: Mapped[str] = mapped_column(Text, nullable=True)
    error: Mapped[str] = mapped_column(Text, nullable=True)
    max_steps: Mapped[int] = mapped_column(Integer, nullable=False, default=25)
    task_config: Mapped[dict] = mapped_column("task_config", MutableDict.as_mutable(JSON), nullable=False, default=dict)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)
    step_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

class TaskStep(Base):
    """A single step within a task's execution, capturing tool calls and observations."""

    __tablename__ = "task_steps"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(Integer, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    step_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="thought")
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tool_name: Mapped[str] = mapped_column(String(128), nullable=True)
    tool_args: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSON), nullable=True)
    tool_result: Mapped[str] = mapped_column(Text, nullable=True)
    error: Mapped[str] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)

    __table_args__ = (
        Index("ix_task_steps_task_step", "task_id", "step_index"),
    )


__all__ = ["Agent", "Tool", "Task", "TaskStep"]
