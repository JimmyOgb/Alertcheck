(function () {
  "use strict";

  const loginView = document.getElementById("login-view");
  const appView = document.getElementById("app-view");
  const loginDomainBadge = document.getElementById("login-domain-badge");
  const appDomainBadge = document.getElementById("app-domain-badge");
  const demoPinBanner = document.getElementById("demo-pin-banner");
  const demoPinValue = document.getElementById("demo-pin-value");

  const loginForm = document.getElementById("login-form");
  const pinInput = document.getElementById("pin-input");
  const loginError = document.getElementById("login-error");
  const loginBtn = document.getElementById("login-btn");
  const lockBtn = document.getElementById("lock-btn");

  const verifyForm = document.getElementById("verify-form");
  const amountInput = document.getElementById("amount-input");
  const alertInput = document.getElementById("alert-input");
  const refInput = document.getElementById("ref-input");
  const checkBtn = document.getElementById("check-btn");
  const clearBtn = document.getElementById("clear-btn");
  const verifyFormError = document.getElementById("verify-form-error");
  const segButtons = Array.from(document.querySelectorAll(".seg-btn"));

  const resultSection = document.getElementById("result-section");
  const resultVerdict = document.getElementById("result-verdict");
  const resultParser = document.getElementById("result-parser");
  const injectionBadge = document.getElementById("injection-badge");
  const resultReason = document.getElementById("result-reason");
  const resultDetails = document.getElementById("result-details");
  const followupBox = document.getElementById("followup-box");
  const followupQuestion = document.getElementById("followup-question");
  const followupInput = document.getElementById("followup-input");
  const recheckBtn = document.getElementById("recheck-btn");

  const refreshSalesBtn = document.getElementById("refresh-sales-btn");
  const salesSummary = document.getElementById("sales-summary");
  const salesList = document.getElementById("sales-list");

  let selectedWindow = 30;

  function setDomainBadge(domain) {
    const norm = (domain || "unknown").toLowerCase();
    const label = norm === "test" ? "TEST MODE" : norm === "live" ? "LIVE MODE" : "UNKNOWN";
    const cls = norm === "test" ? "badge badge-test" : norm === "live" ? "badge badge-live" : "badge badge-unknown";
    loginDomainBadge.textContent = label;
    loginDomainBadge.className = cls;
    appDomainBadge.textContent = label;
    appDomainBadge.className = cls;
  }

  function showLogin() {
    appView.classList.add("hidden");
    loginView.classList.remove("hidden");
    pinInput.value = "";
    pinInput.focus();
  }

  function showApp() {
    loginView.classList.add("hidden");
    appView.classList.remove("hidden");
    loadSales();
  }

  function formatKobo(kobo) {
    const n = Number(kobo || 0) / 100;
    return n.toLocaleString("en-NG", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function verdictClass(verdict) {
    switch (verdict) {
      case "PAID": return "paid";
      case "NOT CONFIRMED": return "not-confirmed";
      case "ALREADY USED": return "already-used";
      case "NOT PAID": return "not-paid";
      default: return "error";
    }
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  async function apiFetch(url, options) {
    const resp = await fetch(url, Object.assign({ credentials: "same-origin" }, options || {}));
    if (resp.status === 401 && url !== "/api/auth/login") {
      showLogin();
    }
    return resp;
  }

  async function boot() {
    try {
      const [pubResp, sessResp] = await Promise.all([
        apiFetch("/api/public-config"),
        apiFetch("/api/session"),
      ]);
      const pub = pubResp.ok ? await pubResp.json() : {};
      const sess = sessResp.ok ? await sessResp.json() : {};
      const domain = sess.paystack_domain || pub.paystack_domain || "unknown";
      setDomainBadge(domain);

      if (pub.demo_pin) {
        demoPinValue.textContent = pub.demo_pin;
        demoPinBanner.classList.remove("hidden");
      } else {
        demoPinBanner.classList.add("hidden");
      }

      if (sess.authenticated) {
        showApp();
      } else {
        showLogin();
      }
    } catch (_err) {
      showLogin();
    }
  }

  loginForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    loginError.classList.add("hidden");
    loginBtn.disabled = true;
    loginBtn.textContent = "Checking PIN…";
    try {
      const resp = await apiFetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pin: pinInput.value.trim() }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        let msg = "Invalid PIN";
        if (resp.status === 429 && data.detail && data.detail.retry_after) {
          msg = `Too many failed attempts. Try again in ${data.detail.retry_after}s.`;
        } else if (typeof data.detail === "string") {
          msg = data.detail;
        }
        loginError.textContent = msg;
        loginError.classList.remove("hidden");
        return;
      }
      setDomainBadge(data.paystack_domain);
      showApp();
    } catch (_err) {
      loginError.textContent = "Network error. Please retry.";
      loginError.classList.remove("hidden");
    } finally {
      loginBtn.disabled = false;
      loginBtn.textContent = "Unlock Counter";
    }
  });

  lockBtn.addEventListener("click", async () => {
    await apiFetch("/api/auth/logout", { method: "POST" }).catch(() => {});
    resultSection.classList.add("hidden");
    showLogin();
  });

  segButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      segButtons.forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      selectedWindow = Number(btn.dataset.window);
    });
  });

  clearBtn.addEventListener("click", () => {
    amountInput.value = "";
    alertInput.value = "";
    refInput.value = "";
    followupInput.value = "";
    verifyFormError.classList.add("hidden");
    resultSection.classList.add("hidden");
    amountInput.focus();
  });

  function renderResult(data) {
    const v = data.verdict || "ERROR";
    if (data.paystack_domain && data.paystack_domain !== "unknown") {
      setDomainBadge(data.paystack_domain);
    }

    resultSection.className = `result-banner verdict-${verdictClass(v)}`;
    resultVerdict.textContent = v;
    resultParser.textContent = data.parser_mode ? `parser: ${data.parser_mode}` : "";
    resultReason.textContent = data.reason || "";

    if (data.prompt_injection_detected) {
      injectionBadge.classList.remove("hidden");
    } else {
      injectionBadge.classList.add("hidden");
    }

    const detailLines = [];
    if (data.matched_transaction) {
      const tx = data.matched_transaction;
      detailLines.push(`<div><strong>Reference:</strong> ${escapeHtml(tx.reference)}</div>`);
      detailLines.push(`<div><strong>Amount:</strong> ₦${escapeHtml(tx.amount_ngn)} (${escapeHtml((tx.domain || "").toUpperCase())})</div>`);
      detailLines.push(`<div><strong>Payer:</strong> ${escapeHtml(tx.sender_display)}</div>`);
      detailLines.push(`<div><strong>Channel:</strong> ${escapeHtml(tx.channel || "—")} · <strong>Paid at:</strong> ${escapeHtml(tx.paid_at || "—")}</div>`);
    }
    if (data.prior_claim) {
      const pc = data.prior_claim;
      detailLines.push(`<div><strong>Already Claimed Sale #${escapeHtml(pc.sale_id)}:</strong> Ref ${escapeHtml(pc.reference)}</div>`);
      detailLines.push(`<div><strong>Original Claimed At:</strong> ${escapeHtml(pc.claimed_at)} (₦${escapeHtml(pc.amount_ngn)})</div>`);
    }

    if (detailLines.length) {
      resultDetails.innerHTML = detailLines.join("");
      resultDetails.classList.remove("hidden");
    } else {
      resultDetails.innerHTML = "";
      resultDetails.classList.add("hidden");
    }

    if (v === "NOT CONFIRMED" && data.question) {
      followupQuestion.textContent = data.question;
      followupBox.classList.remove("hidden");
    } else {
      followupBox.classList.add("hidden");
      followupInput.value = "";
    }

    resultSection.classList.remove("hidden");
    resultSection.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  async function runVerify(hintText) {
    verifyFormError.classList.add("hidden");
    const amt = amountInput.value.trim();
    if (!amt) {
      verifyFormError.textContent = "Enter the expected sale amount in Naira.";
      verifyFormError.classList.remove("hidden");
      return;
    }

    checkBtn.disabled = true;
    recheckBtn.disabled = true;
    checkBtn.textContent = "Checking Paystack…";

    try {
      const resp = await apiFetch("/api/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          expected_amount_ngn: amt,
          raw_alert_text: alertInput.value.trim(),
          manual_reference: refInput.value.trim(),
          clarification_hint: (hintText || "").trim(),
          window_minutes: selectedWindow,
        }),
      });
      if (resp.status === 401) {
        return;
      }
      const data = await resp.json().catch(() => ({}));
      if (resp.status === 422) {
        verifyFormError.textContent = typeof data.detail === "string" ? data.detail : "Invalid verification input.";
        verifyFormError.classList.remove("hidden");
        return;
      }
      renderResult(data);
      loadSales();
    } catch (_err) {
      renderResult({
        verdict: "ERROR",
        reason: "Network error reaching AlertCheck server — do not hand over goods.",
      });
    } finally {
      checkBtn.disabled = false;
      recheckBtn.disabled = false;
      checkBtn.textContent = "Check Payment";
    }
  }

  verifyForm.addEventListener("submit", (e) => {
    e.preventDefault();
    runVerify("");
  });

  recheckBtn.addEventListener("click", () => {
    runVerify(followupInput.value);
  });

  async function loadSales() {
    try {
      const resp = await apiFetch("/api/sales?limit=20");
      if (!resp.ok) return;
      const data = await resp.json();
      const sales = data.claimed_sales || [];
      const attempts = data.attempts || [];
      const totalKobo = sales.reduce((acc, s) => acc + Number(s.amount_kobo || 0), 0);

      salesSummary.textContent = `${data.date} (WAT) · ${sales.length} confirmed sale(s) · ₦${formatKobo(totalKobo)} · ${attempts.length} check(s)`;

      if (!attempts.length) {
        salesList.innerHTML = `<div class="check-row"><div class="check-row-meta">No checks logged yet today.</div></div>`;
        return;
      }

      salesList.innerHTML = attempts
        .map((a) => {
          const cls = verdictClass(a.verdict);
          const refText = a.matched_reference || a.manual_reference || "—";
          return `
            <div class="check-row">
              <div class="check-row-top">
                <span>₦${formatKobo(a.expected_kobo)}</span>
                <span class="tag tag-${cls}">${escapeHtml(a.verdict)}</span>
              </div>
              <div class="check-row-meta">${escapeHtml(a.reason)}</div>
              <div class="check-row-meta">Ref: ${escapeHtml(refText)} · ${escapeHtml(a.attempted_at)} · ${escapeHtml(a.parser_mode)}</div>
            </div>
          `;
        })
        .join("");
    } catch (_err) {
      salesSummary.textContent = "Could not load today's checks.";
    }
  }

  refreshSalesBtn.addEventListener("click", loadSales);

  boot();
})();
