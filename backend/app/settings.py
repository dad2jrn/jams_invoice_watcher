from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Optional
import json
from json import JSONDecodeError
from datetime import date

from pydantic import BaseModel, BaseSettings, Field, HttpUrl, ValidationError


class CredentialPayload(BaseModel):
    username: str
    password: str


class InvoiceTarget(BaseModel):
    case_number: str
    invoice_number: str
    invoice_date: date


class InvoiceSecretConfig(BaseModel):
    credentials: CredentialPayload
    invoice: InvoiceTarget


class SelectorConfig(BaseModel):
    username_input: str = "#login-form input#email"
    password_input: str = "#login-form input#password"
    login_button: str = "#login-form input[type='submit']"
    cases_page_url: str = "/cases/"
    case_list_rows: str = "table tbody tr"
    case_ref_cell: str = "td:nth-child(2)"
    case_link_in_row: str = "td:first-child a"
    invoices_tab_selector: str = "li.nav-item.invoices a.nav-link"
    invoice_table_rows: str = "table#dt-invoices tbody tr"
    invoice_number_cell: str = "td:first-child"
    invoice_status_cell: str = "td:last-child"
    invoice_amount_paid_cell: str = "td:nth-child(6)"


class Settings(BaseSettings):
    app_name: str = "JAMS Invoice Watcher"
    base_url: HttpUrl = Field(default="https://access.jamsadr.com")
    login_path: str = Field(default='/authorization')
    headless: bool = True
    navigation_timeout_ms: int = Field(default=20_000, ge=1_000)
    selectors: SelectorConfig = Field(default_factory=SelectorConfig)

    def login_url(self) -> str:
        base = str(self.base_url).rstrip('/')
        path = self.login_path
        if not path.startswith('/'):
            path = '/' + path
        return f"{base}{path}"

    credentials_file: Path = Field(
        default=Path(__file__).resolve().parent.parent / "secrets" / "jams_credentials.json"
    )

    class Config:
        env_prefix = "JAMS_"
        env_file = ".env"
        env_file_encoding = "utf-8"

    def load_secret(self) -> InvoiceSecretConfig:
        try:
            with self.credentials_file.open("r", encoding="utf-8") as handle:
                data: dict[str, Any] = json.load(handle)
        except JSONDecodeError as exc:
            raise ValueError("Unable to parse credentials file; please ensure it is valid JSON.") from exc
        try:
            return InvoiceSecretConfig(**data)
        except ValidationError as exc:
            raise ValueError(
                "Invalid credentials file structure. Please verify backend/secrets/jams_credentials.json"
            ) from exc


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
