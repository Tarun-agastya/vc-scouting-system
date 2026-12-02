/* ══════════════════════════════════════════════════════════════════════════
   Sign-in and first-time setup (signin.html, setup.html — Dec 2026).
   Both pages are open without signing in; everything else asks for it
   (api/main.py PUBLIC_PATHS). The setup link carries its one-time token
   after "#", which the browser never sends to the server; it is posted in
   a request body and removed from the address bar at once.
   ══════════════════════════════════════════════════════════════════════════ */

import { startTranslating, mountLangSwitch } from "./i18n.js";

const theme = (() => { try { return localStorage.getItem("scout.theme"); } catch { return null; } })();
if (theme) document.documentElement.setAttribute("data-theme", theme);
startTranslating();
mountLangSwitch();

async function call(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (!res.ok) {
    const err = new Error((data && typeof data.detail === "string" && data.detail) || `${res.status} ${res.statusText}`);
    err.status = res.status;
    throw err;
  }
  return data;
}

function showError(el, message) {
  el.textContent = message;
  el.hidden = !message;
}

/** Back to where the person was going — only ever a dashboard address. */
function nextUrl() {
  const next = new URLSearchParams(location.search).get("next") || "";
  return next.startsWith("#/") ? `index.html${next}` : "index.html";
}

async function signInPage() {
  const form = document.getElementById("signin-form");
  const error = document.getElementById("signin-error");
  try {
    if (await call("GET", "/whoami").catch(() => null)) { location.replace(nextUrl()); return; }
    const { setup_needed, phone_code } = await call("GET", "/auth/status");
    if (setup_needed) { document.getElementById("setup-needed").hidden = false; return; }
    if (phone_code) {          // settings.signin_phone_code — off since 1 Dec 2026
      document.getElementById("signin-code").hidden = false;
      form.code.disabled = false;
      form.code.required = true;
    }
  } catch { /* show the form anyway */ }
  form.hidden = false;
  form.email.focus();
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    showError(error, "");
    try {
      await call("POST", "/auth/signin", {
        email: form.email.value, password: form.password.value, code: form.code.value,
      });
      location.replace(nextUrl());
    } catch (err) {
      showError(error, err.status === 401 ? err.message : `Couldn't sign in: ${err.message}`);
      form.code.value = "";
      (form.code.disabled ? form.password : form.code).focus();
      button.disabled = false;
    }
  });
}

async function setupPage() {
  const token = location.hash.slice(1);
  history.replaceState(null, "", location.pathname);
  const form = document.getElementById("setup-form");
  const error = document.getElementById("setup-error");
  const gone = (message) => {
    document.getElementById("setup-gone-text").textContent = message;
    document.getElementById("setup-gone").hidden = false;
    form.hidden = true;
  };
  if (!token) { gone("The link is incomplete. Copy the whole link from the message you were sent."); return; }
  let invite;
  try {
    invite = await call("POST", "/auth/invite/look", { token });
  } catch (err) {
    gone(err.message);
    return;
  }
  document.getElementById("setup-email").textContent = invite.email;
  document.getElementById("pw-label").textContent =
    `Password — at least ${invite.password_min_length} characters`;
  if (invite.phone_code) {
    document.getElementById("step-password").textContent = "1 · Choose a password";
    document.getElementById("setup-phone").hidden = false;
    form.code.disabled = false;
    form.code.required = true;
    // segno's SVG, made by HubDrive itself (processing/accounts.qr_svg).
    document.getElementById("setup-qr").innerHTML = invite.qr_svg;
    document.getElementById("setup-secret").textContent = invite.secret;
  }
  form.hidden = false;
  form.password.focus();

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    showError(error, "");
    if (form.password.value !== form.password2.value) {
      showError(error, "The two passwords are not the same.");
      return;
    }
    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    try {
      await call("POST", "/auth/invite/accept", { token, password: form.password.value, code: form.code.value });
      location.replace("index.html");
    } catch (err) {
      if (err.status === 410) { gone(err.message); return; }
      showError(error, err.message);
      button.disabled = false;
    }
  });
}

if (document.getElementById("setup-form")) setupPage();
else signInPage();
