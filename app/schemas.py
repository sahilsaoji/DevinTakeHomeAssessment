from datetime import datetime
from typing import Optional

from pydantic import BaseModel

from app.models import RunStatus


class IssueInfo(BaseModel):
    number: int
    title: str
    url: str


class WebhookResponse(BaseModel):
    status: str
    reason: Optional[str] = None
    issue_number: Optional[int] = None


class HealthResponse(BaseModel):
    status: str


class IssueRunResponse(BaseModel):
    id: int
    issue_number: int
    issue_title: Optional[str]
    session_id: Optional[str]
    session_url: Optional[str]
    status: RunStatus
    pr_url: Optional[str]
    acus_consumed: Optional[float]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class StatusEventResponse(BaseModel):
    id: int
    run_id: int
    status: RunStatus
    ts: datetime

    model_config = {"from_attributes": True}
