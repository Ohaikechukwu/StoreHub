from typing import Literal

from pydantic import BaseModel, Field


class LicenseCheckoutCreate(BaseModel):
    provider: Literal["paystack", "stripe"]
    plan_id: str
    branding_enabled: bool = False


class LicensePaymentStatus(BaseModel):
    reference: str
    status: str
    license_kind: str
    amount: int
    currency: str
