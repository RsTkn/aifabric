// Request access, forgot password and set password pages (page = <body data-page>).
const $ = (s) => document.querySelector(s);
const page = document.body.dataset.page;
const form = $("#form"), msg = $("#msg"), btn = $("#submit");

function show(text, kind) {
  msg.textContent = text;
  msg.className = "msg" + (kind ? " " + kind : "");
  msg.hidden = !text;
}

function busy(on, label) {
  if (!btn) return;
  btn.disabled = on;
  if (!btn.dataset.label) btn.dataset.label = btn.querySelector(".label").textContent;
  btn.querySelector(".label").textContent = on ? label : btn.dataset.label;
}

async function post(path, body) {
  try {
    const res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    return { ok: res.ok, status: res.status, data: await res.json().catch(() => ({})) };
  } catch (e) {
    return { ok: false, status: 0, data: { error: "Cannot reach the server. Check your connection and try again." } };
  }
}

function invalid(el, bad) { el.setAttribute("aria-invalid", String(!!bad)); return bad; }
const emailOk = (v) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v);

if (page === "request") {
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = form.name.value.trim(), email = form.email.value.trim();
    const bad = [invalid(form.name, !name), invalid(form.email, !emailOk(email))];
    if (bad.some(Boolean)) {
      show("Enter your full name and a valid work email.");
      (bad[0] ? form.name : form.email).focus();
      return;
    }
    busy(true, "Sending…"); show("");
    const r = await post("/api/access/request", { name, email, team: form.team.value, reason: form.reason.value });
    busy(false);
    if (!r.ok) return show(r.data.error || `Request failed (${r.status}).`);
    show(r.data.message, "ok");
    $("#fields").hidden = true;
  });
}

if (page === "forgot") {
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const email = form.email.value.trim();
    if (invalid(form.email, !emailOk(email))) { show("Enter the email address of your account."); form.email.focus(); return; }
    busy(true, "Sending…"); show("");
    const r = await post("/api/access/forgot", { email });
    busy(false);
    if (!r.ok) return show(r.data.error || `Request failed (${r.status}).`);
    show(r.data.message, "ok");
    $("#fields").hidden = true;
  });
}

if (page === "set-password") {
  // the token is in the URL fragment, so it never reaches server logs or Referer headers
  const token = decodeURIComponent(location.hash.slice(1));
  history.replaceState(null, "", location.pathname);       // keep it out of the address bar and history
  let min = 8;

  (async () => {
    if (!token) {
      $("#lead").textContent = "This page needs the link from your email.";
      return;
    }
    const r = await post("/api/access/token", { token });
    if (!r.ok) {
      $("#lead").textContent = "";
      show(r.data.error || "This link is not valid.");
      return;
    }
    min = r.data.min || 8;
    $("#title").textContent = r.data.purpose === "welcome" ? "Welcome — set your password" : "Choose a new password";
    $("#lead").textContent = `Account: ${r.data.user}`;
    $("#username").value = r.data.user;
    $("#rule").textContent = `At least ${min} characters.`;
    $("#fields").hidden = false;
    form.password.focus();
  })();

  $("#reveal").addEventListener("click", (e) => {
    const on = form.password.type === "password";
    for (const el of [form.password, form.confirm]) el.type = on ? "text" : "password";
    e.currentTarget.textContent = on ? "Hide" : "Show";
    e.currentTarget.setAttribute("aria-pressed", String(on));
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const pw = form.password.value;
    if (invalid(form.password, pw.length < min)) { show(`Use at least ${min} characters.`); form.password.focus(); return; }
    if (invalid(form.confirm, pw !== form.confirm.value)) { show("The two passwords do not match."); form.confirm.focus(); return; }
    busy(true, "Saving…"); show("");
    const r = await post("/api/access/set-password", { token, password: pw });
    if (r.ok) { location.replace("/"); return; }
    busy(false);
    show(r.data.error || `Could not set the password (${r.status}).`);
  });
}
