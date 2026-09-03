import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.core.password_policy import validate_strong_password

EmploymentStatus = Literal["active", "on_leave", "suspended", "terminated"]


class EmployeeCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    email: EmailStr
    role: str = Field(default="cashier", min_length=2, max_length=40)
    branch_id: uuid.UUID | None = None
    employee_number: str | None = Field(default=None, min_length=2, max_length=40)
    phone: str | None = Field(default=None, max_length=50)
    job_title: str | None = Field(default=None, max_length=120)
    department: str | None = Field(default=None, max_length=120)
    supervisor_id: uuid.UUID | None = None
    hire_date: date | None = None
    employment_status: EmploymentStatus = "active"
    create_login: bool = False
    temporary_password: str | None = Field(default=None, min_length=12, max_length=128)
    access_role: str = Field(default="staff", min_length=2, max_length=80)
    access_role_id: str | None = None
    branch_ids: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("temporary_password")
    @classmethod
    def validate_temporary_password(cls, value: str | None) -> str | None:
        return validate_strong_password(value) if value else value

class EmployeeUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=160)
    email: EmailStr | None = None
    role: str | None = Field(default=None, min_length=2, max_length=40)
    branch_id: uuid.UUID | None = None
    phone: str | None = Field(default=None, max_length=50)
    job_title: str | None = Field(default=None, max_length=120)
    department: str | None = Field(default=None, max_length=120)
    supervisor_id: uuid.UUID | None = None
    hire_date: date | None = None
    employment_status: EmploymentStatus | None = None
    active: bool | None = None


class EmployeeAccessCreate(BaseModel):
    role: str = Field(default="staff", min_length=2, max_length=80)
    role_id: str | None = None
    branch_ids: list[str] = Field(default_factory=list, max_length=100)
    temporary_password: str | None = Field(default=None, min_length=12, max_length=128)

    @field_validator("temporary_password")
    @classmethod
    def validate_temporary_password(cls, value: str | None) -> str | None:
        return validate_strong_password(value) if value else value


class EmployeeAccessUpdate(BaseModel):
    role: str | None = Field(default=None, min_length=2, max_length=80)
    role_id: str | None = None
    branch_ids: list[str] | None = Field(default=None, max_length=100)
    access_enabled: bool | None = None


class EmployeePasswordReset(BaseModel):
    temporary_password: str = Field(min_length=12, max_length=128)

    @field_validator("temporary_password")
    @classmethod
    def validate_temporary_password(cls, value: str) -> str:
        return validate_strong_password(value)


class EmployeePermissionOverride(BaseModel):
    permission_code: str = Field(min_length=3, max_length=120)
    effect: Literal["allow", "deny"] = "allow"
    expires_at: datetime | None = None
    conditions: dict = Field(default_factory=dict)
