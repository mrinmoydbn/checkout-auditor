"""Streamlit client with an embedded API and offline checkout demos."""
import os
import sys
import threading
import time
from datetime import datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from google.genai.errors import APIError
from httpx import TransportError
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import SecretStr

import requests
import streamlit as st
import uvicorn


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.agent.extractor import configured_api_key
from backend.agent.graph import UnreadableCheckoutError, run_checkout_audit
from frontend.demo_checkouts import DEMO_LABELS, run_demo_checkout


DEFAULT_PORT = 8000
DEFAULT_API_URL = f"http://127.0.0.1:{DEFAULT_PORT}"
api_url = os.getenv("CHECKOUT_API_URL", DEFAULT_API_URL).rstrip("/")
st.set_page_config(page_title="Checkout Auditor", layout="centered")


@st.cache_resource(show_spinner="Starting Checkout Auditor backend...")
def _ensure_embedded_backend(api_url: str) -> bool:
    def is_healthy(timeout: float) -> bool:
        try:
            return requests.get(f"{api_url}/health", timeout=timeout).status_code == 200
        except requests.RequestException:
            return False

    if is_healthy(1.0):
        return True
    if api_url != DEFAULT_API_URL:
        return False

    from backend.database import DB_PATH
    from backend.main import app

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    config = uvicorn.Config(app, host="127.0.0.1", port=DEFAULT_PORT, log_level="warning")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None
    thread = threading.Thread(target=server.run, name="checkout-auditor-api", daemon=True)
    thread.start()

    deadline = time.monotonic() + 30.0
    while (remaining := deadline - time.monotonic()) > 0:
        if is_healthy(min(1.0, remaining)):
            return True
        if not thread.is_alive():
            break
        time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
    return False


def clear_result() -> None:
    st.session_state.pop("report", None)
    st.session_state.pop("upload_error", None)


def audit_with_visitor_key(upload: bytes, earlier: bytes | None) -> None:
    key = SecretStr(st.session_state["visitor_key"].strip())
    st.session_state["visitor_key"] = ""
    clear_result()
    try:
        report = run_checkout_audit(upload, earlier_image=earlier, api_key=key)
        st.session_state.report = report.model_dump(mode="json")
    except UnreadableCheckoutError:
        st.session_state.upload_error = "The checkout could not be read. Try a clearer screenshot."
    except TransportError:
        st.session_state.upload_error = "Could not connect to Gemini. Check your network and retry."
    except (APIError, ValueError):
        st.session_state.upload_error = "Gemini could not complete the audit. Check your key and try again."


def show_report(report: dict) -> None:
    st.divider()
    st.subheader(report["platform_name"])
    st.metric("Fairness score", f"{report['fairness_score']} / 100")
    st.text(report["plain_english_summary"])
    st.subheader("Price breakdown")
    currency = report.get("currency") or ""
    fees = report.get("itemized_fees_total") or report["hidden_fees_total"]
    for label, value in [("Items", report["base_items_total"]), ("Itemized fees", fees),
                         ("Total discounts", report.get("discounts")),
                         ("Net extra fees", report.get("net_extra_fees")),
                         ("Unexplained difference", report.get("unexplained_difference")),
                         ("Final total", report["final_total"])]:
        st.write(f"{label} — {currency} {Decimal(value):,f}" if value is not None else f"{label} — unrecorded")
    for fee in report.get("itemized_fees", []):
        st.text(f"{fee['label']} · {currency} {fee['amount']}")
    for note in ("comparison_note", "removal_observation"):
        if report.get(note):
            st.info(report[note])
    st.subheader("Flagged patterns")
    if not report["detected_patterns"]:
        st.write("No patterns flagged.")
    for finding in report["detected_patterns"]:
        with st.container(border=True):
            st.write(f"**{finding['ccpa_name']}** · {finding['severity']} severity")
            st.text(finding["evidence"])
            if finding.get("uncertainty"):
                st.caption(finding["uncertainty"])
            if finding.get("score_deduction") is not None:
                st.caption(f"Score deduction: {finding['score_deduction']} points")
            if finding.get("guideline_source"):
                st.caption(finding["guideline_source"])


def prepare_image(label: str) -> bytes | None:
    upload = st.file_uploader(label, type=["png", "jpg", "jpeg"], on_change=clear_result)
    if not upload:
        return None
    try:
        with Image.open(upload) as original:
            if original.width * original.height > 25_000_000:
                st.error("Resize this screenshot to under 25 megapixels.")
                return None
            image = ImageOps.exif_transpose(original).convert("RGB")
        with st.expander(f"Preview and crop · {label}", expanded=True):
            left, right = st.slider("Horizontal range (%)", 0, 100, (0, 100), key=label + "-x", on_change=clear_result)
            top, bottom = st.slider("Vertical range (%)", 0, 100, (0, 100), key=label + "-y", on_change=clear_result)
            bounds = (image.width * left // 100, image.height * top // 100,
                      image.width * right // 100, image.height * bottom // 100)
            if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
                st.error("Choose a larger crop.")
                return None
            crop = image.crop(bounds)
            st.image(crop, caption="Only this area will be sent.")
            output = BytesIO()
            crop.save(output, format="JPEG", quality=92)
            return output.getvalue()
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError):
        st.error("Choose a readable PNG or JPEG.")
        return None


st.title("Checkout Auditor")
backend_ready = _ensure_embedded_backend(api_url)
if not backend_ready:
    _ensure_embedded_backend.clear(api_url)
has_server_key = bool(configured_api_key())

st.subheader("Demo Checkouts")
st.caption("Try a sample checkout instantly. No Gemini API key required.")
for column, label in zip(st.columns(3), DEMO_LABELS):
    if column.button(label, width="stretch"):
        clear_result()
        st.session_state.report = run_demo_checkout(label).model_dump(mode="json")

visitor_key = ""
if not has_server_key:
    visitor_key = st.sidebar.text_input(
        "Bring Your Own Gemini API Key (optional, for custom screenshots)",
        type="password", key="visitor_key",
    ).strip()

st.subheader("Custom screenshots")
upload = prepare_image("Checkout screenshot")
compare = st.checkbox("Compare an earlier cart screenshot", on_change=clear_result)
earlier = prepare_image("Earlier cart") if compare else None
can_submit = bool(upload and (not compare or earlier))
use_configured_api = backend_ready and (has_server_key or api_url != DEFAULT_API_URL)
if upload and not has_server_key and not visitor_key:
    st.info("Try an instant demo above, or enter your Gemini API key in the sidebar to audit a screenshot.")
if not backend_ready and not visitor_key:
    st.caption("The checkout API is unavailable. Demo checkouts are available above.")

if visitor_key:
    st.button("Audit Checkout", type="primary", disabled=not can_submit,
              on_click=audit_with_visitor_key, args=(upload, earlier))
elif st.button("Audit Checkout", type="primary", disabled=not (can_submit and use_configured_api)):
    clear_result()
    try:
        with st.spinner("Auditing checkout…"):
            files = {"image": ("checkout.jpg", upload, "image/jpeg")}
            if earlier:
                files["earlier_image"] = ("cart.jpg", earlier, "image/jpeg")
            response = requests.post(
                f"{api_url}/audit", files=files,
                timeout=(30.0, 180.0),
            )
            response.raise_for_status()
            st.session_state.report = response.json()
    except requests.HTTPError as exc:
        try:
            detail = exc.response.json().get("detail")
        except ValueError:
            detail = None
        st.error(detail if isinstance(detail, str) else "The audit failed. Please try again.")
    except requests.RequestException:
        st.error("Could not reach the audit server. Check that FastAPI is running.")

if error := st.session_state.get("upload_error"):
    st.error(error)

with st.sidebar:
    st.header("Recent scans")
    if not backend_ready:
        st.caption("Scan history is unavailable. Check the API connection.")
    else:
        try:
            response = requests.get(f"{api_url}/history", params={"limit": 10}, timeout=30.0)
            response.raise_for_status()
            entries = response.json()
            if not entries:
                st.caption("Your completed audits will appear here.")
            for entry in entries:
                report = entry["report"]
                when = datetime.fromisoformat(entry["created_at"]).strftime("%d %b, %H:%M UTC")
                if st.button(f"{report['platform_name']} · {report['fairness_score']}/100",
                             key=f"scan-{entry['id']}"):
                    clear_result()
                    st.session_state.report = report
                st.caption(when)
                if st.button("Delete scan", key=f"delete-{entry['id']}"):
                    deleted = requests.delete(f"{api_url}/history/{entry['id']}", timeout=30.0)
                    deleted.raise_for_status()
                    clear_result()
                    st.rerun()
        except requests.RequestException:
            st.caption("Scan history is unavailable. Check the API connection.")

if "report" in st.session_state:
    show_report(st.session_state.report)
