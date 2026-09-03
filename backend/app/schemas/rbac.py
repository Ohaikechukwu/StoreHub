from pydantic import BaseModel, Field


class RoleCreate(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=240)
    permission_codes: list[str] = Field(default_factory=list, max_length=100)
    conditions: dict[str, dict] = Field(default_factory=dict)
    is_global: bool = False


class PermissionCreate(BaseModel):
    code: str = Field(min_length=3, max_length=120, pattern="^[a-z][a-z0-9_.-]+$")
    description: str = Field(min_length=3, max_length=240)
    module: str = Field(default="custom", max_length=40)
    resource: str = Field(default="general", max_length=80)
    action: str = Field(default="use", max_length=40)


class RolePermissionUpdate(BaseModel):
    permission_code: str = Field(min_length=3, max_length=120)
    effect: str = Field(default="allow", pattern="^(allow|deny)$")
    conditions: dict = Field(default_factory=dict)
