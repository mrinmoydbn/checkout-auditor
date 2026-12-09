"""Streamlit client for the local checkout audit API."""
import os
from datetime import datetime
from decimal import Decimal
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

import requests
import streamlit as st


API = os.getenv("CHECKOUT_API_URL", "http://127.0.0.1:8000").rstrip("/")
st.set_page_config(page_title="Checkout Auditor", layout="centered")


def clear_result() -> None:
    st.session_state.pop("report", None)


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
upload = prepare_image("Checkout screenshot")
compare = st.checkbox("Compare an earlier cart screenshot", on_change=clear_result)
earlier = prepare_image("Earlier cart") if compare else None
if st.button("Audit Checkout", type="primary", disabled=not upload or (compare and not earlier)):
    clear_result()
    try:
        with st.spinner("Auditing checkout…"):
            files = {"image": ("checkout.jpg", upload, "image/jpeg")}
            if earlier:
                files["earlier_image"] = ("cart.jpg", earlier, "image/jpeg")
            response = requests.post(
                f"{API}/audit", files=files,
                timeout=(5, 180),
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

with st.sidebar:
    st.header("Recent scans")
    try:
        response = requests.get(f"{API}/history", params={"limit": 10}, timeout=(3, 5))
        response.raise_for_status()
        entries = response.json()
        if not entries:
            st.caption("Your completed audits will appear here.")
        for entry in entries:
            report = entry["report"]
            when = datetime.fromisoformat(entry["created_at"]).strftime("%d %b, %H:%M UTC")
            if st.button(f"{report['platform_name']} · {report['fairness_score']}/100",
                         key=f"scan-{entry['id']}"):
                st.session_state.report = report
            st.caption(when)
            if st.button("Delete scan", key=f"delete-{entry['id']}"):
                deleted = requests.delete(f"{API}/history/{entry['id']}", timeout=5)
                deleted.raise_for_status()
                clear_result()
                st.rerun()
    except requests.RequestException:
        st.caption("Scan history is unavailable. Check the API connection.")

if "report" in st.session_state:
    show_report(st.session_state.report)
