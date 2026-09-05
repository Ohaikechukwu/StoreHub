from pydantic import BaseModel, Field


class MfaCode(BaseModel):
    code: str = Field(min_length=6, max_length=8)


class MfaManagementCode(BaseModel):
    """Step-up payload for enrolling over, or disabling, an active MFA device."""

    code: str = Field(min_length=6, max_length=8)
    password: str = Field(min_length=1)


class MfaSetupResponse(BaseModel):
    secret: str
    otpauth_uri: str
    enabled: bool
