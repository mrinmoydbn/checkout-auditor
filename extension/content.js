(() => {
  // Chrome reuses this isolated world when the popup opens again.
  if (globalThis.checkoutAuditorInstalled) return;
  globalThis.checkoutAuditorInstalled = true;
  const scanned = new Map();
  let scannedUrl;
  let lastTimers = new Map();

  function selectorFor(input) {
    if (input.id) {
      const id = "#" + CSS.escape(input.id);
      if (document.querySelectorAll(id).length === 1) return id;
    }
    const path = [];
    for (let node = input; node.parentElement; node = node.parentElement) {
      const position = Array.prototype.indexOf.call(node.parentElement.children, node) + 1;
      path.unshift(node.localName + ":nth-child(" + position + ")");
    }
    return "html > " + path.join(" > ");
  }

  function labelFor(input) {
    const refs = (input.getAttribute("aria-labelledby") || "").split(/\s+/);
    const labelledBy = refs.map(id => document.getElementById(id)?.innerText || "").join(" ").trim();
    const labels = Array.from(input.labels || [], node => node.innerText).join(" ").trim();
    const text = labelledBy || input.getAttribute("aria-label") || labels ||
      input.parentElement?.innerText || "";
    return text.replace(/\s+/g, " ").trim().slice(0, 200);
  }

  function editable(input) {
    return input.matches('input[type="checkbox"]:checked') &&
      !input.matches(':disabled, :required, [aria-required="true"], [aria-disabled="true"]') &&
      !input.closest("[inert]");
  }

  function pageTotal() {
    const matches = [...document.body.innerText.matchAll(/(?:^|\n)\s*(?:grand total|order total|final total|total payable|amount payable|total)\s*[:\s]*(₹|INR|Rs\.?|\$|USD|€|EUR|£|GBP)\s*([\d,]+(?:\.\d+)?)\s*(?=\n|$)/gi)];
    const values = new Set(matches.map(m => m[1] + " " + m[2]));
    return values.size === 1 ? [...values][0] : null;
  }

  function choiceSignals() {
    return Array.from(document.querySelectorAll('button, a, [role="button"]'))
      .filter(el => el.getClientRects().length && el.innerText?.trim())
      .slice(0, 60).map(el => {
        const css = getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        let background = css.backgroundColor;
        for (let p = el.parentElement; background === "rgba(0, 0, 0, 0)" && p; p = p.parentElement) {
          background = getComputedStyle(p).backgroundColor;
        }
        const group = el.closest('fieldset, dialog, [role="dialog"], [role="group"]') || el.parentElement;
        return {group: group ? selectorFor(group) : null,
          label: el.innerText.trim().slice(0, 100), width: Math.round(rect.width),
          height: Math.round(rect.height), font: css.fontSize, color: css.color,
          background, opacity: css.opacity, visibility: css.visibility};
      });
  }

  function collect() {
    scanned.clear();
    if (scannedUrl !== location.href) lastTimers.clear();
    scannedUrl = location.href;
    const checked_checkboxes = Array.from(document.querySelectorAll('input[type="checkbox"]:checked'), input => {
      const label = labelFor(input);
      const selector = selectorFor(input);
      const control_id = Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-");
      scanned.set(control_id, {input, label, selector});
      return {control_id, label, selector, default_checked: input.defaultChecked, editable: editable(input)};
    });
    const urgency = /\b(?:\d{1,3}:[0-5]\d|only\s+\d+\s+(?:\w+\s+)?left|hurry|selling fast|almost gone|low stock|limited (?:time|stock)|ends in|expires in|last chance)\b/i;
    const urgency_text = new Set();
    const timers = new Map();
    const timer_restarts = [];
    for (const line of document.body.innerText.split("\n")) {
      const match = urgency.exec(line);
      if (match) urgency_text.add(line.slice(Math.max(0, match.index - 60), match.index + 140).trim());
      const clock = /\b(\d{1,3}):([0-5]\d)\b/.exec(line);
      if (clock && /ends|expires|offer|remaining/i.test(line)) {
        const key = line.replace(clock[0], "{timer}").trim().slice(0, 140);
        const expired = Number(clock[1]) === 0 && Number(clock[2]) === 0;
        if (!expired && lastTimers.get(key) === true) timer_restarts.push(line.trim().slice(0, 140));
        timers.set(key, expired);
      }
      if (urgency_text.size === 40) break;
    }
    lastTimers = timers;
    return {checked_checkboxes, urgency_text: [...urgency_text], timer_restarts, choices: choiceSignals()};
  }

  chrome.runtime.onMessage.addListener((message, sender, reply) => {
    if (sender.id !== chrome.runtime.id) return;
    if (message.action === "COLLECT_SIGNALS") reply(collect());
    if (message.action === "UNCHECK_ADDONS" && Array.isArray(message.control_ids)) {
      const before = pageTotal();
      let changed = 0;
      for (const id of new Set(message.control_ids)) {
        const saved = scanned.get(id);
        if (!saved || scannedUrl !== location.href) continue;
        const {input, label, selector} = saved;
        if (!input.isConnected || document.querySelector(selector) !== input ||
            !label || labelFor(input) !== label || !editable(input)) continue;
        scanned.delete(id);
        input.animate([{outline: "3px solid #00815e"}, {outline: "3px solid transparent"}], 1800);
        // Native checkbox activation lets controlled checkout forms update their totals.
        input.click();
        if (!input.checked) changed++;
      }
      // Allow asynchronous checkout recalculation before reading the page again.
      setTimeout(() => reply({changed, before, after: scannedUrl === location.href ? pageTotal() : null}), 1800);
      return true;
    }
  });
})();
