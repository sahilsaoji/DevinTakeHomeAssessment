import enum
from datetime import datetime

from sqlalchemy import (
    Column,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.orm import DeclarativeBase, relationship


class RunStatus(str, enum.Enum):
    session_created = "session_created"
    running = "running"
    pr_open = "pr_open"
    succeeded = "succeeded"
    failed = "failed"
    timed_out = "timed_out"


TERMINAL_STATUSES = {RunStatus.succeeded, RunStatus.failed, RunStatus.timed_out}

# Devin session statuses that indicate no more progress will be made without a PR
DEVIN_STUCK_STATUSES = {"suspended", "blocked", "stopped"}


class Base(DeclarativeBase):
    pass


class IssueRun(Base):
    __tablename__ = "issue_runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    issue_number = Column(Integer, nullable=False, index=True)
    issue_title = Column(String, nullable=True)
    session_id = Column(String, nullable=True)
    session_url = Column(String, nullable=True)
    status = Column(Enum(RunStatus), nullable=False, default=RunStatus.session_created)
    pr_url = Column(String, nullable=True)
    acus_consumed = Column(Float, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    status_events = relationship("StatusEvent", back_populates="issue_run", cascade="all, delete-orphan")

    __table_args__ = (
        Index("ix_issue_runs_status", "status"),
        Index("ix_issue_runs_created_at", "created_at"),
    )


class StatusEvent(Base):
    __tablename__ = "status_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(Integer, ForeignKey("issue_runs.id", ondelete="CASCADE"), nullable=False)
    status = Column(Enum(RunStatus), nullable=False)
    ts = Column(DateTime, nullable=False, default=datetime.utcnow)

    issue_run = relationship("IssueRun", back_populates="status_events")

    __table_args__ = (Index("ix_status_events_run_id_ts", "run_id", "ts"),)
