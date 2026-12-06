importScripts("api.js");

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (message.action !== "SAVE_AUDIT" || sender.url !== chrome.runtime.getURL("popup.html")) return;
  async function upload() {
    const form = new FormData();
    form.append("image", await (await fetch(message.image)).blob(), "checkout.jpg");
    if (message.signals) form.append("dom_signals", JSON.stringify(message.signals));
    const response = await fetch(AUDIT_API + "/audit", {method: "POST", body: form});
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(typeof body.detail === "string" ? body.detail : "Audit failed.");
    }
    return {id: response.headers.get("X-Audit-Id"), report: await response.json()};
  }
  upload().then(respond, error => respond({error: error.message}));
  return true;
});
