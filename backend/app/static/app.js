const API = "";
let cases = [];
let activeCaseId = null;
let isDemoMode = true;
const extractingDocs = new Set();
let extractionTicker = null;
let extractionTick = 0;
const EXTRACTION_MESSAGES = [
  "Preparing document for extraction",
  "Reading document content",
  "Extracting financial fields",
  "Validating extracted information",
  "Preparing results for review",
];
let queueShowAll = false;
let queueItems = [];
let demoToday = null;

const $ = (id) => document.getElementById(id);
const money = (amount) => new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 }).format(Number(amount || 0));
const dateLabel = (value) => value ? new Date(`${value}T00:00:00`).toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" }) : "-";
const dateOnly = (value) => {
  if (!value) return null;
  const [year, month, day] = String(value).slice(0, 10).split("-").map(Number);
  return Number.isFinite(year) && Number.isFinite(month) && Number.isFinite(day)
    ? new Date(Date.UTC(year, month - 1, day))
    : null;
};
function referenceDate() {
  if (isDemoMode && demoToday) return dateOnly(demoToday);
  const now = new Date();
  return new Date(Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()));
}
function updateDateLabel() {
  const label = $("today-label");
  if (!label) return;
  const value = referenceDate() || new Date();
  const formatted = value.toLocaleDateString("en-IN", {
    weekday: "short", day: "2-digit", month: "short", year: "numeric",
    timeZone: isDemoMode ? "UTC" : undefined,
  });
  label.textContent = isDemoMode ? `Demo as of ${formatted}` : formatted;
}
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]));

function statusClass(status) {
  if (status === "Needs review") return "review";
  if (status === "Overdue") return "overdue";
  if (status === "Paid") return "paid";
  if (status.startsWith("Resolved")) return "resolved";
  return "awaiting";
}
function priorityClass(priority) { return String(priority || "Low").toLowerCase(); }
function toast(message) {
  const node = $("toast"); node.textContent = message; node.classList.remove("hidden");
  clearTimeout(toast.timer); toast.timer = setTimeout(() => node.classList.add("hidden"), 3200);
}
function csrfToken() {
  const item = document.cookie.split("; ").find((part) => part.startsWith("cleardue_csrf="));
  return item ? decodeURIComponent(item.slice("cleardue_csrf=".length)) : "";
}

async function request(url, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = new Headers(options.headers || {});
  if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) headers.set("X-CSRF-Token", csrfToken());
  const response = await fetch(`${API}${url}`, { ...options, headers, credentials: "same-origin" });
  if (response.status === 401) {
    if (isDemoMode) throw new Error("This action requires operator sign-in.");
    window.location.assign("/login");
    throw new Error("Session expired. Please sign in again.");
  }
  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try { const payload = await response.json(); detail = typeof payload.detail === "string" ? payload.detail : JSON.stringify(payload.detail); } catch (_) {}
    throw new Error(detail);
  }
  if (response.status === 204) return null;
  return response.json();
}

function apiPath(path) {
  if (!isDemoMode) return path;
  if (path === "/api/cases") return "/api/demo/cases";
  if (path.startsWith("/api/action-queue")) return path.replace("/api/action-queue", "/api/demo/action-queue");
  const caseMatch = path.match(/^\/api\/cases\/(\d+)$/);
  if (caseMatch) return `/api/demo/cases/${caseMatch[1]}`;
  const docMatch = path.match(/^\/api\/documents\/(\d+)\/download$/);
  if (docMatch) return `/api/demo/documents/${docMatch[1]}/download`;
  return path;
}

function configureWorkspaceMode() {
  const demoBanner = $("demo-banner");
  const loginLink = $("operator-login-link");
  const logoutBtn = $("logout-button");
  const newCaseBtn = $("new-case-button");
  const modeTag = $("workspace-mode-tag");
  const subtitle = $("workspace-subtitle");
  const name = $("workspace-name");
  const avatar = $("workspace-avatar");
  const topAvatar = $("top-avatar");
  if (isDemoMode) {
    if (demoBanner) demoBanner.classList.remove("hidden");
    if (loginLink) loginLink.classList.remove("hidden");
    if (logoutBtn) logoutBtn.classList.add("hidden");
    if (newCaseBtn) {
      newCaseBtn.disabled = true;
      newCaseBtn.title = "Read-only demo. Use Operator Login to manage real cases.";
      newCaseBtn.innerHTML = '<span>+</span>New receivable';
    }
    if (modeTag) modeTag.innerHTML = '<span class="pulse"></span>DEMO ENVIRONMENT &middot; SYNTHETIC DATA';
    if (subtitle) subtitle.textContent = "Public demo workspace (read-only)";
    if (name) name.textContent = "Acme Receivables (Demo)";
    if (avatar) avatar.textContent = "DM";
    if (topAvatar) topAvatar.textContent = "DM";
  } else {
    if (demoBanner) demoBanner.classList.add("hidden");
    if (loginLink) loginLink.classList.add("hidden");
    if (logoutBtn) logoutBtn.classList.remove("hidden");
    if (newCaseBtn) {
      newCaseBtn.disabled = false;
      newCaseBtn.title = "";
      newCaseBtn.innerHTML = '<span>+</span>New receivable';
    }
    if (modeTag) modeTag.innerHTML = '<span class="pulse"></span>OPERATOR WORKSPACE &middot; AUTHENTICATED';
    if (subtitle) subtitle.textContent = "Single-operator workspace";
    if (name) name.textContent = "Acme Receivables";
    if (avatar) avatar.textContent = "AR";
    if (topAvatar) topAvatar.textContent = "AR";
  }
  updateDateLabel();
}

function demoReadOnlyNotice(actionLabel) {
  return `<div class="demo-readonly-note" role="note"><strong>Read-only demo:</strong> ${esc(actionLabel)} is unavailable in the public demo. <a href="/login">Operator Login</a> is required to manage real cases.</div>`;
}

async function loadCases() {
  try {
    cases = await request(apiPath("/api/cases"));
    renderDashboard();
    await loadActionQueue();
  } catch (error) {
    $("case-table-body").innerHTML = `<tr><td colspan="7" class="loading-cell">Could not load data: ${esc(error.message)}. ${isDemoMode ? "Public demo data could not be loaded." : "Check that the API is running."}</td></tr>`;
    renderActionQueueError(error.message);
  }
}

async function loadActionQueue() {
  const limit = queueShowAll ? 500 : 5;
  try {
    queueItems = await request(apiPath(`/api/action-queue?limit=${limit}`));
    renderActionQueue();
  } catch (error) {
    renderActionQueueError(error.message);
  }
}

function renderActionQueueError(message) {
  const el = $("action-queue-body");
  if (!el) return;
  el.innerHTML = `<div class="empty-cell">Could not load action queue: ${esc(message)}</div>`;
  const count = $("queue-count"); if (count) count.textContent = "-";
}

function priorityBadgeClass(category) {
  const c = String(category || "").toUpperCase();
  if (c === "HIGH") return "queue-priority high";
  if (c === "MEDIUM") return "queue-priority medium";
  return "queue-priority low";
}

function renderActionQueue() {
  const el = $("action-queue-body");
  if (!el) return;
  const count = $("queue-count");
  const meta = $("queue-meta");
  const toggle = $("toggle-queue-view");
  if (toggle) toggle.textContent = queueShowAll ? "Show top 5" : "View all prioritised";

  if (!queueItems.length) {
    el.innerHTML = `<div class="queue-empty"><strong>No receivables need action right now.</strong><span>Paid and zero-outstanding cases are excluded. New unpaid cases will appear here automatically.</span></div>`;
    if (count) count.textContent = "No eligible cases";
    if (meta) meta.textContent = "Prioritised from current case data";
    return;
  }

  if (count) count.textContent = `Showing ${queueItems.length} prioritised case${queueItems.length === 1 ? "" : "s"}`;
  if (meta) meta.textContent = queueShowAll ? "Showing all eligible prioritised cases" : "Showing top 5 cases to investigate first";

  el.innerHTML = queueItems.map((item, index) => {
    const overdue = Number(item.days_overdue || 0);
    const due = dateOnly(item.due_date);
    const reference = referenceDate();
    const daysUntilDue = due && reference ? Math.round((due.getTime() - reference.getTime()) / 86400000) : null;
    let dueLine = dateLabel(item.due_date);
    if (overdue > 0) {
      dueLine += ` <span class="queue-overdue">(${overdue} day${overdue === 1 ? "" : "s"} overdue)</span>`;
    } else if (daysUntilDue !== null && daysUntilDue <= 7) {
      const dueSoonLabel = daysUntilDue === 0
        ? "due today"
        : `due in ${daysUntilDue} day${daysUntilDue === 1 ? "" : "s"}`;
      dueLine += ` <span class="queue-due-soon">(${dueSoonLabel})</span>`;
    }
    const actions = (item.recommended_actions || []).slice(0, 2);
    const actionText = actions.length ? esc(actions.join(" ")) : "Review this case.";
    const breakdown = item.score_breakdown || {};
    const parts = [
      ["Overdue", breakdown.overdue],
      ["Exposure", breakdown.outstanding_exposure],
      ["Amount mismatch", breakdown.amount_mismatch],
      ["Quantity", breakdown.quantity_discrepancy],
      ["Missing evidence", breakdown.missing_evidence],
    ].filter(([, v]) => v && Number(v.points) > 0)
     .map(([label, v]) => `${label} ${v.points}/${v.max_points}`);
    const why = parts.length ? parts.join(" | ") : "No active risk points";

    return `
      <button class="queue-item" data-queue-case-id="${item.case_id}" type="button">
        <div class="queue-rank">${index + 1}</div>
        <div class="queue-main">
          <div class="queue-topline">
            <div class="queue-buyer"><strong>${esc(item.buyer_name)}</strong><span>${esc(item.invoice_number)} | PO ${esc(item.po_number)}</span></div>
            <div class="queue-score-block">
              <span class="${priorityBadgeClass(item.priority_category)}">${esc(item.priority_category)}</span>
              <div class="queue-score">${Number(item.priority_score)}/${Number(item.max_score || 100)}</div>
            </div>
          </div>
          <div class="queue-facts">
            <span><span class="queue-fact-label">Outstanding</span> <strong>${money(item.outstanding_amount)}</strong></span>
            <span><span class="queue-fact-label">Due</span> <strong>${dueLine}</strong></span>
            <span><span class="queue-fact-label">Status</span> <strong>${esc(item.status || "-")}</strong></span>
          </div>
          <div class="queue-reason"><span class="queue-fact-label">Why now</span> ${esc(item.reason || "")}</div>
          <div class="queue-reason"><span class="queue-fact-label">Score</span> ${esc(why)}</div>
          <div class="queue-action"><span class="queue-fact-label">Next action</span> ${actionText}</div>
        </div>
        <div class="queue-open">Open &rsaquo;</div>
      </button>`;
  }).join("");

  el.querySelectorAll("[data-queue-case-id]").forEach(node => {
    node.addEventListener("click", () => openCase(Number(node.dataset.queueCaseId)));
  });
}
function renderDashboard() {
  const open = cases.filter(c => c.status !== "Paid");
  const outstanding = open.reduce((sum, c) => sum + Number(c.outstanding_amount || 0), 0);
  $("metric-outstanding").textContent = money(outstanding);
  $("metric-review").textContent = cases.filter(c => c.status === "Needs review").length;
  $("metric-overdue").textContent = cases.filter(c => c.status === "Overdue").length;
  $("metric-paid").textContent = cases.filter(c => c.status === "Paid").length;
  $("nav-count").textContent = cases.length;
  const query = $("search-input").value.trim().toLowerCase();
  const filter = $("status-filter").value;
  const visible = cases.filter(c => {
    const matchesQuery = !query || `${c.buyer_name} ${c.invoice_number} ${c.po_number}`.toLowerCase().includes(query);
    const matchesStatus = filter === "all" || c.status === filter;
    return matchesQuery && matchesStatus;
  });
  $("case-count").textContent = `Showing ${visible.length} of ${cases.length} cases`;
  if (!visible.length) {
    $("case-table-body").innerHTML = `<tr><td colspan="7" class="empty-cell">No receivables match this view.</td></tr>`;
    return;
  }
  $("case-table-body").innerHTML = visible.map(c => `
    <tr data-case-id="${c.id}">
      <td><div class="buyer-cell"><strong>${esc(c.buyer_name)}</strong><span>${esc(c.invoice_number)} | PO ${esc(c.po_number)}</span></div></td>
      <td>${dateLabel(c.due_date)}</td>
      <td class="amount">${money(c.invoice_amount)}</td>
      <td class="amount ${Number(c.outstanding_amount) === 0 ? "muted" : ""}">${money(c.outstanding_amount)}</td>
      <td><span class="status-pill ${statusClass(c.status)}">${esc(c.status)}</span></td>
      <td><span class="priority-pill ${priorityClass(c.priority)}"><span class="priority-dot" aria-hidden="true"></span>${esc(c.priority)}</span></td>
      <td class="row-arrow">&rsaquo;</td>
    </tr>`).join("");
  document.querySelectorAll("[data-case-id]").forEach(row => row.addEventListener("click", () => openCase(Number(row.dataset.caseId))));
}

function openModal() { $("case-modal-overlay").classList.remove("hidden"); }
function closeModal() { $("case-modal-overlay").classList.add("hidden"); $("new-case-form").reset(); $("form-error").classList.add("hidden"); }

async function createCase(event) {
  event.preventDefault();
  const form = new FormData(event.target);
  const payload = {};
  for (const [key, value] of form.entries()) {
    if (value === "") { payload[key] = null; continue; }
    if (["invoice_amount", "po_amount", "amount_received", "invoiced_quantity", "ordered_quantity", "delivered_quantity"].includes(key)) payload[key] = Number(value);
    else payload[key] = value;
  }
  const button = $("create-case-submit"); button.disabled = true; button.textContent = "Creating...";
  try {
    const created = await request("/api/cases", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    closeModal(); await loadCases(); toast("Receivable created and reconciled."); openCase(created.id);
  } catch (error) {
    $("form-error").textContent = error.message; $("form-error").classList.remove("hidden");
  } finally { button.disabled = false; button.innerHTML = 'Create and reconcile <span>&rarr;</span>'; }
}

function detailMetric(label, value) { return `<div class="detail-metric"><span>${label}</span><strong>${value}</strong></div>`; }
function renderCaseDetails(c) {
  $("drawer-case-id").textContent = `RECEIVABLE CASE #${String(c.id).padStart(4, "0")}`;
  $("drawer-title").textContent = c.buyer_name;
  const issueHtml = c.issues.length ? c.issues.map(issue => `
    <div class="issue-card ${issue.severity === "high" ? "high" : ""}">
      <div class="issue-title">${esc(issue.title)}</div><div class="issue-detail">${esc(issue.detail)}</div>
      <div class="issue-action"><strong>Next step:</strong> ${esc(issue.recommended_action)}</div>
    </div>`).join("") : `<div class="success-note">No reconciliation discrepancies are currently recorded. Confirm the supporting documents before sending a follow-up.</div>`;
  const docs = c.documents.length ? c.documents.map(renderDocumentCard).join("") : `<div class="muted-note">No supporting files attached yet.</div>`;
  const history = c.actions.length ? c.actions.slice().reverse().map(a => `<div class="document-row"><span>${esc(a.description)}</span><strong>${new Date(a.created_at).toLocaleDateString("en-IN", {day:"2-digit",month:"short"})}</strong></div>`).join("") : `<div class="muted-note">No activity recorded.</div>`;
  const operatorActions = !isDemoMode ? `
    <div class="drawer-actions"><button class="secondary-button" id="mark-resolved">Mark operationally resolved</button><button class="secondary-button" id="delete-case">Delete case</button></div>
    <div class="muted-note" style="margin-top:12px">Marking a case resolved does not verify that payment has cleared. Check your bank or accounting system separately.</div>`
    : demoReadOnlyNotice("Case updates, uploads, extraction, and deletion");
  const uploadBlock = !isDemoMode ? `
    <div class="upload-row"><select id="document-type"><option value="invoice">Invoice</option><option value="purchase_order">Purchase order</option><option value="delivery_proof">Delivery proof</option><option value="other">Other</option></select><label class="upload-label">&plus; Attach file<input type="file" id="document-file" accept=".pdf,.png,.jpg,.jpeg,.txt,.docx,.xlsx,.csv" /></label></div>
    <div class="muted-note">Choose "Extract with Gemini" to send a document to Google's Gemini API for structured field extraction. Review the result before applying it to this case. No document is sent for extraction automatically.</div>`
    : `<div class="muted-note">Sample supporting documents are available to view. Upload and AI extraction are available in operator mode only.</div>`;
  const reconcileBlock = !isDemoMode ? `<button class="small-button" id="rerun-reconcile"> Run reconciliation again</button>` : `<div class="muted-note" style="margin-top:10px">Reconciliation is precomputed from the sample case data in this public demo.</div>`;
  const draftLabel = isDemoMode ? "View sample follow-up draft" : "Generate follow-up draft";
  const draftHelp = isDemoMode
    ? "This sample draft is generated from the visible demo case findings for review. Public demo mode does not save activity or send messages."
    : "Generate a draft for human review. ClearDue never sends it automatically. The draft is based on the current reconciliation findings and stored case data.";
  $("drawer-content").innerHTML = `
    <div class="detail-summary">${detailMetric("OUTSTANDING", money(c.outstanding_amount))}${detailMetric("INVOICE VALUE", money(c.invoice_amount))}${detailMetric("STATUS", `<span class="status-pill ${statusClass(c.status)}">${esc(c.status)}</span>`)}${detailMetric("PRIORITY", `<span class="priority-pill ${priorityClass(c.priority)}"><span class="priority-dot" aria-hidden="true"></span>${esc(c.priority)}</span>`)}</div>
    <div class="drawer-section"><h3>Reconciliation findings</h3>${issueHtml}${reconcileBlock}</div>
    <div class="drawer-section"><h3>Source figures</h3><div class="meta-list">
      <div class="meta-item"><span>Invoice / PO</span><strong>${esc(c.invoice_number)} / ${esc(c.po_number)}</strong></div>
      <div class="meta-item"><span>Due date</span><strong>${dateLabel(c.due_date)}</strong></div>
      <div class="meta-item"><span>Invoice / PO value</span><strong>${money(c.invoice_amount)} / ${money(c.po_amount)}</strong></div>
      <div class="meta-item"><span>Received</span><strong>${money(c.amount_received)}</strong></div>
      <div class="meta-item"><span>Invoiced / ordered qty</span><strong>${Number(c.invoiced_quantity)} / ${Number(c.ordered_quantity)}</strong></div>
      <div class="meta-item"><span>Delivered qty</span><strong>${c.delivered_quantity == null ? "Not recorded" : Number(c.delivered_quantity)}</strong></div>
    </div>${c.notes ? `<div class="issue-detail" style="margin-top:12px">${esc(c.notes)}</div>` : ""}</div>
    <div class="drawer-section"><h3>Supporting documents</h3>${docs}${uploadBlock}</div>
    <div class="drawer-section"><h3>Follow-up communication</h3><p class="muted-note">${draftHelp}</p><div class="drawer-actions" style="margin-top:0"><button class="small-button" id="generate-draft">${draftLabel}</button><span class="muted-note" id="draft-status-note" style="margin-top:0"></span></div><div id="draft-result"></div></div>
    <div class="drawer-section"><h3>Activity</h3>${history}</div>
    ${operatorActions}`;
  if (!isDemoMode) {
    const rerun = $("rerun-reconcile");
    if (rerun) rerun.addEventListener("click", async () => { try { await request(`/api/cases/${c.id}/reconcile`, { method: "POST" }); await refreshActiveCase(); toast("Reconciliation completed."); } catch (e) { toast(e.message); } });
    const fileInput = $("document-file");
    if (fileInput) fileInput.addEventListener("change", uploadSelectedFile);
    document.querySelectorAll("[data-extract-document]").forEach(button => button.addEventListener("click", () => extractDocument(Number(button.dataset.extractDocument), button)));
    document.querySelectorAll("[data-apply-extraction]").forEach(button => button.addEventListener("click", () => applyExtraction(Number(button.dataset.applyExtraction), button)));
    const resolveBtn = $("mark-resolved");
    if (resolveBtn) resolveBtn.addEventListener("click", async () => { try { await request(`/api/cases/${c.id}/mark-resolved`, { method: "POST" }); await refreshActiveCase(); await loadCases(); toast("Case marked operationally resolved."); } catch (e) { toast(e.message); } });
    const deleteBtn = $("delete-case");
    if (deleteBtn) deleteBtn.addEventListener("click", async () => { if (!confirm("Delete this case and its attached files? This cannot be undone.")) return; try { await request(`/api/cases/${c.id}`, { method: "DELETE" }); closeDrawer(); await loadCases(); toast("Case deleted."); } catch (e) { toast(e.message); } });
  }
  const draftBtn = $("generate-draft");
  if (draftBtn) draftBtn.addEventListener("click", generateDraft);
}

async function openCase(id) {
  activeCaseId = id; $("drawer-backdrop").classList.remove("hidden"); $("detail-drawer").classList.remove("hidden");
  await refreshActiveCase();
}
async function refreshActiveCase() {
  if (!activeCaseId) return;
  try {
    const c = await request(apiPath(`/api/cases/${activeCaseId}`));
    // keep local cache in sync so fingerprint uses fresh data
    const idx = cases.findIndex(x => x.id === c.id);
    if (idx >= 0) cases[idx] = c; else cases.push(c);
    renderCaseDetails(c);
    restoreDraftForCase(c);
    // Queue depends on current case data; refresh in background.
    loadActionQueue().catch(() => {});
  } catch (e) { toast(e.message); }
}

function restoreDraftForCase(c) {
  if (isDemoMode) {
    const note = $("draft-status-note");
    if (note) note.textContent = "No draft generated yet.";
    return;
  }
  const state = getDraftState();
  const note = $("draft-status-note");
  if (!state || !state.draft) {
    if (note) note.textContent = "No draft generated yet.";
    return;
  }
  const fp = caseFingerprint(c);
  const stale = state.fingerprint && state.fingerprint !== fp;
  // If case data changed and draft was not manually edited, auto-regenerate is NOT done silently;
  // we mark stale and let the user regenerate. If edited, we also mark stale and keep edits.
  if (stale && !state.edited) {
    setDraftState({ ...state, stale: true });
    renderDraft(state.draft, { edited: false, stale: true });
    if (note) note.textContent = "Case data changed; regenerate draft to reflect latest findings.";
    return;
  }
  if (stale && state.edited) {
    setDraftState({ ...state, stale: true });
    renderDraft(state.draft, { edited: true, stale: true });
    if (note) note.textContent = "Case data changed; your edited draft was kept.";
    return;
  }
  renderDraft(state.draft, { edited: !!state.edited, stale: false });
  if (note) note.textContent = state.edited ? "Showing your edited draft." : "Draft matches current case data.";
}
function closeDrawer() { activeCaseId = null; $("drawer-backdrop").classList.add("hidden"); $("detail-drawer").classList.add("hidden"); }

function renderDocumentCard(document) {
  const typeLabel = document.document_type.replaceAll("_", " ");
  const activeExtraction = extractingDocs.has(document.id);
  const status = activeExtraction ? "processing" : (document.extraction_status || "not_started");
  const statusLabels = {
    not_started: "Not extracted",
    processing: "Processing extraction",
    ready_for_review: "Ready for review",
    failed: "Extraction failed",
  };
  const data = document.extraction_data || {};
  const fieldLabels = [
    ["buyer_name", "Buyer"], ["supplier_name", "Supplier"],
    ["invoice_number", "Invoice number"], ["purchase_order_number", "PO number"],
    ["invoice_date", "Invoice date"], ["due_date", "Due date"],
    ["invoice_total", "Invoice total"], ["purchase_order_total", "PO total"],
    ["quantity", `Quantity${data.unit_of_measure ? ` (${esc(data.unit_of_measure)})` : ""}`],
    ["currency", "Currency"],
  ];
  const extractedFields = fieldLabels.filter(([key]) => data[key] !== null && data[key] !== undefined && data[key] !== "");
  const applied = !!document.applied_at;
  const actionLabel = status === "processing"
    ? "Extracting."
    : status === "failed"
      ? "Retry extraction"
      : status === "ready_for_review"
        ? (applied ? "Re-extract" : "Re-extract")
        : "Extract with Gemini";
  const showReview = !activeExtraction && status === "ready_for_review";
  const review = showReview
    ? `<div class="extraction-review"><div class="extraction-review-top"><strong>Extracted fields</strong><span class="confidence-pill ${esc(data.confidence || "low")}">${esc(data.confidence || "low")} confidence</span></div>${extractedFields.length ? `<div class="extraction-fields">${extractedFields.map(([key, label]) => `<div><span>${label}</span><strong>${esc(data[key])}</strong></div>`).join("")}</div>` : `<div class="muted-note">No applicable fields were confidently extracted. Check the original document.</div>`}${(data.warnings || []).length ? `<div class="extraction-warnings"><strong>Review notes</strong><ul>${data.warnings.map(item => `<li>${esc(item)}</li>`).join("")}</ul></div>` : ""}${(data.uncertain_fields || []).length ? `<div class="muted-note">Uncertain or missing: ${esc(data.uncertain_fields.join(", "))}</div>` : ""}${!isDemoMode ? `<div class="extraction-actions"><button class="small-button" data-apply-extraction="${document.id}" ${applied ? "disabled" : ""}>${applied ? "Fields applied" : "Apply extracted fields"}</button><span>${applied ? "Applied. You can re-extract if the source document changed." : "Check values against the source file before applying."}</span></div>` : ""}</div>`
    : "";
  const processing = status === "processing"
    ? `<div class="extraction-progress" data-extraction-progress="${document.id}"><div class="extraction-progress-head"><span class="extraction-progress-label" aria-live="polite">Extracting fields <span class="extraction-dots" aria-hidden="true">.</span></span><span class="extraction-progress-note">Review required before applying</span></div><div class="extraction-progress-message" aria-live="polite">Preparing document for extraction</div><div class="extraction-progress-track" role="progressbar" aria-label="Document extraction in progress" aria-valuetext="In progress"><div class="extraction-progress-bar"><span class="extraction-progress-dot"></span><span class="extraction-progress-dot"></span><span class="extraction-progress-dot"></span></div></div></div>`
    : "";
  const error = status === "failed" && document.extraction_error ? `<div class="extraction-error" role="status">${esc(document.extraction_error)}</div>` : "";
  const buttonAttrs = activeExtraction ? 'disabled aria-busy="true"' : "";
  const downloadHref = isDemoMode ? `/api/demo/documents/${document.id}/download` : `/api/documents/${document.id}/download`;
  const actionButton = !isDemoMode ? `<button class="small-button" data-extract-document="${document.id}" ${buttonAttrs}>${actionLabel}</button>` : "";
  return `<div class="document-card ${activeExtraction ? "is-processing" : ""}" data-document-card="${document.id}"><div class="document-row"><a class="doc-link" href="${downloadHref}" target="_blank" rel="noopener">${esc(document.original_filename)}</a><strong>${esc(typeLabel)}</strong></div><div class="document-tools"><span class="extraction-status ${status}" data-extraction-status="${document.id}">${esc(statusLabels[status] || status)}</span>${actionButton}</div>${processing}${review}${error}</div>`;
}

function extractionDots() {
  return ".".repeat((extractionTick % 3) + 1);
}

function updateExtractionProgressUI() {
  const dots = extractionDots();
  const message = EXTRACTION_MESSAGES[Math.floor(extractionTick / 2) % EXTRACTION_MESSAGES.length];
  document.querySelectorAll("[data-extraction-progress]").forEach((el) => {
    const dotsEl = el.querySelector(".extraction-dots");
    const msgEl = el.querySelector(".extraction-progress-message");
    const label = el.querySelector(".extraction-progress-label");
    if (dotsEl) dotsEl.textContent = dots;
    if (msgEl) msgEl.textContent = message;
    if (label) label.setAttribute("aria-label", `Extracting fields ${dots}`);
  });
  document.querySelectorAll("[data-extract-document]").forEach((btn) => {
    const id = Number(btn.dataset.extractDocument);
    if (extractingDocs.has(id)) btn.textContent = `Extracting${dots}`;
  });
}

function syncExtractionTicker() {
  const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (extractingDocs.size === 0) {
    if (extractionTicker) { clearInterval(extractionTicker); extractionTicker = null; }
    return;
  }
  if (reduceMotion) {
    if (extractionTicker) { clearInterval(extractionTicker); extractionTicker = null; }
    document.querySelectorAll("[data-extraction-progress]").forEach((el) => {
      const dotsEl = el.querySelector(".extraction-dots");
      const msgEl = el.querySelector(".extraction-progress-message");
      if (dotsEl) dotsEl.textContent = "...";
      if (msgEl) msgEl.textContent = "Extracting document. This may take a moment. Review before applying.";
    });
    document.querySelectorAll("[data-extract-document]").forEach((btn) => {
      const id = Number(btn.dataset.extractDocument);
      if (extractingDocs.has(id)) btn.textContent = "Extracting...";
    });
    return;
  }
  if (extractionTicker) return;
  extractionTicker = setInterval(() => {
    extractionTick += 1;
    updateExtractionProgressUI();
  }, 650);
}

function markDocumentExtracting(documentId, active) {
  if (active) extractingDocs.add(documentId);
  else extractingDocs.delete(documentId);
  const card = document.querySelector(`[data-document-card="${documentId}"]`) || (() => {
    const btn = document.querySelector(`[data-extract-document="${documentId}"]`);
    return btn ? btn.closest(".document-card") : null;
  })();
  if (card) {
    card.classList.toggle("is-processing", active);
    const existing = card.querySelector("[data-extraction-progress]");
    if (active && !existing) {
      const tools = card.querySelector(".document-tools");
      const progress = document.createElement("div");
      progress.className = "extraction-progress";
      progress.setAttribute("data-extraction-progress", String(documentId));
      progress.innerHTML = `<div class="extraction-progress-head"><span class="extraction-progress-label" aria-live="polite">Extracting fields <span class="extraction-dots" aria-hidden="true">.</span></span><span class="extraction-progress-note">Review required before applying</span></div><div class="extraction-progress-message" aria-live="polite">Preparing document for extraction</div><div class="extraction-progress-track" role="progressbar" aria-label="Document extraction in progress" aria-valuetext="In progress"><div class="extraction-progress-bar"><span class="extraction-progress-dot"></span><span class="extraction-progress-dot"></span><span class="extraction-progress-dot"></span></div></div>`;
      if (tools) tools.insertAdjacentElement("afterend", progress);
    }
    if (!active && existing) existing.remove();
    const status = card.querySelector(".extraction-status");
    if (status && active) { status.className = "extraction-status processing"; status.textContent = "Processing extraction"; }
    const cardBtn = card.querySelector(`[data-extract-document="${documentId}"]`);
    if (cardBtn) {
      cardBtn.disabled = active;
      cardBtn.toggleAttribute("aria-busy", active);
      if (active) cardBtn.textContent = "Extracting.";
    }
  }
  syncExtractionTicker();
  updateExtractionProgressUI();
}

async function extractDocument(documentId, button) {
  if (extractingDocs.has(documentId)) return;
  const original = button ? button.textContent : "Extract with Gemini";
  markDocumentExtracting(documentId, true);
  try {
    await request(`/api/documents/${documentId}/extract`, { method: "POST" });
    await refreshActiveCase();
    toast("Extraction complete. Review the extracted fields before applying them.");
  } catch (error) {
    await refreshActiveCase();
    toast(error && error.message ? error.message : "Document extraction failed. Please try again.");
  } finally {
    // Always clear local processing state, even if refresh rerendered the card.
    markDocumentExtracting(documentId, false);
    const latestBtn = document.querySelector(`[data-extract-document="${documentId}"]`);
    if (latestBtn && !latestBtn.disabled) {
      // Leave server-rendered label intact after refresh; fallback for edge cases.
    } else if (button && button.isConnected && !extractingDocs.has(documentId)) {
      button.disabled = false;
      button.textContent = original;
    }
    syncExtractionTicker();
  }
}

async function applyExtraction(documentId, button) {
  button.disabled = true; button.textContent = "Applying...";
  try {
    await request(`/api/documents/${documentId}/apply-extraction`, { method: "POST" });
    await refreshActiveCase();
    await loadCases();
    toast("Extracted values applied and reconciliation rerun.");
  } catch (error) {
    toast(error.message);
    button.disabled = false; button.textContent = "Apply extracted fields";
  }
}

async function uploadSelectedFile(event) {
  const file = event.target.files[0]; if (!file || !activeCaseId) return;
  const kind = $("document-type").value; const data = new FormData(); data.append("file", file);
  try {
    await request(`/api/cases/${activeCaseId}/documents?document_type=${encodeURIComponent(kind)}`, { method: "POST", body: data });
    await refreshActiveCase(); toast("Supporting document attached.");
  } catch (e) { toast(e.message); }
}
function renderDraft(draft, meta = {}) {
  const findings = (draft.findings || []).map(f => `<li>${esc(f)}</li>`).join("");
  const edited = meta.edited ? `<span class="draft-badge">Manually edited (not overwritten)</span>` : "";
  const stale = meta.stale ? `<span class="draft-badge warn">Case updated since this draft was generated</span>` : "";
  $("draft-result").innerHTML = `
    <div class="draft-box" style="margin-top:10px">
      <div class="draft-meta-row">${edited}${stale}</div>
      <div class="draft-label">Subject</div>
      <div class="draft-subject" id="draft-subject-text">${esc(draft.subject)}</div>
      <div class="draft-label">Message</div>
      <div class="draft-body" id="draft-body-text">${esc(draft.body)}</div>
      ${findings ? `<div class="draft-findings"><div class="draft-label">Findings used</div><ul>${findings}</ul></div>` : ""}
      <div class="draft-rationale"><strong>Why this draft:</strong> ${esc(draft.rationale)}</div>
      <div class="drawer-actions">
        <button class="small-button" id="copy-draft">Copy draft</button>
        ${isDemoMode
          ? `<span class="muted-note">Sample drafts are read-only in public demo mode.</span>`
          : `<button class="small-button secondary-small" id="edit-draft">Edit draft</button>`}
      </div>
      ${isDemoMode ? "" : `<div id="draft-edit-area" class="hidden" style="margin-top:10px">
        <label class="field" style="margin-bottom:8px"><span class="draft-label">Subject</span><input id="draft-subject-input" type="text" /></label>
        <label class="field"><span class="draft-label">Message</span><textarea id="draft-body-input" rows="12"></textarea></label>
        <div class="drawer-actions"><button class="small-button" id="save-draft-edit">Save edits</button><button class="small-button secondary-small" id="cancel-draft-edit">Cancel</button></div>
      </div>`}
    </div>`;
  $("copy-draft").addEventListener("click", async () => {
    const subject = $("draft-subject-text").textContent || draft.subject;
    const body = $("draft-body-text").textContent || draft.body;
    await navigator.clipboard.writeText(`Subject: ${subject}\n\n${body}`);
    toast("Draft copied to clipboard.");
  });
  if (!isDemoMode) {
    $("edit-draft").addEventListener("click", () => {
      $("draft-edit-area").classList.remove("hidden");
      $("draft-subject-input").value = $("draft-subject-text").textContent || draft.subject;
      $("draft-body-input").value = $("draft-body-text").textContent || draft.body;
    });
    $("cancel-draft-edit").addEventListener("click", () => $("draft-edit-area").classList.add("hidden"));
    $("save-draft-edit").addEventListener("click", () => {
      const subject = $("draft-subject-input").value.trim();
      const body = $("draft-body-input").value.trim();
      if (!subject || !body) { toast("Subject and message cannot be empty."); return; }
      const current = getDraftState();
      setDraftState({ ...current, draft: { ...current.draft, subject, body }, edited: true, stale: false });
      renderDraft(getDraftState().draft, { edited: true, stale: false });
      toast("Draft edits saved. Regenerate to discard edits.");
    });
  }
}

function draftKey(caseId) { return `cleardue_draft_${caseId}`; }
function getDraftState() {
  if (!activeCaseId) return null;
  try { return JSON.parse(sessionStorage.getItem(draftKey(activeCaseId)) || "null"); } catch { return null; }
}
function setDraftState(state) {
  if (!activeCaseId) return;
  sessionStorage.setItem(draftKey(activeCaseId), JSON.stringify(state));
}
function caseFingerprint(c) {
  return JSON.stringify({
    status: c.status, outstanding: c.outstanding_amount, amount_received: c.amount_received,
    invoice_amount: c.invoice_amount, po_amount: c.po_amount, due_date: c.due_date,
    invoiced_quantity: c.invoiced_quantity, ordered_quantity: c.ordered_quantity, delivered_quantity: c.delivered_quantity,
    issue_codes: (c.issues || []).map(i => i.code).sort(),
    docs: (c.documents || []).map(d => `${d.document_type}:${d.id}`).sort(),
    last_reconciled_at: c.last_reconciled_at,
  });
}

async function generateDraft(force = false) {
  if (!activeCaseId) return;
  // Public demo drafts are render-only and must never read operator draft state.
  const existing = isDemoMode ? null : getDraftState();
  if (!force && existing && existing.edited) {
    const ok = confirm("You have manually edited this draft. Regenerating will replace your edits. Continue?");
    if (!ok) return;
  }
  const button = $("generate-draft");
  const defaultLabel = isDemoMode ? "View sample follow-up draft" : "Generate follow-up draft";
  button.disabled = true; button.textContent = isDemoMode ? "Loading sample draft..." : "Preparing draft...";
  try {
    const draft = isDemoMode
      ? await request(`/api/demo/cases/${activeCaseId}/draft`)
      : await request(`/api/cases/${activeCaseId}/draft-followup`, { method: "POST" });
    const c = cases.find(x => x.id === activeCaseId) || await request(apiPath(`/api/cases/${activeCaseId}`));
    // Demo drafts are render-only; never persist sample content into operator draft state.
    if (!isDemoMode) setDraftState({ draft, edited: false, stale: false, fingerprint: caseFingerprint(c) });
    renderDraft(draft, { edited: false, stale: false });
    const note = $("draft-status-note");
    if (note) note.textContent = isDemoMode ? "Sample draft generated from visible demo case data. No message was sent or saved." : "Draft generated from current case data.";
    toast(isDemoMode ? "Sample draft loaded. Review only — demo mode does not send messages." : "Draft generated. Review before sending.");
  } catch (e) { toast(e.message); }
  finally { if (button) { button.disabled = false; button.textContent = defaultLabel; } }
}

$("new-case-button").addEventListener("click", () => {
  // Disabled in read-only demo mode; operator mode keeps the original create flow.
  if (!isDemoMode) openModal();
});
$("close-modal").addEventListener("click", closeModal);
$("cancel-modal").addEventListener("click", closeModal);
$("case-modal-overlay").addEventListener("click", e => { if (e.target === $("case-modal-overlay")) closeModal(); });
$("new-case-form").addEventListener("submit", createCase);
$("search-input").addEventListener("input", renderDashboard);
$("status-filter").addEventListener("change", renderDashboard);
const toggleQueueBtn = $("toggle-queue-view");
if (toggleQueueBtn) toggleQueueBtn.addEventListener("click", async () => {
  queueShowAll = !queueShowAll;
  toggleQueueBtn.disabled = true;
  await loadActionQueue();
  toggleQueueBtn.disabled = false;
});
$("close-drawer").addEventListener("click", closeDrawer);
$("drawer-backdrop").addEventListener("click", closeDrawer);
const logoutButton = $("logout-button");
if (logoutButton) logoutButton.addEventListener("click", async () => {
  try { await request("/api/auth/logout", { method: "POST" }); } catch (_) { /* redirect below */ }
  window.location.replace("/");
});
updateDateLabel();
(async () => {
  configureWorkspaceMode();
  try {
    const session = await request("/api/auth/session");
    isDemoMode = !(session && session.authenticated === true);
  } catch (_) {
    // If session probe fails, default to safe read-only demo mode.
    isDemoMode = true;
  }
  if (isDemoMode) {
    try {
      const meta = await request("/api/demo/meta");
      demoToday = meta && meta.today ? meta.today : null;
    } catch (_) {
      // Fall back to the browser date if demo metadata is unavailable.
      demoToday = null;
    }
  }
  configureWorkspaceMode();
  await loadCases();
})();