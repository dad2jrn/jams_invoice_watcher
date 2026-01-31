from __future__ import annotations

from datetime import datetime
from pydantic import BaseModel, Field


class InvoiceDetails(BaseModel):
    invoice_number: str
    status_text: str
    amount_paid: float = Field(ge=0)
    amount_paid_raw: str
    checked_at: datetime
    is_paid: bool


class InvoiceCheckResponse(BaseModel):
    message: str
    days_since_invoice: int
    business_days_since_invoice: int
    invoice: InvoiceDetails
