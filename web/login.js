// Sign-in page for AI Fabric Designer
const $ = (s) => document.querySelector(s);
const form = $("#login"), msg = $("#msg"), btn = $("#submit");

// where to go after signing in: only same-site paths
function nextUrl() {
  const n = new URLSearchParams(location.search).get("next") || "/";
  return n.startsWith("/") && !n.startsWith("//") ? n : "/";
}

function show(text, kind) {
  msg.textContent = text;
  msg.className = "msg" + (kind ? " " + kind : "");
  msg.hidden = !text;
}

$("#reveal").addEventListener("click", (e) => {
  const pw = $("#password"), on = pw.type === "password";
  pw.type = on ? "text" : "password";
  e.currentTarget.textContent = on ? "Hide" : "Show";
  e.currentTarget.setAttribute("aria-pressed", String(on));
  e.currentTarget.setAttribute("aria-label", on ? "Hide password" : "Show password");
  pw.focus();
});

const caps = (e) => { if (e.getModifierState) $("#caps").hidden = !e.getModifierState("CapsLock"); };
$("#password").addEventListener("keydown", caps);
$("#password").addEventListener("keyup", caps);
$("#password").addEventListener("blur", () => { $("#caps").hidden = true; });

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const username = form.username.value.trim(), password = form.password.value;
  form.username.setAttribute("aria-invalid", String(!username));
  form.password.setAttribute("aria-invalid", String(!password));
  if (!username || !password) {
    show("Enter your username and password.");
    (username ? form.password : form.username).focus();
    return;
  }
  btn.disabled = true;
  btn.querySelector(".label").textContent = "Signing in…";
  show("");
  try {
    const res = await fetch("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password, remember: form.remember.checked }),
    });
    const data = await res.json().catch(() => ({}));
    if (res.ok) {
      location.replace(nextUrl());
      return;
    }
    show(data.error || `Sign-in failed (${res.status}).`);
    form.password.value = "";
    form.password.setAttribute("aria-invalid", "true");
    form.password.focus();
  } catch (err) {
    show("Cannot reach the server. Check that it is running and try again.");
  }
  btn.disabled = false;
  btn.querySelector(".label").textContent = "Sign in";
});

if (new URLSearchParams(location.search).has("signedout")) show("You have been signed out.", "info");
