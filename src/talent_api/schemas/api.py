from datetime import datetime
from uuid import UUID
from pydantic import BaseModel, ConfigDict


class ResumeSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str | UUID
    display_name: str
    content_type: str
    size_bytes: int
    status: str
    error_code: str | None = None
    complexity_route: str | None
    created_at: datetime
    updated_at: datetime
