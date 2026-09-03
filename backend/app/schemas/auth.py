from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.core.password_policy import validate_strong_password

from app.schemas.rbac import PermissionCreate, RoleCreate, RolePermissionUpdate
from app.schemas.user import MembershipUpdate, PasswordChange, StaffInvite
from app.schemas.security import (
    EmailVerificationConfirm,
    PasswordResetConfirm,
    PasswordResetRequest,
    PortalActivationConfirm,
)


class SignupRequest(BaseModel):
    tenant_name: str = Field(min_length=2, max_length=160)
    tenant_slug: str | None = Field(default=None, min_length=2, max_length=80)
    full_name: str = Field(min_length=2, max_length=160)
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)
    device_id: str | None = Field(default=None, min_length=3, max_length=120)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        return validate_strong_password(value)


class CompanyCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    slug: str | None = Field(default=None, min_length=2, max_length=80)
    currency: str = Field(default="NGN", min_length=3, max_length=3)


class LoginRequest(BaseModel):
    tenant_public_id: UUID
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)
    otp: str | None = Field(default=None, min_length=6, max_length=8)
    device_id: str | None = Field(default=None, min_length=3, max_length=120)
    platform_console: bool = False


class RefreshRequest(BaseModel):
    refresh_token: str | None = None


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str | None = None
    token_type: str
    password_change_required: bool = False
    tenant_public_id: str | None = None


class SecurityTokenResponse(BaseModel):
    status: str
    dev_token: str | None = None


__all__ = ["CompanyCreate", "LoginRequest", "RefreshRequest", "SignupRequest", "TokenResponse",
           "MembershipUpdate", "PasswordChange", "StaffInvite", "RoleCreate",
           "PermissionCreate", "RolePermissionUpdate"]
__all__.extend(["EmailVerificationConfirm", "PasswordResetConfirm", "PasswordResetRequest",
                "PortalActivationConfirm", "SecurityTokenResponse"])
