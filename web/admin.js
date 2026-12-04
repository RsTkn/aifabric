// Admin page: approve / reject access requests, manage users.
const $ = (s, r = document) => r.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "");
let STATE = null, ME = null;

async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (res.status === 401) { location.href = "/login?next=/admin.html"; throw new Error("sign-in required"); }
  if (res.status === 403) { location.href = "/"; throw new Error("admins only"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

function error(text) { $("#err").textContent = text; $("#err").hidden = !text; }

function result(r, what) {
  const box = $("#result");
  if (!r) { box.hidden = true; return; }
  const link = r.link.startsWith("/") ? location.origin + r.link : r.link;
  box.innerHTML = `<div><b>${esc(what)}</b> ${r.emailed
      ? `A set-password link was emailed to <b>${esc(r.email)}</b> (valid ${r.hours} h).`
      : `<span class="warn">Email is off or has no address — send this link to ${esc(r.email || r.user)} yourself (valid ${r.hours} h, works once).</span>`}</div>
    <div class="linkrow"><input readonly value="${esc(link)}" aria-label="Set-password link"><button type="button" id="copy">Copy link</button><button type="button" id="dismiss" class="ghost">Dismiss</button></div>`;
  box.hidden = false;
  $("#copy").onclick = async () => {
    const inp = $("input", box);
    try { await navigator.clipboard.writeText(inp.value); } catch (e) { inp.select(); document.execCommand("copy"); }
    $("#copy").textContent = "Copied";
  };
  $("#dismiss").onclick = () => result(null);
}

function renderMail(m) {
  const b = $("#mail");
  if (m.enabled) {
    b.className = "banner";
    b.innerHTML = `Email via <b>${esc(m.host)}</b> from ${esc(m.sender)} · new requests go to <b>${esc(m.admins.join(", ") || "nobody")}</b>` +
      (m.domains.length ? ` · requests accepted from ${esc(m.domains.map((d) => "@" + d).join(", "))}` : "") +
      (m.errors.length ? `<div class="warn">Last email failure: ${esc(m.errors[m.errors.length - 1].error)}</div>` : "");
  } else {
    b.className = "banner warn";
    b.textContent = "Email is not configured: approvals still work, and the set-password link is shown here for you to send.";
  }
  b.hidden = false;
}

function renderRequests() {
  const all = STATE.requests, done = $("#showdone").checked;
  const rows = all.filter((r) => done || r.status === "pending");
  const pending = all.filter((r) => r.status === "pending").length;
  if (!rows.length) {
    $("#requests").innerHTML = `<p class="empty">${pending ? "" : "No pending requests."}</p>`;
    return;
  }
  $("#requests").innerHTML = `<table><thead><tr><th>Name</th><th>Email</th><th>Team</th><th>Reason</th><th>Requested</th><th>Status</th><th></th></tr></thead><tbody>${rows.map((r) => `
    <tr id="req-${esc(r.id)}"><td>${esc(r.name)}</td><td>${esc(r.email)}</td><td>${esc(r.team)}</td><td class="reason">${esc(r.reason)}</td>
    <td>${when(r.created)}</td>
    <td><span class="pill ${esc(r.status)}">${esc(r.status)}</span>${r.decided_by ? `<div class="by">by ${esc(r.decided_by)} · ${when(r.decided_at)}</div>` : ""}</td>
    <td class="act">${r.status === "pending" ? `<button data-req="${esc(r.id)}" data-act="approve" class="primary-sm">Approve</button><button data-req="${esc(r.id)}" data-act="reject">Reject</button>` : ""}</td></tr>`).join("")}</tbody></table>`;
  const hash = location.hash.slice(1);
  if (hash && $("#" + CSS.escape(hash))) { $("#" + CSS.escape(hash)).classList.add("hl"); $("#" + CSS.escape(hash)).scrollIntoView({ block: "center" }); }
}

function renderUsers() {
  $("#users").innerHTML = `<table><thead><tr><th>Sign-in name</th><th>Name</th><th>Email</th><th>Role</th><th>Status</th><th></th></tr></thead><tbody>${STATE.users.map((u) => {
    const self = u.name === ME;
    const status = u.disabled ? '<span class="pill rejected">disabled</span>'
      : !u.has_password ? `<span class="pill pending">waiting for password</span>${u.link_expires ? `<div class="by">link valid until ${when(u.link_expires)}</div>` : ""}`
      : '<span class="pill approved">active</span>';
    return `<tr><td>${esc(u.name)}${self ? ' <span class="by">(you)</span>' : ""}</td><td>${esc(u.display)}</td><td>${esc(u.email)}</td>
      <td><select data-user="${esc(u.name)}" data-act="role" ${self ? "disabled" : ""}>${["user", "admin"].map((r) => `<option ${r === u.role ? "selected" : ""}>${r}</option>`).join("")}</select></td>
      <td>${status}</td>
      <td class="act">${u.email ? `<button data-user="${esc(u.name)}" data-act="reset">Send password link</button>` : ""}
        ${self ? "" : `<button data-user="${esc(u.name)}" data-act="${u.disabled ? "enable" : "disable"}">${u.disabled ? "Enable" : "Disable"}</button>
        <button data-user="${esc(u.name)}" data-act="delete" class="danger">Delete</button>`}</td></tr>`;
  }).join("")}</tbody></table>`;
}

async function load() {
  try {
    STATE = await api("/api/admin/state");
    error("");
    renderMail(STATE.mail); renderRequests(); renderUsers();
  } catch (e) { error(e.message); }
}

document.addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-act]");
  if (!b) return;
  const act = b.dataset.act;
  try {
    if (b.dataset.req) {
      const r = STATE.requests.find((x) => x.id === b.dataset.req);
      if (act === "reject") {
        const note = prompt(`Reject the request from ${r.name} (${r.email})?\nOptional note for the email:`, "");
        if (note === null) return;
        b.disabled = true;
        const out = await api("/api/admin/request", { id: r.id, action: "reject", note });
        result(null);
        error("");
        if (!out.emailed) error(`Rejected ${r.email}. No email was sent (email is off).`);
      } else {
        b.disabled = true;
        result(await api("/api/admin/request", { id: r.id, action: "approve" }), `Approved ${r.name}.`);
      }
    } else {
      const name = b.dataset.user;
      if (act === "delete" && !confirm(`Delete ${name}? They lose access immediately. This cannot be undone.`)) return;
      if (act === "disable" && !confirm(`Disable ${name}? They are signed out and cannot sign in until enabled.`)) return;
      b.disabled = true;
      const out = await api("/api/admin/user", { name, action: act });
      if (act === "reset") result(out, `Password link for ${name}.`);
    }
  } catch (err) { error(err.message); }
  load();
});

document.addEventListener("change", async (e) => {
  if (e.target.id === "showdone") return renderRequests();
  const s = e.target.closest("select[data-act=role]");
  if (!s) return;
  try { await api("/api/admin/user", { name: s.dataset.user, action: "role", role: s.value }); } catch (err) { error(err.message); }
  load();
});

(async () => {
  const s = await (await fetch("/api/session")).json();
  ME = s.user;
  $("#who").textContent = s.display || s.user || "";
  $("#user").hidden = !s.user;
  $("#logout").onclick = async () => { await fetch("/api/logout", { method: "POST" }); location.href = "/login?signedout=1"; };
  load();
})();
