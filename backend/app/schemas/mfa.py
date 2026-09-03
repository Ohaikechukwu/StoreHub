from pydantic import BaseModel, Field


class MfaCode(BaseModel):
    code: str = Field(min_length=6, max_length=8)


class MfaSetupResponse(BaseModel):
    secret: str
    otpauth_uri: str
    enabled: bool
