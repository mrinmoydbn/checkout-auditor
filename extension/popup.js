const byId = id => document.getElementById(id);
const status = message => { byId("status").textContent = message; };
let pending = null;

async function activeTab() {
  const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
  if (!tab?.id || !/^https?:\/\//i.test(tab.url || "")) {
    throw new Error("Open a checkout webpage and try again.");
  }
  return tab;
}

let preview = null;
const canvas = byId("capture");
let start = null;
function point(event) {
  const rect = canvas.getBoundingClientRect();
  return [(event.clientX - rect.left) * canvas.width / rect.width,
          (event.clientY - rect.top) * canvas.height / rect.height];
}
canvas.onpointerdown = event => { start = point(event); canvas.setPointerCapture(event.pointerId); };
canvas.onpointercancel = () => { start = null; };
canvas.onpointerup = event => {
  if (!start || !preview) return;
  const [x, y] = point(event);
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#171717";
  ctx.fillRect(start[0], start[1], x - start[0], y - start[1]);
  preview.signals = null;
  start = null;
};

function render(report) {
  byId("report").hidden = false;
  byId("platform").textContent = report.platform_name;
  byId("score").textContent = report.fairness_score + " / 100";
  byId("summary").textContent = report.plain_english_summary;
  const amount = value => value == null ? "Unrecorded" : [report.currency, value].filter(v => v != null).join(" ");
  for (const [id, value] of Object.entries({base: report.base_items_total,
      fees: report.itemized_fees_total ?? report.hidden_fees_total,
      netFees: report.net_extra_fees,
      discounts: report.discounts, difference: report.unexplained_difference, total: report.final_total})) {
    byId(id).textContent = amount(value);
  }
  byId("details").textContent = [...(report.itemized_fees || []).map(f => f.label + " " + amount(f.amount)),
    report.comparison_note].filter(Boolean).join(" · ");
  byId("observation").textContent = report.removal_observation || "";
  const findings = byId("findings");
  findings.replaceChildren();
  for (const pattern of report.detected_patterns) {
    const entry = document.createElement("article");
    const title = document.createElement("strong");
    title.textContent = pattern.ccpa_name + " · " + pattern.severity +
      (pattern.score_deduction == null ? "" : " · −" + pattern.score_deduction + " points");
    const evidence = document.createElement("p");
    evidence.textContent = [pattern.evidence, pattern.uncertainty, pattern.guideline_source].filter(Boolean).join(" ");
    entry.append(title, evidence);
    findings.append(entry);
  }
  if (!report.detected_patterns.length) findings.textContent = "No patterns flagged.";
}

async function history() {
  const root = byId("scans");
  try {
    const res = await fetch(AUDIT_API + "/history?limit=10", {cache: "no-store"});
    if (!res.ok) throw new Error();
    const entries = await res.json();
    root.replaceChildren();
    for (const {id, report, created_at} of entries) {
      const button = document.createElement("button");
      button.textContent = report.platform_name + " · " + new Date(created_at).toLocaleTimeString();
      button.onclick = () => {
        pending = null;
        byId("action").hidden = true;
        render(report);
        status("Saved scan.");
      };
      root.append(button);
    }
    if (!entries.length) root.textContent = "No saved scans.";
  } catch { root.textContent = "Start the local API to view history."; }
}
byId("history").ontoggle = () => { if (byId("history").open) history(); };

byId("audit").onclick = async () => {
  byId("audit").disabled = true;
  byId("report").hidden = byId("action").hidden = byId("preview").hidden = true;
  pending = preview = null;
  try {
    const tab = await activeTab();
    const [frame] = await chrome.scripting.executeScript({target: {tabId: tab.id}, files: ["content.js"]});
    const target = {documentId: frame.documentId};
    const screenshot = await chrome.tabs.captureVisibleTab(tab.windowId, {format: "jpeg", quality: 90});
    const current = await activeTab();
    if (current.id !== tab.id || current.url !== tab.url) throw new Error("The checkout changed. Audit again.");
    const signals = await chrome.tabs.sendMessage(tab.id, {action: "COLLECT_SIGNALS"}, target);
    const img = new Image();
    img.src = screenshot;
    await img.decode();
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    canvas.getContext("2d").drawImage(img, 0, 0);
    preview = {tabId: tab.id, target, signals};
    byId("preview").hidden = false;
    status("Review the screenshot before sending.");
  } catch (error) { status(error.message); }
  finally { byId("audit").disabled = false; }
};

byId("send").onclick = async () => {
  if (!preview) return;
  const {tabId, target, signals} = preview;
  preview = null;
  byId("preview").hidden = true;
  byId("audit").disabled = true;
  status("Auditing checkout. Completed reports appear in Saved scans.");
  try {
    const {report, id, error} = await chrome.runtime.sendMessage({
      action: "SAVE_AUDIT", image: canvas.toDataURL("image/jpeg", 0.9), signals
    });
    if (error) throw new Error(error);
    render(report);
    const ids = new Set(report.detected_patterns.map(p => p.control_id).filter(Boolean));
    const boxes = (signals?.checked_checkboxes || []).filter(box => ids.has(box.control_id) && box.editable);
    if (boxes.length) {
      pending = {tabId, target, id, controls: boxes.map(box => box.control_id)};
      byId("targets").textContent = "Selected for removal: " + boxes.map(box => box.label).join(", ");
      byId("action").hidden = false;
    }
    if (byId("history").open) await history();
    status("Audit complete.");
  } catch (error) { status("Audit unavailable. " + error.message); }
  finally { byId("audit").disabled = false; }
};

byId("uncheck").onclick = async () => {
  if (!pending) return;
  const {tabId, target, id, controls} = pending;
  pending = null;
  byId("action").hidden = true;
  byId("audit").disabled = true;
  try {
    if ((await activeTab()).id !== tabId) throw new Error("The active tab changed. Audit it again.");
    const result = await chrome.tabs.sendMessage(tabId, {action: "UNCHECK_ADDONS", control_ids: controls}, target);
    const response = await fetch(AUDIT_API + "/history/" + id + "/removal", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({...result, control_id: controls[0]})
    });
    if (!response.ok) throw new Error("Could not save the follow-up. Review the checkout.");
    byId("observation").textContent = (await response.json()).observation;
    status("Page checked after removal.");
  } catch (error) { status(error.message); }
  finally { byId("audit").disabled = false; }
};
