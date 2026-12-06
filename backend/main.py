"""FastAPI entry point for the checkout auditor."""
import json
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field
from fastapi.middleware.cors import CORSMiddleware
from google.genai.errors import APIError
from httpx import TransportError

from backend import database
from backend.agent.graph import UnreadableCheckoutError, run_checkout_audit
from backend.schemas import AuditReport


@asynccontextmanager
async def lifespan(app: FastAPI):
    database.init_db()
    yield


app = FastAPI(title="Consumer Checkout Auditor", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:8501", "http://127.0.0.1:8501"],
    allow_origin_regex=r"chrome-extension://[a-p]{32}",
    allow_methods=["GET", "POST", "DELETE"],
    expose_headers=["X-Audit-Id"],
    allow_headers=["Content-Type"],
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def read_image(image: UploadFile) -> bytes:
    contents = image.file.read(10 * 1024 * 1024 + 1)
    if len(contents) > 10 * 1024 * 1024:
        raise HTTPException(413, "Choose a screenshot under 10 MiB.")
    if not contents.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
        raise HTTPException(415, "Choose a PNG or JPEG screenshot.")
    return contents


@app.post("/audit")
def audit(response: Response, image: Annotated[UploadFile, File()],
          dom_signals: Annotated[str | None, Form()] = None,
          earlier_image: Annotated[UploadFile | None, File()] = None) -> AuditReport:
    signals = None
    if dom_signals is not None:
        try:
            signals = json.loads(dom_signals)
        except ValueError as exc:
            raise HTTPException(422, "dom_signals must be a JSON object.") from exc
        if not isinstance(signals, dict):
            raise HTTPException(422, "dom_signals must be a JSON object.")

    contents = read_image(image)
    comparison = {"earlier_image": read_image(earlier_image)} if earlier_image else {}
    try:
        report = run_checkout_audit(contents, signals, **comparison)
    except UnreadableCheckoutError as exc:
        raise HTTPException(422, str(exc)) from exc
    except TransportError as exc:
        raise HTTPException(503, "Could not connect to Gemini. Check your network and retry.") from exc
    except APIError as exc:
        raise HTTPException(503, "Gemini could not complete the audit. Check the API configuration and retry.") from exc
    except ValueError as exc:
        raise HTTPException(502, "Audit unavailable. Check GEMINI_API_KEY and retry with a clear screenshot.") from exc
    response.headers["X-Audit-Id"] = str(database.save_audit(report))
    return report


@app.get("/history")
def history(limit: Annotated[int, Query(ge=1, le=100)] = 20) -> list[database.HistoryEntry]:
    return database.fetch_recent_audits(limit)


@app.delete("/history/{scan_id}", status_code=204)
def delete_scan(scan_id: int) -> Response:
    if not database.delete_audit(scan_id):
        raise HTTPException(404, "Scan no longer exists.")
    return Response(status_code=204)


class RemovalObservation(BaseModel):
    control_id: str = Field(min_length=1, max_length=100)
    before: str | None = Field(default=None, max_length=60)
    after: str | None = Field(default=None, max_length=60)
    changed: int = Field(ge=0)


@app.post("/history/{scan_id}/removal")
def save_removal(scan_id: int, observation: RemovalObservation) -> dict[str, str]:
    note = f"Unchecked {observation.changed} control(s). "
    if observation.before and observation.after:
        if observation.before == observation.after:
            note += f"Displayed total stayed at {observation.after}."
        else:
            note += f"Displayed total: {observation.before} → {observation.after}."
    else:
        note += "The page total could not be verified."
    if not database.record_removal(scan_id, observation.control_id, note):
        raise HTTPException(404, "Matching scan and control could not be found.")
    return {"observation": note}
