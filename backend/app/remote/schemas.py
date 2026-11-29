"""The request and response bodies of the remote access routes."""

from datetime import datetime

from pydantic import BaseModel, Field


class SecondFactorIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)  # a current TOTP code


class SecondFactorOut(BaseModel):
    # Until when this browser may open the group's terminals without another code.
    fresh_until: datetime
