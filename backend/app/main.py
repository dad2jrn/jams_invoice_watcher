from __future__ import annotations

from datetime import datetime, timezone

from fastapi import Depends, FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from starlette.concurrency import iterate_in_threadpool

from .schemas import InvoiceCheckResponse, InvoiceDetails
from .services.jams_client import InvoiceLookupError, InvoiceWatcherService
from .settings import Settings, get_settings

app = FastAPI(title="JAMS Invoice Watcher")


def get_service(settings: Settings = Depends(get_settings)) -> InvoiceWatcherService:
    return InvoiceWatcherService(settings=settings)


@app.get("/api/check", response_model=InvoiceCheckResponse)
async def check_invoice(service: InvoiceWatcherService = Depends(get_service)) -> InvoiceCheckResponse:
    try:
        secret = service.settings.load_secret()
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    try:
        invoice_details = await run_in_threadpool(lambda: service.check_invoice(secret=secret))
    except InvoiceLookupError as exc:
        invoice_details = InvoiceDetails(
            invoice_number=secret.invoice.invoice_number,
            status_text=str(exc),
            amount_paid=0,
            amount_paid_raw="$0.00",
            checked_at=datetime.now(timezone.utc),
            is_paid=False,
        )

    payload = service.build_response_payload(secret, invoice_details)
    return InvoiceCheckResponse(**payload)


@app.get("/api/check/stream")
async def check_invoice_stream(service: InvoiceWatcherService = Depends(get_service)) -> StreamingResponse:
    event_stream = service.stream_invoice_check()
    return StreamingResponse(iterate_in_threadpool(event_stream), media_type="text/event-stream")


@app.get("/healthz")
def healthcheck() -> dict[str, str]:
    return {"status": "ok"}
