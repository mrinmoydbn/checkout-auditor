# Consumer Checkout Auditor

Upload a PNG or JPEG checkout screenshot to inspect fees, review flagged CCPA dark patterns, and see a fairness score out of 100. Gemini reads the screenshot and writes the summary. Python calculates the amounts and score.

## Set up

Use Python 3.11 or newer. Run these PowerShell commands from the repository root. If the project already has a virtual environment, start with the install command.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

For live audits, set `GEMINI_API_KEY` in `.env`. The default `GEMINI_MODEL` is `gemini-2.5-flash`. If access to that model is unavailable, set `GEMINI_MODEL=gemini-3.5-flash-lite` in `.env`, the model verified on this machine. The servers and offline tests run without a key.

## Run locally

Start FastAPI separately if you want to run it yourself. Streamlit will reuse it on port 8000.

```powershell
.\.venv\Scripts\uvicorn.exe backend.main:app --host 127.0.0.1 --port 8000
```

Start Streamlit from the repository root. When port 8000 has no running audit API, Streamlit starts it automatically.

```powershell
.\.venv\Scripts\streamlit.exe run frontend/app.py --server.address 127.0.0.1 --server.port 8501
```

Open [Checkout Auditor](http://127.0.0.1:8501), choose a screenshot up to 10 MiB, and select **Audit Checkout**. Choose a recent scan in the sidebar to reopen its report. Live audits send the screenshot and any supplied DOM observations to Gemini. SQLite stores completed reports with UTC timestamps in the project-root `audits.db`.

## Deploy to Streamlit Community Cloud

Select this repository, branch `main`, and main file path `frontend/app.py`. Choose Python 3.12 in **Advanced settings**. Community Cloud installs the root `requirements.txt`. [Streamlit deployment instructions](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy)

Leave `GEMINI_API_KEY` unset for a public demo. All three presets use the deterministic audit tools without API calls. Visitors can enter their own key in the sidebar for a custom screenshot. The input clears on submission, and the resulting report stays in that visitor's session.

## Load the Chrome extension

1. Set `GEMINI_API_KEY` and start FastAPI on port 8000 using the command above. The extension connects directly to FastAPI.
2. Open `chrome://extensions` in Chrome and turn on **Developer mode**.
3. Click **Load unpacked** and select the repository’s `extension` folder, which contains `manifest.json`.
4. Open the checkout webpage and scroll until the order breakdown is visible. Open **Checkout Auditor** from Chrome’s Extensions menu.
5. Click **Audit This Checkout** to preview the capture. Drag across private details to mask them. Click **Send for audit**. An unmasked scan includes checkbox labels, selectors, urgency cues and button styling. Masking omits all DOM signals and disables add-on removal for that scan.
6. Review the score, costs, and evidence. Click **Uncheck Optional Add-ons** only if you want to clear the listed controls. The extension checks the displayed total again and saves the observation. Reopen **Saved scans** to read completed reports after closing the popup.

## Verify the shopper journey

Run from the repository root. The two browser tests use temporary servers and databases, a synthetic checkout and mocked Gemini responses. Install the browser dependencies once.

```powershell
.\.venv\Scripts\python.exe -m pip install -r tests/browser-requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium --no-shell
.\.venv\Scripts\pytest.exe -v tests/browser_acceptance.py
```

Expect two passes. The extension test exercises the real Chromium toolbar, the API, score, removal, updated page total, required checkbox, clean checkout and history. The Streamlit test uploads two images, compares the baskets, checks the report and deletes the test scan.

To exercise Gemini separately, run the following opt-in checks. They use API quota for the two extension scenarios and one standalone clean screenshot. All checkout content is synthetic.

```powershell
.\.venv\Scripts\pytest.exe -v tests/live_checkout.py
```

To check manually, run this in another PowerShell window while the API is running.

```powershell
.\.venv\Scripts\python.exe -m http.server 8765 --bind 127.0.0.1 --directory demo
```

1. Open [the example checkout](http://127.0.0.1:8765/checkout.html) in Chrome. Audit without masking. Look for ₹500 of items, ₹30 delivery and a ₹5 optional tip, a ₹535 total and a 25-point basket-sneaking deduction.
2. Remove the tip via the popup. The required terms box should remain checked. Look for ₹530 on the page and the before/after observation under **Saved scans**. The original report retains the initial prices.
3. Audit [the clean checkout](http://127.0.0.1:8765/checkout.html?clean). Expect ₹530, zero unexplained difference and 100/100. Live extraction can vary. If a page lacks a unique readable total, the follow-up records that verification was unavailable.
4. In Streamlit, upload a screenshot, crop out private details with the sliders, and optionally add an earlier screenshot of the same basket. Compare the itemized charges and check the evidence under each deduction. Use **Delete scan** in the sidebar to remove a saved report.

Scores start at 100. High, Medium and Low findings deduct 25, 15 and 5 points respectively, down to zero. Identical evidence for the same pattern counts once. A timer or a checked box alone leaves uncertainty about expiry or user consent. Timer restart evidence requires two scans of the same page, one at zero and another with time remaining.

## API

| Route | Result |
| --- | --- |
| `GET /health` | Server status |
| `POST /audit` | Accepts multipart `image`, optional `earlier_image` and optional JSON object string `dom_signals`. Returns the report and an `X-Audit-Id` header. |
| `POST /history/{id}/removal` | Saves a matched control's before/after observation. |
| `DELETE /history/{id}` | Deletes one scan. |
| `GET /history?limit=20` | Returns the latest reports first, each with an ID and UTC creation time. Accepts limits from 1 to 100. |

The local server also serves [interactive API documentation](http://127.0.0.1:8000/docs).

## Run tests

```powershell
.\.venv\Scripts\pytest.exe -v
```

Graph tests use mocked Gemini responses. API tests use a temporary SQLite database and a mocked audit agent.
