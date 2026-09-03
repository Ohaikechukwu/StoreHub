from pydantic import BaseModel, EmailStr, Field, field_validator

from app.core.password_policy import validate_strong_password


class MembershipUpdate(BaseModel):
    role: str = Field(default="custom", min_length=2, max_length=80)
    role_id: str | None = None
    branch_ids: list[str] = Field(default_factory=list, max_length=100)
    attributes: dict = Field(default_factory=dict)
    user_attributes: dict | None = None


class StaffInvite(BaseModel):
    full_name: str = Field(min_length=2, max_length=160)
    email: EmailStr
    temporary_password: str = Field(min_length=12, max_length=128)
    role: str = Field(default="staff", min_length=2, max_length=80)
    role_id: str | None = None
    branch_ids: list[str] = Field(default_factory=list, max_length=100)
    user_attributes: dict = Field(default_factory=dict)
    membership_attributes: dict = Field(default_factory=dict)

    @field_validator("temporary_password")
    @classmethod
    def validate_temporary_password(cls, value: str) -> str:
        return validate_strong_password(value)


class PasswordChange(BaseModel):
    current_password: str | None = None
    new_password: str = Field(min_length=12, max_length=128)

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, value: str) -> str:
        return validate_strong_password(value)
