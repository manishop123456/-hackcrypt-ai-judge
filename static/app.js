"use strict";
const BASE = "/hackcrypt/evaluation",
  A = BASE + "/api";
let session = null,
  state = null,
  page = "overview",
  selected = null,
  filters = { q: "", ps: "", status: "", owner: "" },
  busy = false,
  reviewSequence = [];
const $ = (id) => document.getElementById(id),
  app = $("app");
const E = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (m) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        m
      ],
  );
const name = (u) =>
  ({ admin: "E1 / Admin", e2: "E2", e3: "E3", e4: "E4" })[u] || u || "—";
const num = (v) => (v == null ? "—" : Number(v).toFixed(1));
const badge = (s) =>
  `<span class="badge ${s === "VERIFIED" || s === "eligible" || s === "READY" ? "good" : s === "MODERATION" || s === "pending" || s === "PENDING" ? "warn" : s === "excluded" || s === "LOCKED" || s === "LATE REVIEW" || s === "LATE / PENDING" || s === "EVALUATION LOCKED" ? "bad" : ""}">${E(s)}</span>`;
const button = (label, id, cls = "") =>
  `<button id="${id}" class="${cls}">${E(label)}</button>`;
const on = (id, fn, event = "click") => {
  const el = $(id);
  if (el) el.addEventListener(event, fn);
};
function toast(s) {
  const t = $("toast");
  t.className = "busy";
  t.textContent = s;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.className = "hide"), 7000);
}
async function api(path, opt = {}) {
  let headers = { ...(opt.headers || {}) };
  if (session) headers["x-csrf-token"] = session.csrf;
  if (opt.body && !(opt.body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(opt.body);
  }
  const r = await fetch(A + path, {
    ...opt,
    headers,
    credentials: "same-origin",
  });
  let d;
  try {
    d = await r.json();
  } catch {
    d = { detail: "Unexpected response" };
  }
  if (!r.ok) {
    const e = new Error(
      typeof d.detail === "string" ? d.detail : JSON.stringify(d.detail),
    );
    e.status = r.status;
    throw e;
  }
  return d;
}
const post = (path, body = {}) => api(path, { method: "POST", body });
// The hosted site cannot receive more than 4.5 MB, so larger files go to private storage.
async function sendFile(team, kind, path, file, version) {
  if (state.worker && file.size > 4e6) {
    if (file.size > 25 * 1048576) throw Error("File exceeds 25 MiB");
    const slot = await post("/team/" + team + "/upload-link/" + kind);
    const r = await fetch(slot.url, {
      method: "PUT",
      body: file,
      headers: { "Content-Type": "application/octet-stream" },
    });
    if (!r.ok) throw Error("Upload failed. Try again.");
    return post("/team/" + team + "/uploaded/" + kind, {
      key: slot.key,
      version,
    });
  }
  const fd = new FormData();
  fd.append("file", file);
  return api("/team/" + team + path + "?version=" + version, {
    method: "POST",
    body: fd,
  });
}
async function run(fn) {
  if (busy) return;
  busy = true;
  document.body.setAttribute("aria-busy", "true");
  try {
    await fn();
  } catch (e) {
    toast(e.message);
    if (e.status === 401) login();
  } finally {
    busy = false;
    document.body.removeAttribute("aria-busy");
  }
}
async function refresh() {
  setState(await api("/state"));
}
function setState(s) {
  state = s;
  clockOffset = s.deadline.server - Date.now() / 1000;
}
function login() {
  reviewSequence = [];
  session = state = selected = null;
  filters = { q: "", owner: "", ps: "", status: "" };
  app.innerHTML = `<main class="login"><section class="login-brand"><div class="eyebrow">DEVCLUB TRCAC // INTERNAL SYSTEM 2027</div><h1>HACK<span class="red">CRYPT</span><br>2.0<span class="red">_</span></h1><div class="line"></div><div class="eyebrow">Beyond the Red Line // Judgement Protocol</div><p class="spaced">AI-POWERED EVALUATION. HUMAN-CONTROLLED DECISIONS.</p></section><form id="login" class="loginbox"><div class="eyebrow">// AUTHENTICATION REQUIRED</div><h2>Enter command centre.</h2><p>Authorised evaluation committee only.</p><div class="field"><label for="user">Evaluator ID</label><select id="user"><option value="admin">E1 / Administrator</option><option value="e2">E2 / Reviewer</option><option value="e3">E3 / Reviewer</option><option value="e4">E4 / Reviewer</option></select></div><div class="field"><label for="pw">Access key</label><input id="pw" type="password" autocomplete="current-password" required></div><button type="submit" class="primary">Initiate session →</button><div class="note spaced">Private portal. Scores are not visible to participants.</div></form></main>`;
  on(
    "login",
    (e) => {
      e.preventDefault();
      run(async () => {
        session = await post("/login", {
          user: $("user").value,
          password: $("pw").value,
        });
        await refresh();
        page = "overview";
        render();
      });
    },
    "submit",
  );
}
const admin = () => session.user === "admin";
function shell(content) {
  const nav = [
    ["overview", "01", "Command centre"],
    ["submissions", "02", "Submission database"],
    ["queue", "03", "Review terminal"],
    ["moderation", "04", "Moderation protocol"],
    ["calibration", "05", "Human calibration"],
    ...(admin()
      ? [
          ["engine", "06", "AI judgement engine"],
          ["rankings", "07", "Ranking matrix"],
          ["final", "08", "Final shortlist"],
          ["people", "09", "Evaluator management"],
          ["settings", "10", "System control"],
          ["audit", "11", "Audit trail"],
        ]
      : []),
  ];
  app.innerHTML = `<div class="shell"><aside class="sidebar"><div class="eyebrow">DEVCLUB TRCAC // 2027</div><div class="brand">HACK<span>CRYPT</span><br>2.0_</div><div class="tiny muted">AI JUDGE V4</div><div class="side-rule"></div><nav class="nav">${nav.map(([key, n, label]) => `<button data-nav="${key}" class="${page === key ? "active" : ""}"><small>${n} //</small> ${E(label)}</button>`).join("")}</nav><div class="side-bottom"><p class="tiny">HUMAN OVERSIGHT<br><span class="green">● ${E(name(session.user))} ACTIVE</span></p>${button("Sign out", "logout", "subtle")}</div></aside><main class="main"><div class="topline"><div class="eyebrow">BEYOND THE RED LINE <span class="muted">/</span> PRELIMINARY ROUND</div><div class="statusline">${badge(state.frozen ? "LOCKED" : state.closed ? "INTAKE CLOSED" : "INTAKE OPEN")}${badge(state.ai.locked ? "EVALUATION LOCKED" : state.ai.ready ? "AI READY" : "AI OFF")}<span class="badge" data-countdown></span></div></div>${content}<div class="foot tiny muted">HACKCRYPT 2.0 // INTERNAL USE ONLY · FINAL DECISIONS REQUIRE HUMAN APPROVAL</div></main></div>`;
  document.querySelectorAll("[data-nav]").forEach((b) =>
    b.addEventListener("click", () =>
      run(async () => {
        reviewSequence = [];
        page = b.dataset.nav;
        selected = null;
        filters = { q: "", ps: "", status: "", owner: "" };
        await refresh();
        await render();
      }),
    ),
  );
  on("logout", () =>
    run(async () => {
      await post("/logout");
      login();
    }),
  );
  tickCountdown();
}
function head(k, title, desc, actions = "") {
  return `<header class="pagehead"><div><div class="eyebrow">${E(k)}</div><h1>${E(title)}</h1><p>${E(desc)}</p></div><div class="actions">${actions}</div></header>`;
}
const card = (label, n, sub) =>
  `<div class="card"><div class="eyebrow">${E(label)}</div><div class="number">${E(n)}</div><div class="tiny muted">${E(sub)}</div></div>`;
function list(mode) {
  let items = state.items;
  if (mode === "queue") items = items.filter((x) => x.owner === session.user);
  if (mode === "moderation")
    items = items.filter(
      (x) =>
        !x.superseded_by &&
        (x.flags.length || ["MODERATION", "LATE REVIEW"].includes(x.status)),
    );
  const f = filters;
  items = items.filter(
    (x) =>
      (!f.q ||
        `${x.code} ${x.name}`.toLowerCase().includes(f.q.toLowerCase())) &&
      (!f.ps || x.ps === f.ps) &&
      (!f.status || x.status === f.status) &&
      (!f.owner || x.owner === f.owner),
  );
  const opt = (v, label, cur) =>
    `<option value="${E(v)}" ${v === cur ? "selected" : ""}>${E(label)}</option>`;
  const names = {
    submissions: [
      "02 // INTAKE",
      "Submission database",
      "Import current responses, verify eligibility and open the evidence workspace.",
    ],
    queue: [
      "03 // HUMAN OVERSIGHT",
      "Review terminal",
      "Your assignments, including pending, flagged and completed reviews.",
    ],
    moderation: [
      "04 // ESCALATIONS",
      "Moderation protocol",
      "Late entries, repeated submissions, score gaps and evidence flags. Review independently before approval.",
    ],
  };
  reviewSequence = items.map((x) => x.id);
  let info = names[mode];
  shell(
    head(
      ...info,
      admin() && mode === "submissions"
        ? button("Import / sync", "goto", "primary")
        : "",
    ) +
      (mode === "queue" ? workload(session.user) : "") +
      `<div class="tools"><input id="search" placeholder="Search team / ID" aria-label="Search team" value="${E(f.q)}"><select id="ps" aria-label="Problem statement">${opt("", "All sectors", f.ps)}${Object.keys(
        state.ps,
      )
        .map((x) => opt(x, x, f.ps))
        .join(
          "",
        )}</select><select id="status" aria-label="Status">${opt("", "All statuses", f.status)}${[...new Set(state.items.map((x) => x.status))].map((x) => opt(x, x, f.status)).join("")}</select><select id="owner" aria-label="Reviewer">${opt("", "All reviewers", f.owner)}${["admin", "e2", "e3", "e4"].map((x) => opt(x, name(x), f.owner)).join("")}</select></div><button id="listrefresh" data-total="${state.items.length}">Refresh list</button><div class="tiny muted spaced">${items.length} RECORDS // ${mode.toUpperCase()}</div><div class="tablewrap spaced"><table><thead><tr><th>ID / Team</th><th>Sector</th><th>Reviewer</th><th>AI α / β</th><th>Human</th><th>Status</th><th>Open</th></tr></thead><tbody>${items.map((x) => `<tr><td><strong>${E(x.code)}</strong><div class="small">${E(x.name)}</div></td><td>${E(x.ps)}</td><td>${E(name(x.owner))}</td><td class="mono">${num(x.ai_a)} / ${num(x.ai_b)}</td><td class="mono">${num(x.human)}</td><td>${badge(x.status)}${x.late && x.late !== "PENDING" ? badge("LATE / " + x.late) : ""}<div class="tiny muted" id="stage${x.id}">${stageLine(x)}</div>${x.flags.length ? `<div class="small yellow">${x.flags.length} flag(s)</div>` : ""}</td><td><button data-team="${x.id}">Review →</button></td></tr>`).join("") || '<tr><td colspan="7" class="empty">No matching submissions.</td></tr>'}</tbody></table></div>`,
  );
  on("listrefresh", reload);
  on("goto", () => {
    page = "settings";
    render();
  });
  for (const id of ["ps", "status", "owner"])
    on(
      id,
      () => {
        filters[id] = $(id).value;
        list(mode);
      },
      "change",
    );
  on(
    "search",
    () => {
      filters.q = $("search").value;
      list(mode);
      $("search").focus();
      $("search").setSelectionRange(filters.q.length, filters.q.length);
    },
    "input",
  );
  document.querySelectorAll("[data-team]").forEach((b) =>
    b.addEventListener("click", () =>
      run(async () => {
        selected = Number(b.dataset.team);
        await workspace();
      }),
    ),
  );
}
const checkClass = (v) =>
  v === "SUPPORTED" ? "green" : v === "NO EVIDENCE" ? "muted" : "yellow";
function criterionBlock(o, i) {
  const c = o.checks?.[i];
  if (!c)
    return `<p><b>${E(state.rubric[i][0])}</b> · ${o.ratings[i]}/5<br>${E(o.explanations?.[i])}<br>${E(o.evidence?.[i])}</p>`;
  return `<div class="check"><div class="checkhead"><b>${E(state.rubric[i][0])}</b><span class="mono">${c.credited}/5${c.raw !== c.credited ? ` · AI asked ${c.raw}` : ""}</span></div>
 <p class="mono ${checkClass(c.status)}" data-check="${E(c.status)}">${E(c.status)}</p>
 ${c.quote ? `<blockquote>${E(c.quote)}</blockquote>` : ""}
 ${c.slide ? `<button type="button" data-slide="${c.slide}">Cited slide ${c.slide}</button>` : ""}${c.found_on.map((n) => `<button type="button" data-slide="${n}">Words found on slide ${n}</button>`).join("")}
 <p><b>Earned</b> ${E(o.explanations[i])}</p><p><b>Deducted</b> ${E(o.deductions[i])}</p></div>`;
}
function aiPanel(label, raw) {
  if (!raw)
    return `<div class="scorebox"><div class="eyebrow">${label}</div><div class="number">—</div><p>No AI score yet.</p></div>`;
  const o = JSON.parse(raw),
    fields = [
      "summary",
      "alignment",
      "solution",
      "architecture",
      "feasibility",
      "innovation",
      "implementation",
      "stack",
      "features",
      "weaknesses",
      "missing",
    ];
  const issues = (o.checks || []).filter(
    (c) => !["SUPPORTED", "NO EVIDENCE"].includes(c.status),
  ).length;
  return `<div class="scorebox"><div class="eyebrow">${label}</div><div class="number">${num(o.score)}</div><p class="note">${E(o.model)} · ${E(o.prompt_version)}</p>${o.checks ? `<p class="mono ${issues ? "yellow" : "green"}">${issues ? issues + " of 7 citations need checking" : "Citations match the slides"}</p>${o.raw_score !== o.score ? `<p class="note">The AI asked for ${num(o.raw_score)}. Marks without matching evidence are withheld.</p>` : ""}` : ""}<details><summary>Evidence & rationale</summary>${o.ratings.map((_, i) => criterionBlock(o, i)).join("")}${fields.map((k) => (o[k] ? `<p><b>${E(k)}</b> ${E(o[k])}</p>` : "")).join("")}<p><b>Strength:</b> ${E(o.strength)}</p><p><b>Risk:</b> ${E(o.risk)}</p>${o.visual_slides?.length ? `<p>Slides with visuals to inspect yourself · ${o.visual_slides.join(", ")}</p>` : ""}${o.flags.map((x) => `<p class="yellow">${E(x)}</p>`).join("")}</details></div>`;
}
function briefPanel(d) {
  const b = d.brief;
  if (!b) return "";
  const items = (label, rows) =>
    rows.length
      ? `<h3 class="spaced">${label}</h3><ul>${rows.map((x) => `<li>${E(x)}</li>`).join("")}</ul>`
      : "";
  return `<details id="brief"><summary>Official brief · ${E(b.id)}</summary><p>${E(b.description)}</p>${items("Requirements", b.requirements)}${items("Expected outcomes", b.expected_outcomes)}${items("Considerations", b.evaluation_considerations)}<p class="note">Checked against ${E(d.brief_source.url)} on ${E(d.brief_source.verified)}.</p></details>`;
}
const code = (i) => "HC-" + String(i).padStart(3, "0");
function latePanel(t) {
  if (!t.late) return "";
  const label = ["", "PENDING", "APPROVED", "REJECTED"][t.late];
  return `<section class="panel" id="latepanel"><div class="panel-title"><h2>Late submission</h2>${badge("LATE / " + label)}</div><p>Submitted ${E(t.submitted)} · deadline ${E(state.deadline.label)}. A late entry is never rejected automatically. Approval lets you check eligibility next.</p>${
    admin() && !state.frozen && !t.superseded_by
      ? `<label for="latereason" class="spaced">Reason for the decision</label><textarea id="latereason" rows="2"></textarea><div class="actions spaced">${t.late !== 2 ? button("Approve late entry", "lateapprove", "primary") : ""}${t.late !== 3 ? button("Reject late entry", "latereject", "danger") : ""}</div>`
      : ""
  }</section>`;
}
function duplicatePanel(d) {
  const t = d.team;
  if (!admin() || (!d.group.length && !d.resolutions.length)) return "";
  const open = !state.frozen;
  return `<section class="panel" id="duppanel"><div class="panel-title"><h2>Linked records</h2>${t.superseded_by ? badge("REPLACED BY " + code(t.superseded_by)) : ""}</div>${d.group
    .map(
      (m) =>
        `<div class="linked"><p><b>${code(m.id)}</b> ${E(m.name)} · ${E(m.ps)}<br>${E(m.submitted)} · ${E(m.eligibility)}${m.late ? " · late" : ""}${m.reviewed ? " · reviewed" : ""}<br>${m.superseded_by ? "Replaced by " + code(m.superseded_by) : m.matches.length ? "Same " + E(m.matches.join(", ")) : "Linked through another record"}</p><div class="actions"><button data-team="${m.id}">Open</button>${open && !t.superseded_by && !m.superseded_by ? `<button data-keep="${m.id}">Keep ${code(m.id)}, replace this one</button>` : ""}</div></div>`,
    )
    .join("")}${
    open
      ? `<label for="dupreason" class="spaced">Reason for the decision</label><textarea id="dupreason" rows="2"></textarea><div class="actions spaced">${d.group.length && !t.superseded_by ? button("This is a separate team", "dupdistinct") : ""}${d.resolutions.some((r) => r.action.startsWith("DUPLICATE")) ? button("Undo duplicate decision", "duprestore") : ""}</div>`
      : ""
  }${d.resolutions.map((r) => `<p class="note">${E(r.at)} · ${E(name(r.actor))} · ${E(r.action.replaceAll("_", " "))} · ${E(JSON.parse(r.details).reason)}</p>`).join("")}</section>`;
}
async function workspace() {
  const d = await api("/team/" + selected),
    t = d.team,
    s = d.summary;
  let previewPage = 1;
  const decided = [0, 2].includes(t.late) && !t.superseded_by;
  let canFirst =
      decided &&
      !state.ai.locked &&
      t.file_hash &&
      t.owner === session.user &&
      !t.human &&
      t.eligibility === "eligible" &&
      !state.frozen,
    canSecond =
      decided &&
      !state.ai.locked &&
      !!t.human &&
      !t.second &&
      t.human_by !== session.user &&
      t.eligibility === "eligible" &&
      !state.frozen,
    editable = admin() && !state.frozen,
    locked = !!(t.human || t.alpha || t.beta);
  const reviewForm = (second) =>
    `${!second && s.ai_b != null && !s.flags.length ? quickReview(s) : ""}<form id="reviewform"><h3 class="spaced">Detailed review</h3><div class="eyebrow">${second ? "SECOND INDEPENDENT REVIEW" : "ASSIGNED HUMAN REVIEW"}</div><p class="spaced">Inspect the original slides and problem statement. Use slide evidence to justify each rating.</p>${state.rubric
      .map(
        ([k, w], i) =>
          `<div class="scoreline"><label for="rate${i}">${E(k)} <small> / ${w} pts</small></label><select id="rate${i}" required><option value="">0–5</option>${Array.from(
            { length: 11 },
            (_, i) => i / 2,
          )
            .map((n) => `<option>${n}</option>`)
            .join("")}</select></div>`,
      )
      .join(
        "",
      )}${s.ai_avg != null ? '<button type="button" id="approveai">Use credited AI marks</button>' : ""}<div class="field"><label for="override">Reason for changing AI marks</label><input id="override"></div><label for="rec">Recommendation</label><select id="rec"><option>undecided</option><option>shortlist</option><option>reject</option></select><div class="field"><label for="reviewnote">Evidence, strengths, risks & reason for any AI disagreement</label><textarea id="reviewnote" rows="4" required minlength="10"></textarea></div><p class="note">0 absent · 1 very weak · 2 partial · 3 adequate · 4 strong · 5 excellent.</p><button type="submit" class="primary wide spaced">Submit immutable human review</button></form>`;
  const fileTools = editable
    ? `<div class="field"><label for="pptfile">Upload private PPTX, PPT or PDF</label><input id="pptfile" type="file" accept=".pptx,.ppt,.pdf"></div><div class="actions">${button("Upload file", "upload")}${button("Fetch from Drive", "drive")}</div>`
    : "";
  const previewTools =
    editable && t.file_hash && !t.human
      ? `<div class="field"><label for="pdffile">Optional matching PDF exported from PowerPoint</label><input id="pdffile" type="file" accept=".pdf"></div>${button("Upload slide preview", "previewupload")}`
      : "";
  const preview = d.preview
    ? `<div class="slideviewer spaced" id="viewer"><div class="viewport"><img id="slideimage" src="${A}/team/${t.id}/slide/1?version=${t.version}" alt="Slide 1 preview"></div><div class="actions slidecontrols">${button("Zoom out", "zoomout")}${button("Zoom in", "zoomin")}${button("Fullscreen", "full")}</div><div class="actions slidecontrols">${button("← Previous", "slideprev")}<span class="mono" id="slidenum">01 / ${String(t.slides).padStart(2, "0")}</span>${button("Next →", "slidenext")}</div></div>`
    : "";
  const elig = editable
    ? `<div class="formrow"><div><label for="eligibility">Eligibility</label><select id="eligibility">${["pending", "eligible", "excluded"].map((v) => `<option ${t.eligibility === v ? "selected" : ""}>${v}</option>`).join("")}</select></div><div><label for="reviewer">Assigned reviewer</label><select id="reviewer">${["admin", "e2", "e3", "e4"].map((v) => `<option value="${v}" ${t.owner === v ? "selected" : ""}>${E(name(v))}</option>`).join("")}</select></div></div><div class="field"><label for="eligreason">Eligibility reason / reassignment reason</label><textarea id="eligreason" rows="2">${E(t.eligibility_note)}</textarea></div><div class="actions">${button("Save eligibility", "eligsave")}${!t.human ? button("Reassign", "assign") : ""}</div>`
    : "";
  const textEditor =
    editable && t.file_hash && !locked
      ? `<div class="field"><label for="safeText">Local text / editable sanitized AI input</label><textarea id="safeText" rows="11">${E(t.cleared || t.suggested)}</textarea></div><label class="checkline"><input id="consent" type="checkbox" ${t.consent ? "checked" : ""}> I verified that this text contains no personal, sensitive or confidential information, and is cleared for unpaid Gemini processing. Local Ollama evaluation does not need this.</label><label for="permission">Data-use permission reference (no names or contacts)</label><input id="permission" value="${E(t.permission)}" maxlength="200"><button id="texts" class="wide">Save evidence / clearance</button>`
      : "";
  const local = state.ai.mode === "local",
    single = state.ai.mode === "saver",
    pending = !t.human && !(t.beta || (s.ai_single && !t.force_beta));
  const aiTools =
    editable && !t.human && t.eligibility === "eligible" && decided
      ? pending && state.ai.ready && !state.ai.locked && (local || t.consent)
        ? `<div class="actions spaced">${button("Run next AI pass", "aipass", "primary")}</div><p class="note spaced">${local ? "Runs on this computer with Ollama." : "Sends only the released text to Gemini."} ${single ? "Beta runs only if Alpha raises a flag." : "Alpha and Beta share a model, so they can share errors."}</p>`
        : s.ai_single
          ? `<div class="actions spaced">${button("Request second AI pass", "second")}</div><p class="note spaced">Quota saving finished after Alpha.</p>`
          : pending
            ? `<p class="note spaced">${E(state.ai.locked ? "Evaluation is locked." : state.ai.ready ? "Release the text for Gemini first." : state.ai.reason)}</p>`
            : ""
      : "";
  shell(
    head(
      "REVIEW TERMINAL // " + s.code,
      s.code + " / " + (admin() ? t.name : "Blind review"),
      d.brief ? d.brief.id + " — " + d.brief.title : "Unknown sector",
      button("← Back", "back") +
        button("Previous team", "prevteam") +
        button("Next team", "nextteam"),
    ) +
      `<div class="pillrow">${badge(s.status)}${badge(s.stage)}${badge("VERSION " + t.version)}${badge(t.eligibility)}${s.flags.map((x) => `<span class="badge warn">${E(x)}</span>`).join("")}</div>${briefPanel(d)}<div class="workspace spaced"><div class="stack">${latePanel(t)}${duplicatePanel(d)}<section class="panel"><div class="panel-title"><h2>01 // Source & eligibility</h2><span class="tiny muted">${E(name(t.owner))}</span></div><p class="note">${E(t.submitted)} · ${t.slides || 0} extracted slides</p><div class="actions spaced">${t.file_hash ? `<a class="exportlink" href="${A}/team/${t.id}/ppt?version=${t.version}">${d.pages.some((p) => /PDF attachment isolated|Embedded workbook/.test(p.visuals)) ? "Download safe copy" : "Download original"} ↗</a>` : ""}${admin() && t.drive_url ? `<a class="exportlink" href="${E(t.drive_url)}" target="_blank" rel="noopener noreferrer">Google Drive ↗</a>` : ""}</div>${t.problem ? `<p class="callout">${E(t.problem)}</p>` : ""}${fileTools}${previewTools}${elig}<p class="note spaced">Original slide file may contain identifying information. Blind labels are not full anonymisation.</p></section><section class="panel"><h2>02 // Slide evidence</h2>${d.fallback ? '<p class="callout">Text preview only. Check layouts and diagrams in the original.</p>' : ""}${preview}${d.pdf ? `<a class="exportlink" href="${A}/team/${t.id}/slide/0?version=${t.version}">Download PDF preview</a>` : ""}${t.slides ? `<div class="actions spaced" id="checked">${button("Mark slide reviewed", "mark")}<span class="mono" id="marked" role="status"></span></div>` : ""}<div id="slidecontent"></div><details><summary>All extracted slides</summary><div class="evidence">${E(t.text)}</div></details>${textEditor}<p class="note spaced">Text extraction excludes image-only content and some diagrams. Inspect the original PPT visually.</p></section></div><div class="stack"><section class="panel"><div class="panel-title"><h2>03 // AI analysis</h2><span class="tiny muted">ADVISORY ONLY</span></div><p class="mono">Mean ${num(s.ai_avg)} / 100 / Gap ${num(s.ai_gap)}</p><div class="reviewgrid">${aiPanel("ALPHA", t.alpha)}${aiPanel("BETA", t.beta)}</div>${t.ai_error ? `<div class="callout">${E(t.ai_error)}</div>` : ""}${aiTools}</section>${historyPanel(d)}<section class="panel"><h2>04 // Human decision</h2>${t.human ? `<div class="scorebox spaced"><div class="eyebrow">Primary · ${E(name(t.human_by))}</div><div class="number">${num(JSON.parse(t.human).score)}</div><p>${E(t.human_note)}</p></div>` : ""}${t.second ? `<div class="scorebox spaced"><div class="eyebrow">Second · ${E(name(t.second_by))}</div><div class="number">${num(JSON.parse(t.second).score)}</div><p>${E(t.second_note)}</p></div>` : ""}${canFirst ? reviewForm(false) : canSecond ? reviewForm(true) : `<p class="spaced">${state.frozen ? "Results locked." : t.human ? "Primary review recorded. A different evaluator can submit a second review if required." : "Awaiting eligible status and assigned reviewer."}</p>`}<div class="callout">Verified ranking score: ${num(s.final_score)} / 100. Only submitted human marks determine ranking.</div></section></div></div>`,
  );
  reviewNavigation(t);
  on("back", () => {
    selected = null;
    render();
  });
  const update = async (path, body) => {
    await post("/team/" + selected + path + "?version=" + t.version, {
      ...body,
      version: t.version,
      revision: t.revision,
    });
    toast("Saved");
    await refresh();
    await workspace();
  };
  on("approvequick", () =>
    run(async () => {
      if (confirm("Verify this AI average as your immutable human review?"))
        await update("/review", { quick: true, note: $("quicknote").value });
    }),
  );
  on("upload", () =>
    run(async () => {
      if (
        t.file_hash &&
        !confirm(
          "Archive current evidence and start a new version if the file differs?",
        )
      )
        return;
      let f = $("pptfile").files[0];
      if (!f) throw Error("Choose a file");
      await sendFile(selected, "deck", "/ppt", f, t.version);
      toast("File processed locally");
      await refresh();
      await workspace();
    }),
  );
  on("previewupload", () =>
    run(async () => {
      let f = $("pdffile").files[0];
      if (!f) throw Error("Choose a matching PDF");
      await sendFile(selected, "preview", "/preview", f, t.version);
      await workspace();
    }),
  );
  evidenceControls(d, update);
  const showMarks = () => {
    if (!$("mark")) return;
    const done = d.inspected.includes(previewPage);
    $("mark").textContent = done
      ? "Slide " + previewPage + " reviewed · undo"
      : "Mark slide " + previewPage + " reviewed";
    $("mark").setAttribute("aria-pressed", String(done));
    $("marked").textContent =
      d.inspected.length + " of " + t.slides + " reviewed by you";
  };
  const showSlide = () => {
    renderSlide(d, previewPage);
    showMarks();
    if (!$("slideimage")) return;
    $("slideimage").src =
      A +
      "/team/" +
      selected +
      "/slide/" +
      previewPage +
      "?version=" +
      t.version;
    $("slideimage").alt = "Slide " + previewPage + " preview";
    $("slidenum").textContent =
      String(previewPage).padStart(2, "0") +
      " / " +
      String(t.slides).padStart(2, "0");
  };
  showSlide();
  if ($("mark")) $("mark").disabled = state.frozen;
  on("mark", () =>
    run(async () => {
      const r = await post(
        "/team/" + t.id + "/inspected/" + previewPage,
        { version: t.version, checked: !d.inspected.includes(previewPage) },
      );
      d.inspected = r.pages;
      showMarks();
    }),
  );
  document.querySelectorAll("[data-slide]").forEach((b) =>
    b.addEventListener("click", () => {
      const n = Number(b.dataset.slide);
      if (n < 1 || n > t.slides) return toast("Slide " + n + " does not exist.");
      previewPage = n;
      showSlide();
      ($("viewer") || $("slidecontent")).scrollIntoView({ block: "center" });
    }),
  );
  openTeams();
  for (const [id, decision] of [
    ["lateapprove", "approve"],
    ["latereject", "reject"],
  ])
    on(id, () =>
      run(() =>
        decision === "approve" ||
        confirm("Reject this late entry? You can reverse this before locking.")
          ? update("/late", { decision, reason: $("latereason").value })
          : null,
      ),
    );
  const duplicate = (action, keep) =>
    run(() =>
      action !== "supersede" ||
      confirm("Keep " + code(keep) + " and exclude this record from ranking?")
        ? update("/duplicate", { action, keep, reason: $("dupreason").value })
        : null,
    );
  document
    .querySelectorAll("[data-keep]")
    .forEach((b) =>
      b.addEventListener("click", () =>
        duplicate("supersede", Number(b.dataset.keep)),
      ),
    );
  on("dupdistinct", () => duplicate("distinct"));
  on("duprestore", () => duplicate("restore"));
  on("second", () => run(() => update("/second-pass", {})));
  on("slideprev", () => {
    previewPage = Math.max(1, previewPage - 1);
    showSlide();
  });
  on("slidenext", () => {
    previewPage = Math.min(t.slides, previewPage + 1);
    showSlide();
  });
  on("drive", () =>
    run(() =>
      !t.file_hash ||
      confirm("Refresh file and archive the current version if changed?")
        ? update("/drive")
        : null,
    ),
  );
  on("eligsave", () =>
    run(() =>
      $("eligibility").value === "excluded" &&
      !confirm("Exclude this team from the eligible pool?")
        ? null
        : update("/eligibility", {
            status: $("eligibility").value,
            note: $("eligreason").value,
          }),
    ),
  );
  on("assign", () =>
    run(() =>
      update("/assign", {
        owner: $("reviewer").value,
        reason: $("eligreason").value,
      }),
    ),
  );
  on("texts", () =>
    run(() =>
      update("/text", {
        text: $("safeText").value,
        consent: $("consent").checked,
        permission: $("permission").value,
      }),
    ),
  );
  on("aipass", () =>
    run(async () => {
      toast("Running AI pass…");
      await update("/ai");
      toast("AI pass completed");
    }),
  );
  on(
    "reviewform",
    (e) => {
      e.preventDefault();
      run(async () => {
        const left = t.slides - d.inspected.length;
        if (
          !confirm(
            (left > 0
              ? left + " slides are not marked reviewed by you. "
              : "") + "Submit this immutable human score?",
          )
        )
          return;
        await update("/review", {
          ratings: state.rubric.map((_, i) => Number($("rate" + i).value)),
          note: $("reviewnote").value,
          override: $("override").value,
          recommendation: $("rec").value,
          second: canSecond,
        });
        toast("Human review recorded");
      });
    },
    "submit",
  );
}
async function audit() {
  let rows = await api("/audit");
  shell(
    head(
      "11 // TRACEABILITY",
      "Audit trail",
      "Chronological changes to intake, eligibility, AI processing, human reviews and approval.",
      `<a class="exportlink" href="${A}/export/audit">Export full log</a>`,
    ) +
      `<div class="tablewrap"><table><thead><tr><th>UTC time</th><th>Actor</th><th>Team</th><th>Action</th><th>Details</th></tr></thead><tbody>${rows.map((r) => `<tr><td class="mono">${E(r.at)}</td><td>${E(name(r.actor))}</td><td>${r.team ? "HC-" + String(r.team).padStart(3, "0") : "—"}</td><td>${E(r.action)}</td><td>${E(r.detail)}</td></tr>`).join("") || '<tr><td colspan="5" class="empty">No events yet.</td></tr>'}</tbody></table></div>`,
  );
}
async function render() {
  if (!session) return login();
  if (selected) return workspace();
  if (page === "overview") return overview();
  if (["submissions", "queue", "moderation"].includes(page)) return list(page);
  if (page === "rankings" || page === "final") return rankings();
  if (page === "people") return people();
  if (page === "engine") return engine();
  if (page === "calibration") return calibration();
  if (page === "audit") return audit();
  if (page === "settings") return settings();
}
(async () => {
  try {
    session = await api("/me");
    await refresh();
    await render();
  } catch (e) {
    login();
    if (e.status !== 401) toast(e.message);
  }
})();

function bar(label, n, total) {
  return `<div class="barrow"><span>${E(label)}</span><div class="bar"><progress aria-label="${E(label)}" value="${n}" max="${Math.max(total, 1)}"></progress></div><span>${n}</span></div>`;
}
function panel(title, body) {
  return `<section class="panel"><div class="panel-title"><h2>${E(title)}</h2></div>${body}</section>`;
}
function workload(user) {
  return `<div class="grid ${user ? "" : "split"}">${state.workload
    .filter((w) => !user || w.owner === user)
    .map((w) =>
      panel(
        name(w.owner) + " / " + w.assigned + " assigned",
        bar("Completed", w.completed, w.assigned) +
          `<p class="mono">${w.pending} pending · ${w.flagged} flagged · ${w.second} second reviews</p>`,
      ),
    )
    .join("")}</div>`;
}
function people() {
  shell(
    head(
      "09 // Committee",
      "Evaluator management",
      "Open a team to reassign its primary reviewer with a recorded reason.",
      exportLink("workload"),
    ) +
      workload() +
      panel(
        "Assigned submissions",
        state.workload
          .map(
            (w) =>
              `<h3 class="spaced">${E(name(w.owner))}</h3><div class="actions spaced">${
                state.items
                  .filter((x) => x.owner === w.owner)
                  .map(
                    (x) => `<button data-team="${x.id}">${E(x.code)}</button>`,
                  )
                  .join("") || "None"
              }</div>`,
          )
          .join(""),
      ),
  );
  openTeams();
}
function openTeams() {
  document.querySelectorAll("[data-team]").forEach(
    (b) =>
      (b.onclick = () =>
        run(async () => {
          selected = Number(b.dataset.team);
          await workspace();
        })),
  );
}
function overview() {
  const a = state.items,
    n = a.length,
    count = (f) => a.filter(f).length,
    eligible = count((x) => x.eligibility === "eligible"),
    human = count((x) => x.human != null && x.eligibility === "eligible"),
    ai = count((x) => x.ai_avg != null && x.eligibility === "eligible"),
    valid = count((x) => x.has_file),
    fail = count((x) => x.failed),
    mod = count(
      (x) => x.flags.length && !x.second_by && x.eligibility !== "excluded",
    ),
    mine = state.workload.find((w) => w.owner === session.user);
  const chart = (key, bins) =>
    bins
      .map(([label, min, max]) =>
        bar(
          label,
          count((x) => x[key] != null && x[key] >= min && x[key] < max),
          n,
        ),
      )
      .join("");
  const days = Object.keys(state.timeline).sort().slice(-10);
  shell(
    head(
      "01 // HackCrypt 2.0",
      "Command centre",
      "AI-powered evaluation. Human-controlled decisions.",
      button("Refresh", "refresh"),
    ) +
      adminControls() +
      `<div id="live">${livePanel(state)}</div><details open><summary>Additional statistics at last refresh</summary><div class="grid kpis">${card("Unique team names", state.unique_names, state.responses + " responses · " + (state.timeline[state.today] || 0) + " today")}${card("Valid files", valid, count((x) => x.flags.some((f) => /repeat|duplicate/i.test(f))) + " duplicate flags")}${card(
        "Human verified",
        count((x) => x.status === "VERIFIED"),
        eligible + " eligible · " + mod + " open flags",
      )}${card("Shortlist", state.final_count + "/100", state.frozen ? "Locked" : "Awaiting committee lock")}</div>
 <div class="grid split">${panel(
   "Evaluation progress",
   bar("Downloaded", state.downloaded, n) +
     bar(
       "Extracted",
       count((x) => x.has_text),
       n,
     ) +
     bar("AI pairs", ai, eligible) +
     bar("Reviewed", human, eligible) +
     `<p>${eligible - ai} without paired AI · ${eligible - human} pending human reviews</p>`,
 )}
 ${panel("System health", `<div class="pillrow">${badge("Google / " + state.google)}${badge(state.paused ? "AI PAUSED" : state.ai.ready ? "AI READY" : "AI OFF")}${badge("MODE / " + state.ai.mode)}${badge(fail + " issues")}</div>` + bar("Daily calls", state.usage.today, state.usage.daily) + bar("This minute", state.usage.minute, state.usage.rpm) + bar("Files OK", valid, valid + count((x) => x.failed && !x.has_file)) + `<p>File success · ${valid + count((x) => x.failed && !x.has_file) ? Math.round((100 * valid) / (valid + count((x) => x.failed && !x.has_file))) + "%" : "No attempts"}</p>`)}
 ${panel(
   "Problem statements",
   Object.keys(state.ps)
     .map((k) =>
       bar(
         k,
         count((x) => x.ps === k),
         n,
       ),
     )
     .join(""),
 )}
 ${panel("Reviewer progress", state.workload.map((w) => bar(name(w.owner), w.completed, w.assigned)).join("") + `<p>Your queue · ${mine.pending} pending / ${mine.assigned} assigned</p>`)}
 ${panel(
   "Verified scores",
   chart("final_score", [
     ["0–39", 0, 40],
     ["40–59", 40, 60],
     ["60–79", 60, 80],
     ["80–89", 80, 90],
     ["90–100", 90, 101],
   ]),
 )}
 ${panel(
   "AI disagreement",
   chart("ai_gap", [
     ["Under 5", 0, 5],
     ["5 to <10", 5, 10],
     ["10 to <15", 10, 15],
     ["15 or more", 15, 101],
   ]),
 )}
 ${panel(
   "Submission timeline",
   days.map((day) => bar(day, state.timeline[day], state.responses)).join("") ||
     "No submissions yet.",
 )}
 ${panel("Review protocol", `<p>Read the original slides. Verify the evidence behind every score. A second evaluator must resolve flagged cases before selection.</p><div class="callout">${mod} open moderation cases · ${fail} processing issues</div>` + button("My review terminal", "mine"))}</div></details>`,
  );
  on("refresh", reload);
  bindOperations();
  on("mine", () => {
    page = "queue";
    render();
  });
}
function historyPanel(d) {
  const t = d.team;
  return panel(
    "Review history & disclosures",
    d.flags
      .map(
        (f) =>
          `<p>v${f.version} / ${E(f.actor)} · ${E(f.kind)} · ${E(f.reason)}</p>`,
      )
      .join("") +
      d.versions
        .map(
          (v) =>
            `<a class="exportlink" href="${A}/team/${t.id}/ppt?version=${v}">Original v${v}</a>`,
        )
        .join("") +
      d.history
        .map(
          (h) =>
            `<details><summary>v${h.version} / ${E(h.kind)} · ${E(h.actor)} · ${num(JSON.parse(h.result).score)}</summary><pre class="evidence">${E(JSON.stringify(JSON.parse(h.result), null, 2))}</pre></details>`,
        )
        .join("") +
      (state.frozen
        ? ""
        : `<label for="why" class="spaced">Reason for action</label><textarea id="why"></textarea><div class="actions spaced">${!t.second ? button("Flag for moderation", "flag") + button("Disclose conflict", "conflict") + button("Request AI re-evaluation", "askai") : ""}${admin() && (t.alpha || t.ai_error) && !t.human ? button("Archive AI for rerun", "archive") : ""}</div>${admin() ? `<label for="priority" class="spaced">Committee priority · higher wins an exact tie</label><input type="number" min="0" max="10000" id="priority" value="${t.priority}">${button("Record priority", "decide")}` : ""}`),
  );
}
function evidenceControls(d, update) {
  let zoom = 100;
  for (const [key, step] of [
    ["zoomout", -25],
    ["zoomin", 25],
  ])
    on(key, () => {
      zoom = Math.max(50, Math.min(300, zoom + step));
      $("slideimage").style.width = zoom + "%";
    });
  on("full", () =>
    run(() =>
      document.fullscreenElement
        ? document.exitFullscreen()
        : $("viewer").requestFullscreen(),
    ),
  );
  on("approveai", () =>
    d.summary.ai_marks.forEach((v, i) => ($("rate" + i).value = v)),
  );
  for (const [key, kind] of Object.entries({
    flag: "Request moderation",
    conflict: "Conflict of interest",
    askai: "Request AI re-evaluation",
    archive: "reset",
    decide: "priority",
  })) {
    on(key, () =>
      run(async () => {
        if (
          key === "archive" &&
          !confirm("Keep prior AI runs in history and require fresh clearance?")
        )
          return;
        await update("/action", {
          kind,
          reason: $("why").value,
          priority: Number($("priority")?.value),
          confirm: "ARCHIVE AI",
        });
      }),
    );
  }
}
function renderSlide(d, n) {
  const slide = d.pages[n - 1];
  if (slide)
    $("slidecontent").innerHTML =
      `<div class="pillrow">${JSON.parse(slide.visuals).map(badge).join("")}</div><div class="evidence">${E(slide.content || "No readable text")}${slide.notes ? "\n\nNotes\n" + E(slide.notes) : ""}</div>`;
}
function reload() {
  return run(async () => {
    await refresh();
    await render();
  });
}
function control(id, path, get = () => ({}), message = "Saved") {
  on(id, () =>
    run(async () => {
      const body = get();
      if (!body) return;
      toast("Working…");
      const result = await post(path, body);
      await refresh();
      await render();
      toast(typeof message === "function" ? message(result) : message);
    }),
  );
}
function exportLink(kind) {
  return `<a class="exportlink" href="${A}/export/${kind}">${E(kind)} CSV</a>`;
}
function simpleTable(headings, rows) {
  return `<div class="tablewrap"><table><thead><tr>${headings.map((h) => `<th>${E(h)}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${row.map((x) => `<td>${E(x)}</td>`).join("")}</tr>`).join("") || `<tr><td class="empty" colspan="${headings.length}">No records yet.</td></tr>`}</tbody></table></div>`;
}
function jobPanel() {
  return panel("Processing queue", `<div id="joblive">${jobPanelBody()}</div>`);
}
function jobPanelBody() {
  return (
    `<p class="mono">${state.jobs.queued || 0} queued · ${state.jobs.running || 0} active · ${state.jobs.done || 0} done · ${state.jobs.failed || 0} failed attempts</p>` +
    simpleTable(
      ["Team", "Version", "Job", "Status", "Retries", "Issue"],
      state.queue.map((j) => [
        j.team,
        j.version,
        j.kind,
        j.status,
        j.attempts,
        j.error,
      ]),
    )
  );
}
function batchControls() {
  for (const key of [
    "file",
    "retry_file",
    "pending",
    "refresh",
    "ai",
    "retry_ai",
    "pause",
    "resume",
  ])
    control(
      "batch_" + key,
      "/queue/" + key,
      () =>
        ["pause", "pending", "file", "retry_file"].includes(key) ||
        confirm(
          key === "refresh"
            ? "Check every loaded Drive file and archive changed versions?"
            : state.ai.mode === "local"
              ? "Continue evaluating on this computer?"
              : "Continue processing released submissions using the free-tier API?",
        )
          ? {}
          : null,
      (x) => (x.queued == null ? "Queue updated" : x.queued + " queued"),
    );
  on("refresh", reload);
}

function settings() {
  const s = state;
  shell(
    head(
      "10 // Operations",
      "System control",
      "Sync history, document processing and private exports.",
      button("Refresh", "refresh"),
    ) +
      deadlinePanel(s) +
      `<div class="grid split">${panel(
        "Google integration",
        `<div class="pillrow">${badge(s.mode)}${badge(s.google)}</div><p>Last successful sync · ${E(s.last_sync || "Never")}<br>Next · ${s.next_sync ? E(new Date(s.next_sync * 1000).toLocaleString()) : "Off"}<br>New or updated · ${s.new_count}</p>
 <div class="actions spaced">${button("Test access", "gtest")}${button("Verify Viewer", "gviewer")}${button("Sync now", "sync", "primary")}</div><label class="checkline"><input type="checkbox" id="auto" ${s.auto ? "checked" : ""}>Automatic sync</label>
 <label for="interval">Interval in minutes</label><select id="interval">${[5, 10, 15, 30].map((i) => `<option ${s.interval === i ? "selected" : ""}>${i}</option>`).join("")}</select>
 <label class="checkline"><input type="checkbox" id="process" ${s.process_auto ? "checked" : ""}>Queue downloads and extraction on import</label>${button("Save schedule", "schedule")}`,
      )}
 ${panel("Private database", `<p>${s.responses} responses · ${s.items.length} teams · ${num(s.db_size / 1048576)} MiB</p><label class="spaced" for="xlsx">Response sheet · CSV or XLSX</label><input type="file" id="xlsx" accept=".xlsx,.csv"><div class="actions spaced">${button("Import sheet", "import")}<a class="exportlink" href="${A}/backup">Database backup</a></div><p class="note spaced">Keep a separate private backup of original files and environment settings.</p>`)}
 ${panel("File processing", `${s.worker ? `<div class="pillrow">${badge(s.worker.online ? "Worker online" : "Worker offline")}</div><p>${s.worker.online ? "The processing worker is connected." : "Queued files and AI passes wait until the processing worker starts. Reviews and rankings still work."}</p>` : ""}<p>${s.office ? "LibreOffice detected" : "LibreOffice unavailable. Install Impress from libreoffice.org/download and restart, or upload a matching PDF."}</p><div class="actions spaced">${button("Fetch missing PPTs", "batch_file")}${button("Process pending", "batch_pending")}${button("Retry failures", "batch_retry_file")}${button("Check Drive revisions", "batch_refresh")}</div>`)}
 ${panel("System status", `<div class="pillrow">${badge("API online")}${badge("Database connected")}${badge(s.storage ? "Storage writable" : "Check storage")}${badge(s.ai.ready ? "AI ready" : "AI disabled")}</div><p>${E(s.ai.reason)}</p>${button("AI judgement engine", "toengine")}`)}</div>` +
      jobPanel() +
      panel(
        "Sync history",
        simpleTable(
          ["UTC", "Source", "Status", "Details"],
          s.history.map((h) => [h.at, h.source, h.status, h.detail]),
        ),
      ) +
      panel(
        "Download private reports",
        `<div class="actions">${["submissions", "ai", "human", "criteria", "verified", "workload", "moderation", "failures", "audit", "complete", "rankings", "resolutions", ...(s.frozen ? ["final", "waitlist"] : [])].map(exportLink).join("")}</div>`,
      ),
  );
  const report = (r) =>
    `${r.added} added · ${r.updated} changed · ${r.skipped} skipped · ${r.invalid} invalid · ${r.late} late`;
  control(
    "gtest",
    "/test-google",
    () => ({}),
    (r) => r.responses + " responses · " + r.columns.join(", "),
  );
  control(
    "gviewer",
    "/operations/viewer",
    () => ({}),
    "Sheet and sample file passed Viewer checks",
  );
  control("sync", "/sync", () => ({}), report);
  control(
    "import",
    "/import",
    () => {
      if (!$("xlsx").files.length) throw Error("Choose a file");
      const fd = new FormData();
      fd.append("file", $("xlsx").files[0]);
      return fd;
    },
    report,
  );
  control("schedule", "/settings", () => ({
    auto: $("auto").checked,
    process_auto: $("process").checked,
    interval: Number($("interval").value),
  }));
  control(
    "savedeadline",
    "/deadline",
    () => ({ date: $("closedate").value, time: $("closetime").value }),
    (r) =>
      `Deadline saved · ${r.marked} marked late · ${r.cleared} no longer late`,
  );
  control(
    "cleartime",
    "/deadline",
    () =>
      confirm("Unset the closing time? Undecided late marks will be rechecked.")
        ? { date: $("closedate").value, time: "" }
        : null,
    "Closing time unset",
  );
  on("intake", () =>
    run(async () => {
      const closed = !s.closed,
        reason = $("gatereason").value;
      if (
        !confirm(
          closed
            ? "Run a final synchronization, then close intake? Later responses will be marked late."
            : "Reopen intake? Any draft or approved shortlist will be reset.",
        )
      )
        return;
      toast("Working…");
      let r;
      try {
        r = await post("/intake", { closed, reason });
      } catch (e) {
        if (
          e.status !== 502 ||
          !confirm(e.message + " Close anyway without it? A reason is required.")
        )
          throw e;
        r = await post("/intake", { closed, reason, force: true });
      }
      await refresh();
      await render();
      toast(
        closed
          ? "Intake closed" +
              (r.final_sync
                ? " · " + r.final_sync.added + " added in the final sync"
                : " without a final sync")
          : "Intake reopened",
      );
    }),
  );
  on("toengine", () => {
    page = "engine";
    engine();
  });
  batchControls();
}
const CALLS = {
  alpha: "Alpha",
  beta: "Beta",
  test: "Connection test",
  "calibration-alpha": "Calibration Alpha",
  "calibration-beta": "Calibration Beta",
  external: "Outside this portal",
};
const MODES = {
  manual: ["Complete manual evaluation", "No AI. Evaluators score every deck."],
  dual: [
    "Gemini dual evaluation",
    "Alpha and Beta for every released deck. Two requests per team.",
  ],
  saver: [
    "Gemini quota saving",
    "Alpha for every released deck. Beta only when Alpha raises a flag or you request it.",
  ],
  local: [
    "Local Ollama evaluation",
    "Alpha and Beta on this computer. No quota, and slide text stays here.",
  ],
};
function engine() {
  const s = state,
    q = s.usage;
  shell(
    head(
      "06 // Advisory scoring",
      "AI judgement engine",
      "AI marks are advisory. Marks without a matching slide quote are withheld.",
      button("Refresh", "refresh"),
    ) +
      panel(
        "Evaluation mode",
        `<div class="modes" role="radiogroup" aria-label="Evaluation mode">${Object.entries(
          MODES,
        )
          .map(
            ([k, [label, text]]) =>
              `<label class="mode"><input type="radio" name="mode" value="${k}" ${s.ai.mode === k ? "checked" : ""}><span><b>${E(label)}</b>${E(text)}</span></label>`,
          )
          .join(
            "",
          )}</div><div class="actions spaced">${button("Save mode", "savemode", "primary")}${button(s.ai.locked ? "Unlock evaluation" : "Lock evaluation", "lock", "danger")}</div><div class="callout">${E(s.ai.reason)}</div><p class="note">Changing the mode or model sends queued AI jobs back for approval. Locking stops new AI passes, reviews and calibration votes for everyone.</p>`,
      ) +
      `<div class="grid split">${panel(
        "Gemini access",
        `<p>Configured · ${E(s.model || "No selection")}<br>Discovery · ${E(s.models_at || "Not checked")}<br>Model · ${s.models_at ? (s.models.includes(s.model) ? "Available" : "Unavailable") : "Unknown"}<br>Synthetic check · ${E(s.tested)}<br>Participant decks · ${s.gemini ? "Allowed for released text" : "Off until data-use permission is confirmed"}</p>
 <div class="actions spaced">${button("Discover models", "discover")}${s.confirmed && s.ai.mode !== "local" ? button("Run synthetic test", "testai") : ""}</div>
 ${s.models.length ? `<label class="spaced" for="model">Available models · verify free pricing first</label><select id="model">${s.models.map((m) => `<option ${s.model === m ? "selected" : ""}>${E(m)}</option>`).join("")}</select><label class="checkline"><input id="free" type="checkbox">I confirmed billing is disabled and this model has free text generation for this project.</label>${button("Confirm selected model", "savemodel")}` : ""}`,
      )}
 ${panel(
   "Local Ollama",
   `<p>Selected · ${E(s.local_model || "None")}<br>Discovery · ${E(s.local_at || "Not checked")}<br>Installed models · ${s.local_models.length}<br>Synthetic check · ${E(s.local_tested)}</p><div class="actions spaced">${button("Discover local models", "localdiscover")}${s.ai.mode === "local" ? button("Run local test", "testai") : ""}</div>${s.local_models.length ? `<label class="spaced" for="localmodel">Installed model</label><select id="localmodel">${s.local_models.map((m) => `<option ${s.local_model === m ? "selected" : ""}>${E(m)}</option>`).join("")}</select><div class="actions spaced">${button("Use this model", "savelocal")}</div>` : '<p class="note spaced">Install Ollama from ollama.com on this computer, pull a model, then discover it here. Cloud-hosted Ollama models are not listed.</p>'}`,
 )}
 ${panel("Gemini request budget", `<p><b>Counted by this portal</b></p>` + bar("Pacific day", q.today, q.daily) + bar("Last 60s", q.minute, q.rpm) + `<p>${Object.entries(q.kinds).map(([k, n]) => E((CALLS[k] || k) + " " + n)).join(" · ") || "No requests today"}${q.failed ? ` · ${q.failed} got no usable reply` : ""}</p><p class="spaced"><b>Reported by Google</b></p><p>${q.provider.responses ? `${q.provider.tokens} tokens across ${q.provider.responses} replies today` : "No token report today"}<br>${q.provider.limit ? `Last quota refusal · ${E(q.provider.limit.at)}<br>${E(q.provider.limit.quota)} · limit ${E(q.provider.limit.value)}` : "No quota refusal recorded"}</p><p class="note">Google does not report how many requests are left. Check Google AI Studio for the project's own figure. The limits below apply to this portal only.</p>` + `<div class="formrow"><label>Daily limit<input type="number" id="daily" value="${q.daily}" min="1"></label><label>Per minute<input type="number" id="rpm" value="${q.rpm}" min="1"></label></div>${button("Save limits", "limits")}<p class="spaced">${q.cooldown} seconds of provider cooldown</p><div class="formrow"><label>Requests made elsewhere<input type="number" id="extcount" min="1" max="1000"></label><label>Where they were made<input id="extnote" maxlength="200"></label></div>${button("Add to today's count", "external")}`)}
 ${panel(
   "Evaluation controls",
   `<div class="callout">Unpaid Gemini may use input for product improvement. Release only anonymous, nonconfidential text.</div><div class="actions">${button("Start evaluations", "batch_ai", "primary")}${button(s.paused ? "Resume queue" : "Pause queue", s.paused ? "batch_resume" : "batch_pause")}${button("Retry failed evaluations", "batch_retry_ai")}</div>`,
 )}</div>` +
      jobPanel() +
      panel(
        "Rubric / 100 marks",
        s.rubric
          .map(
            ([k, w]) =>
              `<div class="scoreline"><span>${E(k)}</span><b class="red">${w}</b></div>`,
          )
          .join(""),
      ),
  );
  control("savemode", "/settings", () => {
    const mode = document.querySelector("[name=mode]:checked").value;
    return ["dual", "saver"].includes(mode) &&
      mode !== s.ai.mode &&
      !confirm(
        "Select Gemini? Participant decks still need the data-use gate and per-deck release.",
      )
      ? null
      : { mode };
  });
  control("lock", "/settings", () =>
    s.ai.locked || confirm("Lock evaluation for all evaluators?")
      ? { evaluation_lock: !s.ai.locked }
      : null,
  );
  control(
    "discover",
    "/models",
    () => ({}),
    (r) => r.length + " models discovered",
  );
  control(
    "localdiscover",
    "/local-models",
    () => ({}),
    (r) => r.length + " local models found",
  );
  control("savelocal", "/settings", () => ({
    local_model: $("localmodel").value,
  }));
  control("testai", "/test-ai", () => ({}), "Synthetic response validated");
  control("limits", "/settings", () => ({
    daily: Number($("daily").value),
    rpm: Number($("rpm").value),
  }));
  control(
    "external",
    "/usage/external",
    () => ({ count: Number($("extcount").value), note: $("extnote").value }),
    (v) => v.today + " requests counted today",
  );
  control("savemodel", "/settings", () => ({
    model: $("model").value,
    free: $("free").checked,
  }));
  batchControls();
}
const halfSteps = (cur) =>
  '<option value="">0–5</option>' +
  Array.from({ length: 11 }, (_, i) => i / 2)
    .map((n) => `<option ${n === cur ? "selected" : ""}>${n}</option>`)
    .join("");
const total = (ratings) =>
  ratings.reduce((sum, v, i) => sum + (v * state.rubric[i][1]) / 5, 0);
let sampleId = 1;
function calibrationTables(r) {
  if (!r.references) return "";
  const signed = (v) => (v > 0 ? "+" : "") + v.toFixed(2);
  return (
    simpleTable(
      ["Criterion · rating points 0–5", "AI mean absolute error", "AI above or below", "Evaluator spread"],
      state.rubric.map(([k], i) => [
        k,
        r.compared ? r.criterion_error[i].toFixed(2) : "—",
        r.compared ? signed(r.bias[i]) : "—",
        r.criterion_spread[i].toFixed(2),
      ]),
    ) +
    `<p class="spaced">Evaluator mean absolute error / 100 · ${Object.entries(r.evaluators).map(([u, v]) => E(name(u)) + " " + num(v)).join(" · ")}</p>` +
    (r.disagreements.length
      ? simpleTable(
          ["Disagreement", "AI minus committee"],
          r.disagreements.map((d) => [
            "Sample " + d.sample + " · " + d.criterion,
            signed(d.gap),
          ]),
        )
      : r.compared
        ? "<p>No criterion differs by 1 point or more.</p>"
        : "")
  );
}
async function calibration() {
  const d = await api("/calibration"),
    x = d.samples.find((v) => v.id === sampleId),
    r = d.report;
  const scoring = !x.reference && !state.ai.locked && !state.frozen;
  const form = (prefix, ratings, note, label, noteLabel) =>
    `<form id="${prefix}form">${state.rubric.map(([k, w], i) => `<div class="scoreline"><label for="${prefix}${i}">${E(k)} <small>/ ${w}</small></label><select id="${prefix}${i}" required>${halfSteps(ratings?.[i])}</select></div>`).join("")}<div class="field"><label for="${prefix}note">${noteLabel}</label><textarea id="${prefix}note" rows="3" required minlength="10">${E(note)}</textarea></div><button type="submit" class="primary wide">${label}</button></form>`;
  const compare = x.reference
    ? simpleTable(
        [
          "Criterion",
          "Committee",
          ...x.others.map((o) => name(o.actor)),
          ...Object.keys(x.runs).map((k) => "V4 " + k),
        ],
        [
          ...state.rubric.map(([k], i) => [
            k,
            x.reference.ratings[i],
            ...x.others.map((o) => o.ratings[i]),
            ...Object.values(x.runs).map((o) => o.ratings[i]),
          ]),
          [
            "Total / 100",
            num(x.reference.score),
            ...x.others.map((o) => num(o.score)),
            ...Object.values(x.runs).map((o) => num(o.score)),
          ],
        ],
      ) +
      `<p class="note spaced">Earlier V3 totals · Alpha ${num(x.v3.alpha)} · Beta ${num(x.v3.beta)}</p>`
    : "";
  shell(
    head(
      "05 // Shared standard",
      "Human calibration",
      "Score five synthetic decks with the same rubric. The committee reference shows how far the AI marks drift.",
      button("Refresh", "refresh"),
    ) +
      `<div class="actions" id="samples">${d.samples.map((v) => `<button data-sample="${v.id}" class="${v.id === sampleId ? "primary" : ""}">Sample ${v.id}${v.reference ? " · done" : v.mine ? " · voted" : ""}</button>`).join("")}</div>
 <div class="workspace spaced"><div class="stack">${panel("Sample " + x.id + " · " + d.problem, `<div class="evidence">${E(x.text)}</div><p class="note spaced">Synthetic text. No participant wrote it.</p>`)}</div>
 <div class="stack">${panel(
   "Your vote",
   scoring
     ? `<p class="spaced">${x.votes} recorded. Other votes and AI marks stay hidden while scoring is open.</p>` +
         form(
           "vote",
           x.mine?.ratings,
           x.mine?.note,
           x.mine ? "Update vote" : "Submit vote",
           "Evidence behind your marks",
         )
     : x.mine
       ? `<p>You scored ${num(total(x.mine.ratings))} / 100. ${E(x.mine.note)}</p>`
       : "<p>Voting is closed for this sample.</p>",
 )}
 ${
   admin() && x.others && !state.frozen
     ? panel(
         "Committee reference",
         x.others
           .map(
             (o) =>
               `<p>${E(name(o.actor))} · ${num(o.score)} · ${E(o.note)}</p>`,
           )
           .join("") +
           (x.votes >= 2
             ? x.reference
               ? "<p>The reference is final because AI marks are now visible.</p>"
               : `<p class="note">${x.votes} of 4 evaluators have scored. Recording the reference ends voting and shows the AI marks.</p>` +
                 form(
                   "ref",
                   null,
                   "",
                   "Record reference",
                   "How the committee agreed",
                 )
             : "<p>Two votes are needed before you can record a reference.</p>"),
       )
     : ""
 }</div></div>${x.reference ? panel("Comparison", compare) : ""}` +
      (r
        ? panel(
            "AI against the committee",
            `<div class="grid kpis">${card("References", r.references + "/5", "Recorded by the committee")}${card("V3 error", num(r.v3_error), "Mean marks from reference")}${card("V4 error", num(r.v4_error), "Mean absolute error · samples " + r.compared)}${card("Unsupported marks", r.v4_slots ? r.v4_issues + "/" + r.v4_slots : "—", "V4 now · V3 had " + r.v3_issues + "/" + r.v3_slots)}</div><p class="note">V4 withholds every unsupported mark. V3 kept them in the total.</p>${calibrationTables(r)}<div class="actions spaced">${button("Run Alpha on sample " + x.id, "runalpha")}${button("Run Beta on sample " + x.id, "runbeta")}</div><p class="note spaced">${E(state.ai.mode === "manual" ? "Select an AI mode first." : state.ai.mode === "local" ? "Runs locally." : "Each run uses one Gemini request. Only this synthetic text is sent.")}</p>
 <label for="guidance" class="spaced">Guidance added to every AI prompt</label><textarea id="guidance" rows="4" maxlength="2000">${E(d.guidance)}</textarea>${r.suggestion ? `<p class="note">Suggested from the gaps above · ${E(r.suggestion)}</p>` : ""}<div class="actions spaced">${r.suggestion ? button("Use suggestion", "usesuggestion") : ""}${button("Save guidance", "saveguidance")}</div>`,
          )
        : ""),
  );
  on("refresh", reload);
  document.querySelectorAll("[data-sample]").forEach((b) =>
    b.addEventListener("click", () => {
      sampleId = Number(b.dataset.sample);
      run(render);
    }),
  );
  for (const [prefix, path, message] of [
    ["vote", "/vote", "Vote recorded"],
    ["ref", "/reference", "Committee reference recorded"],
  ])
    on(
      prefix + "form",
      (e) => {
        e.preventDefault();
        run(async () => {
          const early = prefix === "ref" && x.votes < 4;
          if (
            prefix === "ref" &&
            !confirm(
              early
                ? `Only ${x.votes} of 4 evaluators have scored. End voting now? The reference cannot be changed.`
                : "Record this reference? It cannot be changed.",
            )
          )
            return;
          await post("/calibration/" + x.id + path, {
            early,
            ratings: state.rubric.map((_, i) => Number($(prefix + i).value)),
            note: $(prefix + "note").value,
          });
          await render();
          toast(message);
        });
      },
      "submit",
    );
  for (const which of ["alpha", "beta"])
    control(
      "run" + which,
      "/calibration/" + x.id + "/run",
      () => ({ which }),
      (v) =>
        v.sealed
          ? "Synthetic run saved. Marks appear after the committee reference is recorded."
          : "Synthetic run · " + num(v.score) + " / 100",
    );
  on("usesuggestion", () => ($("guidance").value = r.suggestion));
  control(
    "saveguidance",
    "/calibration/guidance",
    () =>
      confirm("Save this guidance? Queued AI jobs will need approval again.")
        ? { text: $("guidance").value }
        : null,
    (v) => "Prompt revision " + v.revision,
  );
}
function deadlinePanel(s) {
  const d = s.deadline;
  return `<section class="panel" id="deadline"><div class="panel-title"><h2>Submission deadline</h2>${badge(s.closed ? "INTAKE CLOSED" : "INTAKE OPEN")}</div><div class="deadline"><div><div class="number" data-countdown></div><p>${E(d.label)}${d.closed_at ? "<br>Closed " + E(new Date(d.closed_at).toLocaleString("en-IN", { timeZone: "Asia/Kolkata" })) + " IST" : ""}<br>${d.late_pending} late entries await your decision</p></div>
 <div><div class="formrow"><div><label for="closedate">Closing date</label><input type="date" id="closedate" value="${E(d.date)}" required ${s.frozen ? "disabled" : ""}></div><div><label for="closetime">Closing time · Asia/Kolkata</label><input type="time" id="closetime" value="${E(d.time)}" ${s.frozen ? "disabled" : ""}></div></div>${s.frozen ? "" : `<div class="actions">${button("Save deadline", "savedeadline", "primary")}${d.time ? button("Unset time", "cleartime") : ""}</div><label for="gatereason" class="spaced">Reason for ${s.closed ? "reopening" : "closing"} intake${s.closed ? "" : " · optional"}</label><input id="gatereason" maxlength="500"><div class="actions spaced">${button(s.closed ? "Reopen intake" : "Close intake", "intake", "danger")}</div>`}</div></div><p class="note">The deadline marks later responses as late. It never closes intake or rejects anyone. You close intake here, after a final synchronization. Sync keeps recording later responses until results are locked.</p></section>`;
}
let clockOffset = 0;
function countdownText() {
  const d = state?.deadline;
  if (!d) return "";
  if (!d.epoch) return "Closing time not set";
  const gap = Math.round(d.epoch - (Date.now() / 1000 + clockOffset)),
    n = Math.abs(gap),
    two = (v) => String(v).padStart(2, "0"),
    text = `${n >= 86400 ? Math.floor(n / 86400) + "d " : ""}${two(Math.floor((n % 86400) / 3600))}:${two(Math.floor((n % 3600) / 60))}:${two(n % 60)}`;
  return gap >= 0 ? "Closes in " + text : "Deadline passed " + text + " ago";
}
function tickCountdown() {
  const text = countdownText();
  document
    .querySelectorAll("[data-countdown]")
    .forEach((el) => (el.textContent = text));
}
setInterval(tickCountdown, 1000);
async function rankings() {
  const d = await api("/rankings"),
    final = page === "final";
  const action =
    d.phase === "generated"
      ? "approve"
      : d.phase === "approved"
        ? "lock"
        : "generate";
  shell(
    head(
      final ? "08 // Committee" : "07 // Leaderboard",
      final ? "Final shortlist" : "Ranking matrix",
      final
        ? "Review the first 100 verified teams. Approval and locking are separate decisions."
        : "Filter by sector to see sector ranks. AI scores are advisory.",
      exportLink("rankings"),
    ) +
      `<div class="grid kpis">${card("Verified", d.rows.length, d.eligible + " eligible")}${card("Candidates", Math.min(100, d.rows.length), "Capacity 100")}${card("Waitlist", Math.max(0, d.rows.length - 100), "Outside first 100")}${card("Locked", d.final.length, d.phase)}</div>` +
      (final
        ? ""
        : `<div class="tools"><input id="rq" placeholder="Search team / ID" aria-label="Search team"><select id="rps" aria-label="Sector"><option value="">Overall</option>${Object.keys(
            state.ps,
          )
            .map((k) => `<option>${k}</option>`)
            .join(
              "",
            )}</select><select id="rtype" aria-label="Ranking"><option>Verified</option><option>AI</option></select><select id="rflag" aria-label="Flags"><option>All</option><option>Flagged</option></select></div>`) +
      `<p class="note">Criterion marks follow rubric order · 15 / 20 / 20 / 20 / 10 / 10 / 5</p><div id="rtable"></div><div class="callout">Within 3 marks of the cutoff, a second reviewer must verify the score. ${d.unresolved ? "Exact tie at cutoff. Enter committee priority and reason in Review Terminal." : ""}</div>` +
      (state.frozen || !d.blockers.length
        ? ""
        : panel(
            "Before approval",
            `<ul id="blockers">${d.blockers.map((b) => `<li>${E(b)}</li>`).join("")}</ul>`,
          )) +
      (state.frozen
        ? exportLink("final") +
          `<a class="exportlink" href="${A}/export.xlsx/final">Final XLSX</a>` +
          exportLink("waitlist")
        : final
          ? panel(
              "Committee decision",
              `<p>${E(d.phase.toUpperCase())} · Reconcile all responses and close intake before approving. Locking is permanent. No results are published.</p><div class="actions spaced">${button("Generate preliminary shortlist", "generate")}${action !== "generate" ? `<input id="confirm" aria-label="Confirmation" placeholder="Type ${action === "approve" ? "APPROVE SHORTLIST" : "LOCK RESULTS"}">${button(action === "approve" ? "Approve shortlist" : "Lock final results", "confirmact", "primary")}` : ""}</div>`,
            )
          : panel(
              "Tie-breaks after verified total",
              d.order
                .map(
                  (v, i) =>
                    `<label class="spaced">Criterion ${i + 1}<select id="tie${i}">${[2, 3, 1].map((k) => `<option value="${k}" ${k === v ? "selected" : ""}>${E(state.rubric[k][0])}</option>`).join("")}</select></label>`,
                )
                .join("") +
                button("Save tie-breaks", "ties") +
                "<p>Committee priority resolves remaining ties.</p>",
            )),
  );
  function draw() {
    const ai = $("rtype")?.value === "AI",
      ps = $("rps")?.value;
    const rows = (ai ? d.ai : d.rows)
      .filter((x) => !ps || x.ps === ps)
      .map((x, i) => ({ ...x, place: i + 1 }))
      .filter(
        (x) =>
          (!$("rq") ||
            [x.name, x.code]
              .join(" ")
              .toLowerCase()
              .includes($("rq").value.toLowerCase())) &&
          ($("rflag")?.value !== "Flagged" || x.flags.length),
      );
    $("rtable").innerHTML =
      `<div class="tablewrap spaced"><table><thead><tr><th>Rank</th><th>Team</th><th>PS</th><th>Total</th><th>Marks</th><th>Eligibility / moderation</th><th>Review</th></tr></thead><tbody>${rows.map((x) => `<tr><td>${x.place} ${final ? (x.place <= 100 ? "· Top" : "· Waitlist") : ""}</td><td>${E(x.code)} · ${E(x.name)}</td><td>${E(x.ps)}</td><td>${num(ai ? x.ai_avg : x.final_score)}</td><td>${(ai ? x.ai_marks : x.marks).map((v, i) => (v * state.rubric[i][1]) / 5).join(" / ")}</td><td>${badge(x.eligibility)} ${x.flags.length ? (x.second_by ? "Resolved" : "Flagged") : "Clear"}</td><td><button data-team="${x.id}">Open</button></td></tr>`).join("") || '<tr><td colspan="7" class="empty">No qualifying scores yet.</td></tr>'}</tbody></table></div>`;
    openTeams();
  }
  for (const id of ["rq", "rps", "rtype", "rflag"]) on(id, draw, "input");
  draw();
  control("ties", "/settings", () => ({
    order: [0, 1, 2].map((i) => Number($("tie" + i).value)),
  }));
  control("generate", "/shortlist/generate", () =>
    d.phase !== "approved" || confirm("Replace approval with a fresh draft?")
      ? {}
      : null,
  );
  control("confirmact", "/shortlist/" + action, () => ({
    confirm: $("confirm").value,
  }));
}

function livePanel(s) {
  const m = s.live;
  return `<div class="liveinfo"><span class="green">● LIVE SUPERVISION</span><span>${E(new Date().toLocaleTimeString())} · refresh 5s</span></div>
 <div class="grid kpis">
 ${card("Responses", s.responses, (s.new_count ?? 0) + " new or updated at last sync")}
 ${card("Unique eligible", m.unique_eligible, m.awaiting_eligibility + " pending eligibility")}
 ${card("Human work left", m.remaining_reviews, m.pending_reviews + " primary + " + m.moderation + " second reviews")}
 ${card("Local calls left", m.budget, "Daily cap · resets midnight Pacific")}
 </div>
 <div class="grid split">${panel("Document processing", bar("Downloaded", s.downloaded, s.items.length) + bar("Extracted", s.items.filter((x) => x.has_text).length, s.items.length) + bar("Layout PDF", m.preview_count, s.items.length) + `<p>${m.waiting_files} active or queued · ${m.failed} failed jobs</p>`)}
 ${panel("Evaluation queue", bar("AI pairs", m.ai_complete, s.items.length) + bar("AI jobs", m.ai_jobs_done, m.ai_attempted) + `<p>${m.ai_active} pending jobs · ${m.authorized} cleared and unfinished</p><p>${m.unresolved_duplicates} eligible records need duplicate resolution · ${m.late_pending} late entries undecided</p>`)}
 </div>`;
}
function adminControls() {
  if (!admin() || state.frozen) return "";
  return `<section class="panel controls"><div class="panel-title"><h2>Operations</h2>${badge(state.ai.ready ? (state.paused ? "AI paused" : "AI enabled") : "Participant AI off")}</div>
 <div class="ops">${["Sync submissions", "Process pending PPTs", "Test AI engine", "Start authorised AI evaluation", "Pause evaluation", "Resume evaluation", "Retry failed jobs", "Assign human reviewers", "Generate preliminary rankings", "Generate top 100 shortlist"].map((label, i) => button(label, "op" + i, i === 0 ? "primary" : "")).join("")}</div>
 <p class="note spaced" id="opresult" role="status">${state.auto ? "Sync every " + state.interval + " min" : "Scheduled sync off"} · ${state.process_auto ? "Auto processing on" : "Auto processing off"} · Decisions remain with the committee.</p></section>`;
}
function bindOperations() {
  const actions = [
    [
      "/sync",
      (r) => `${r.added} added · ${r.updated} changed · ${r.invalid} invalid`,
    ],
    ["/queue/pending", (r) => r.queued + " files queued"],
    ["/test-ai", (r) => r.criteria + " criteria validated on synthetic data"],
    [
      "/queue/ai",
      (r) => r.queued + " authorised teams queued",
      () =>
        state.ai.mode === "local"
          ? "Evaluate every eligible deck on this computer?"
          : "Send only explicitly approved and released text to Gemini?",
    ],
    ["/queue/pause", () => "New AI calls paused"],
    [
      "/queue/resume",
      () => "AI queue resumed",
      "Resume previously authorised AI jobs?",
    ],
    [
      "/operations/retry",
      (r) => r.queued + " failed jobs requeued",
      "Retry failed file jobs and previously authorised AI jobs?",
    ],
    [
      "/operations/assign",
      (r) =>
        "Assignments E1–E4 · " +
        r.loads.join(" / ") +
        " · " +
        r.changed +
        " changed",
      "Balance outstanding assignments? Completed reviews and manual assignments are preserved.",
    ],
    [
      "/operations/rankings",
      (r) => r.verified + " verified and " + r.ai + " AI rankings generated",
    ],
    [
      "/shortlist/generate",
      (r) => r.selected + " provisional candidates",
      "Create a fresh draft and reset any previous approval?",
    ],
  ];
  actions.forEach(([path, msg, prompt], i) =>
    on("op" + i, () =>
      run(async () => {
        if (prompt && !confirm(typeof prompt === "function" ? prompt() : prompt))
          return;
        toast("Working…");
        const result = await post(path);
        await refresh();
        if (i === 8 || i === 9) page = i === 8 ? "rankings" : "final";
        await render();
        if ($("opresult")) $("opresult").textContent = msg(result);
        toast(msg(result));
      }),
    ),
  );
}
function stageLine(x) {
  const labels = [
    x.job,
    x.stage,
    "v" + x.version,
    x.preview_mode === "text"
      ? "TEXT ONLY"
      : x.preview_mode === "slides"
        ? "LAYOUT"
        : "",
  ];
  return labels.filter(Boolean).map(E).join(" · ");
}
let polling = false;
setInterval(async () => {
  if (
    polling ||
    busy ||
    !session ||
    selected ||
    document.hidden ||
    ![
      "overview",
      "submissions",
      "queue",
      "moderation",
      "engine",
      "settings",
    ].includes(page)
  )
    return;
  polling = true;
  const original = page,
    who = session;
  try {
    const s = await api("/state");
    if (busy || selected || page !== original || session !== who) return;
    setState(s);
    if ($("live")) $("live").innerHTML = livePanel(s);
    if ($("joblive")) $("joblive").innerHTML = jobPanelBody();
    for (const item of s.items) {
      const node = $("stage" + item.id);
      if (node) node.innerHTML = stageLine(item);
    }
    if (
      $("listrefresh") &&
      Number($("listrefresh").dataset.total) !== s.items.length
    )
      $("listrefresh").textContent = "New records · Refresh list";
  } catch (error) {
    if (error.status === 401) login();
    else if ($("live"))
      $("live").innerHTML =
        '<p class="callout">Live updates unavailable. Retrying…</p>';
  } finally {
    polling = false;
  }
}, 5000);
function reviewNavigation(t) {
  const sequence = reviewSequence.includes(t.id)
    ? reviewSequence
    : state.items
        .filter((x) => page !== "queue" || x.owner === session.user)
        .map((x) => x.id);
  const position = sequence.indexOf(t.id);
  for (const [id, offset] of [
    ["prevteam", -1],
    ["nextteam", 1],
  ]) {
    const target = sequence[position + offset];
    $(id).disabled = !target;
    on(id, () =>
      run(async () => {
        if (
          ($("reviewnote")?.value || $("quicknote")?.value) &&
          !confirm("Leave this unsaved review?")
        )
          return;
        selected = target;
        await workspace();
        window.scrollTo(0, 0);
      }),
    );
  }
}
function quickReview(s) {
  return `<details id="quick"><summary>Quick approval · ${num(s.ai_avg)} / 100</summary>
 ${s.ai_marks.map((n, i) => `<div class="scoreline">${E(state.rubric[i][0])}<b>${(n * state.rubric[i][1]) / 5} / ${state.rubric[i][1]}</b></div>`).join("")}
 <label for="quicknote">Evidence checked and decision rationale</label><textarea id="quicknote" minlength="10"></textarea>
 ${button("Approve average as human marks", "approvequick", "primary")}</details>`;
}
