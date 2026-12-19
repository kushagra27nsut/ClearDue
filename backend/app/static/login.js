const $ = (id) => document.getElementById(id);

function csrfToken() {
  const item = document.cookie.split("; ").find((part) => part.startsWith("cleardue_csrf="));
  return item ? decodeURIComponent(item.slice("cleardue_csrf=".length)) : "";
}

async function ensureCsrfToken() {
  if (csrfToken()) return;
  try {
    await fetch("/api/auth/session", { credentials: "same-origin" });
  } catch (_) {
    /* The submit handler will report a connection problem. */
  }
}

async function checkExistingSession() {
  try {
    const response = await fetch("/api/auth/session", { credentials: "same-origin" });
    if (response.ok) {
      const state = await response.json();
      if (state.authenticated) window.location.replace("/");
    }
  } catch (_) {
    /* Stay on the sign-in screen. */
  }
}

function setLoginPending(pending) {
  const button = $("login-submit");
  const label = button.querySelector(".login-submit-label");
  const pendingNote = $("login-pending");
  button.disabled = pending;
  button.classList.toggle("is-loading", pending);
  if (label) label.textContent = pending ? "Signing in..." : "Sign in";
  if (pendingNote) pendingNote.classList.toggle("hidden", !pending);
}

function showLoginError(message) {
  const errorBox = $("login-error");
  errorBox.textContent = message;
  errorBox.classList.remove("hidden");
}

function clearLoginError() {
  const errorBox = $("login-error");
  errorBox.textContent = "";
  errorBox.classList.add("hidden");
}

function setupPasswordToggle() {
  const input = $("login-password");
  const toggle = $("password-toggle");
  const icon = $("password-toggle-icon");
  if (!input || !toggle) return;
  toggle.addEventListener("click", () => {
    const showing = input.type === "text";
    input.type = showing ? "password" : "text";
    toggle.setAttribute("aria-pressed", String(!showing));
    toggle.setAttribute("aria-label", showing ? "Show password" : "Hide password");
    toggle.setAttribute("title", showing ? "Show password" : "Hide password");
    if (icon) {
      icon.innerHTML = showing
        ? '<path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6Z"/><circle cx="12" cy="12" r="2.7"/>'
        : '<path d="M3 3l18 18"/><path d="M10.58 10.58a2 2 0 1 0 2.83 2.83"/><path d="M9.36 5.37A10.94 10.94 0 0 1 12 5c6.5 0 10 7 10 7a15.66 15.66 0 0 1-3.54 4.42M6.61 6.61A15.42 15.42 0 0 0 2 12s3.5 7 10 7a10.9 10.9 0 0 0 5.39-1.39"/>';
    }
    // Preserve focus for keyboard/mouse users without submitting.
    input.focus({ preventScroll: true });
  });
}

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = $("login-submit");
  if (button.disabled) return;
  clearLoginError();
  setLoginPending(true);

  try {
    await ensureCsrfToken();
    const response = await fetch("/api/auth/login", {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrfToken(),
      },
      body: JSON.stringify({
        username: $("login-username").value.trim(),
        password: $("login-password").value,
      }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (response.status === 429) {
        showLoginError(payload.detail || "Too many sign-in attempts. Please wait a moment and try again.");
      } else if (response.status === 401) {
        showLoginError("The username or password is incorrect.");
      } else {
        showLoginError(payload.detail || "Unable to sign in right now. Please try again.");
      }
      return;
    }
    window.location.replace("/");
  } catch (_) {
    showLoginError("Unable to connect to ClearDue. Check that the server is running and try again.");
  } finally {
    setLoginPending(false);
  }
});

["login-username", "login-password"].forEach((id) => {
  const el = $(id);
  if (el) el.addEventListener("input", clearLoginError);
});

setupPasswordToggle();
checkExistingSession();
