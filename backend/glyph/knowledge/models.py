from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel

Tier = Literal["global", "project", "builtin", "employee"]
Origin = Literal["agent", "user", "builtin"]


class Skill(BaseModel):
    name: str
    description: str
    body: str
    tier: Tier
    origin: Origin = "user"
    created: Optional[str] = None
    last_used: Optional[str] = None
