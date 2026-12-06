# AGENTS.md — Consumer Checkout Dark Pattern Auditor

## Project Overview
A consumer-side agentic AI tool that audits e-commerce and quick-commerce checkout screens for dark patterns under India's CCPA Dark Pattern Guidelines (Drip Pricing, Basket Sneaking, False Urgency, Confirm Shaming, Interface Interference).

## Tech Stack & Strict Rules
- Python 3.11+
- Backend: FastAPI + Pydantic v2 + SQLite
- Agent Framework: LangGraph (StateGraph)
- Multimodal LLM: Official `google-genai` SDK (`from google import genai`) — NEVER use the deprecated `google-generativeai` package. Read `GEMINI_API_KEY` and `GEMINI_MODEL` (default `gemini-2.5-flash`) from `.env`.
- Stage A Frontend: Streamlit (light, clean, minimal UI—no clutter)
- Stage B Frontend: Chrome Extension (Manifest V3)
- Testing: Pytest

## Architectural Rules
- Keep all fee math, percentage markups, and Fairness Score calculations in deterministic Python (`backend/agent/tools.py`). Never let the LLM do arithmetic.
- Never hardcode API keys. Always use `.env` and maintain `.env.example`.
- Keep modules small, typed, and cleanly separated under `backend/`, `frontend/`, `extension/`, and `tests/`.

## Verification Commands
- Run tests: `pytest -v`
- Never consider a task complete until all Pytest tests pass.
