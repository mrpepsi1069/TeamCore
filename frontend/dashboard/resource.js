// Generic, spec-driven table + form for every resource. The field list comes from the backend (/api/meta) so the
// browser and the server always validate the same shape.
import { state, can } from "./state.js";
import { g } from "./api.js";
import { h, clear, spinner, toast, modal, confirmDialog, fmtDate, nameOfChannel, nameOfRole, errorBox, pageHead, plain,
  readImageFile, readTextFile } from "./ui.js";
import { showFusion } from "./fusion.js";

const isoToLocalInput = (iso) => {
  if (!iso) return "";
  const d = new Date(iso);
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
};
const intToHex = (n) => "#" + Number(n ?? 0xff7a1a).toString(16).padStart(6, "0");

// ───────── form fields ─────────
function option(value, label, selected) { return h("option", { value, selected: selected || null }, label); }

function fieldInput(f, value) {
  const m = state.gmeta;
  const id = `f_${f.name}`;
  const req = !!f.required;
  let el, get;
  const pickList = (items, mapper, multi) => {
    const sel = h("select", { id, multiple: multi || null });
    if (!multi && !req) sel.append(option("", "— none —"));
    items.forEach((it) => { const [v, l] = mapper(it); sel.append(option(v, l, multi ? (value || []).includes(v) : String(value ?? "") === String(v))); });
    return sel;
  };

  if (f.picker === "channel") {
    el = pickList(m.channels.filter((c) => ["text", "news"].includes(c.type)), (c) => [c.id, `#${c.name}${c.category ? ` — ${c.category}` : ""}`]);
    get = () => el.value || undefined;
  } else if (f.picker === "role") {
    el = pickList(m.roles.filter((r) => r.id !== state.gid), (r) => [r.id, `@${r.name}`]);
    get = () => el.value || undefined;
  } else if (f.picker === "roles") {
    el = pickList(m.roles.filter((r) => r.id !== state.gid && !r.managed), (r) => [r.id, `@${r.name}`], true);
    get = () => [...el.selectedOptions].map((o) => o.value);
  } else if (f.picker === "team") {
    el = pickList(m.teams, (t) => [String(t.id), t.name]);
    get = () => (el.value === "" ? undefined : Number(el.value));
  } else if (["competition", "division", "timezone"].includes(f.picker)) {
    const listId = `dl_${f.picker}`;
    const items = f.picker === "competition" ? m.competitions : f.picker === "division" ? [...new Set(m.divisions.map((d) => d.name))] : m.timezones;
    el = h("input", { id, list: listId, value: value ?? f.default ?? (f.picker === "timezone" ? state.prefs.timezone : "") , maxLength: f.max || 100 });
    const dl = h("datalist", { id: listId }, items.map((x) => h("option", { value: x })));
    get = () => el.value.trim() || undefined;
    el = h("div", {}, el, dl); const inner = el.firstChild; get = () => inner.value.trim() || undefined;
  } else if (f.type === "bool") {
    el = h("input", { id, type: "checkbox", checked: value ?? f.default ?? false });
    get = () => el.checked;
  } else if (f.type === "select") {
    el = h("select", { id }, f.choices.map((c) => option(String(c), String(c).replace(/_/g, " "), String(value ?? f.default ?? f.choices[0]) === String(c))));
    get = () => el.value;
  } else if (f.type === "text" || f.type === "lines" || f.type === "embed_fields") {
    const v = Array.isArray(value) ? (f.type === "embed_fields" ? value.map((x) => `${x.name} | ${x.value} | ${x.inline ? "yes" : "no"}`) : value).join("\n") : value ?? "";
    el = h("textarea", { id, value: v, maxLength: f.type === "text" ? f.max || 4000 : null, placeholder: f.type === "lines" ? "One per line" : f.type === "embed_fields" ? "name | value | yes/no" : "" });
    get = () => el.value;
  } else if (f.type === "int") {
    el = h("input", { id, type: "number", value: value ?? f.default ?? "", min: f.min ?? null, max: f.max ?? null });
    get = () => (el.value === "" ? undefined : Number(el.value));
  } else if (f.type === "datetime") {
    el = h("input", { id, type: "datetime-local", value: isoToLocalInput(value) });
    get = () => (el.value ? new Date(el.value).toISOString() : undefined);
  } else if (f.type === "color") {
    el = h("input", { id, type: "color", value: intToHex(value ?? f.default) });
    get = () => el.value;
  } else if (f.type === "url") {
    el = h("input", { id, type: "url", value: value ?? "", placeholder: "https://…", autocomplete: "off" });
    get = () => el.value.trim() || undefined;
  } else {
    el = h("input", { id, type: "text", value: value ?? f.default ?? "", maxLength: f.max || 200, autocomplete: "off" });
    get = () => el.value.trim() || undefined;
  }
  const label = f.label + (f.type === "datetime" ? " (your local time)" : "");
  const wrap = h("div", { class: "field", dataset: { name: f.name } }, h("label", { for: id }, label + (req ? " *" : "")), el, f.help ? h("div", { class: "help" }, f.help) : null, h("div", { class: "err" }));
  return { wrap, get, f };
}

// Matches: a result can be logged with just a score, then get its Football Fusion stat sheet or more box-score
// screenshots later from this same edit dialog — people often have the images before the export, or the other way round.
function matchExtras(row) {
  const teams = state.gmeta.teams || [];
  const reportLocked = !state.premium?.active;  // a stat sheet comes from a Football Fusion report; screenshots stay free
  const report = h("textarea", { rows: 7, maxLength: 20000, placeholder: "Paste the Football Fusion export, or pick its .json / .txt file." });
  const reportFile = h("input", { type: "file", accept: ".json,.txt,application/json,text/plain" });
  const reportNote = h("div", { class: "help" }, row.ff
    ? "A stat sheet is already attached — adding another replaces it, including the per-player numbers behind Stats."
    : "Optional — adds this match's stat sheet, including the per-player numbers behind Stats.");
  const shots = h("input", { type: "file", accept: "image/png,image/jpeg,image/webp", multiple: true });
  const shotsNote = h("div", { class: "help" }, row.shots
    ? `${row.shots} screenshot${row.shots > 1 ? "s" : ""} attached — pick more to add them.`
    : "Optional — pick one or more box-score screenshots; they are stored with the match.");
  // Each side of the report is picked on its own: one of our teams, or “others” when the report names a team the
  // dashboard doesn't have. The sheet attaches either way — the match keeps the teams it was logged with.
  const homeSide = h("select", { onchange: () => paintSides() });
  const awaySide = h("select", { onchange: () => paintSides() });
  const sidesLead = h("p", { class: "page-sub" });
  const sides = h("div", { class: "hidden" }, sidesLead,
    h("div", { class: "row" },
      h("div", { class: "field" }, h("label", {}, "Home"), homeSide),
      h("div", { class: "field" }, h("label", {}, "Away"), awaySide)),
    h("div", { class: "help" }, "One of your teams per side, or “others” for a team that isn't in the dashboard — either way the sheet is attached to this match."));
  const err = h("div", { class: "err" });
  let images = [];
  let parsed = null;  // the /matches/ff/preview answer for the text in the box
  let parsedFor = "";

  const nameOf = (sel, side) => (teams.find((t) => String(t.id) === sel.value) || {}).name || side.name;
  function paintSides() {
    if (!parsed) return;
    const [home, away] = parsed.sides;
    sidesLead.textContent = `Will attach ${nameOf(homeSide, home)} ${home.score} – ${away.score} ${nameOf(awaySide, away)}.`;
  }
  function showSides(p, text) {
    parsed = p;
    parsedFor = text;
    const fill = (sel, side) => {  // the team the report's name matched, or “others” when it matched none
      clear(sel).append(option("", "— others —"), ...teams.map((t) => option(String(t.id), t.name)));
      sel.value = side.team_id ? String(side.team_id) : "";
    };
    fill(homeSide, p.sides[0]);
    fill(awaySide, p.sides[1]);
    sides.classList.remove("hidden");
    paintSides();
  }
  function hideSides() {
    parsed = null;
    parsedFor = "";
    sides.classList.add("hidden");
    sidesLead.textContent = "";
  }
  // Read the report as it is pasted, so both pickers start on the teams its names matched. A half-pasted report is not
  // an error yet — that shows when the dialog is saved.
  let look = 0;
  function readReport() {
    clearTimeout(look);
    hideSides();
    const text = report.value.trim();
    if (!text) return;
    look = setTimeout(async () => {
      try {
        const p = await g("/matches/ff/preview", { method: "POST", body: { report: text } });
        if (report.value.trim() === text) showSides(p, text);  // a parse that finished after the box changed is stale
      } catch { /* a half-pasted report — the error shows when the dialog is saved */ }
    }, 600);
  }
  report.addEventListener("input", readReport);

  reportFile.addEventListener("change", async () => {
    err.textContent = "";
    const f = reportFile.files && reportFile.files[0];
    if (!f) return;
    try {
      report.value = await readTextFile(f, report.maxLength);
      readReport();
      reportNote.textContent = `Loaded ${f.name} — it is added when you save.`;
    } catch (e) {
      err.textContent = e.message;
      reportFile.value = "";
    }
  });

  shots.addEventListener("change", async () => {
    err.textContent = "";
    images = [];
    const picked = [...(shots.files || [])];
    if (!picked.length) return;
    try {
      for (const f of picked) {
        if (f.size > 10 * 1024 * 1024) throw new Error("One of those images is over 10 MB — crop it or take a smaller one.");
        images.push(await readImageFile(f));
      }
      shotsNote.textContent = `${images.length} new screenshot${images.length > 1 ? "s" : ""} ready — added when you save.`;
    } catch (e) {
      err.textContent = e.message;
      images = [];
      shots.value = "";
    }
  });

  const send = async () => {
    const notes = [];
    const text = reportLocked ? "" : report.value.trim();
    if (text) {
      // A save can beat the debounce, so make sure both pickers are filled before the answer is asked for.
      if (parsedFor !== text) showSides(await g("/matches/ff/preview", { method: "POST", body: { report: text } }), text);
      const picks = [homeSide.value ? Number(homeSide.value) : null, awaySide.value ? Number(awaySide.value) : null];
      notes.push((await g(`/matches/${row.id}/stats`, { method: "POST", body: { report: report.value, picks } })).notice);
    }
    if (images.length) {
      notes.push((await g(`/matches/${row.id}/shots`, { method: "POST", body: { images } })).notice);
    }
    return notes.filter(Boolean).join(" ");
  };

  const reportField = reportLocked
    ? h("div", { class: "field" }, h("label", {}, "Football Fusion export"),
        h("div", { class: "premium-lock" }, h("b", {}, "🔒 Football Fusion stat sheets need Premium"),
          h("span", {}, "The report's per-player numbers and the Records slices need Premium. Box-score screenshots stay free — add them below.")))
    : h("div", { class: "field" }, h("label", {}, "Football Fusion export"), report, reportFile, reportNote);

  return {
    send,
    wrap: h("div", { class: "card tight" },
      h("h2", {}, "Stat sheet & screenshots"),
      h("p", { class: "help" }, "Logged this match without its stats? Add the Football Fusion export and the box-score images here. The match keeps its teams and date; the report's own score is applied to it."),
      reportField,
      sides,
      h("div", { class: "field" }, h("label", {}, "Box-score screenshots"), shots, shotsNote),
      err),
  };
}

export function openForm(spec, row, onSaved, { prefill } = {}) {
  const editing = !!row;
  const source = row || prefill || null;
  const inputs = spec.fields.filter((f) => !f.readonly && !(editing && f.create_only))
    .map((f) => fieldInput(f, source?.[f.name] ?? (f.name === "role_ids" ? (source?.roles || []).map((r) => r.role_id) : undefined)));
  const extras = editing && spec.key === "matches" ? matchExtras(row) : null;
  const body = h("div", {}, inputs.map((i) => i.wrap), extras ? extras.wrap : null, h("div", { class: "err", id: "form-err" }));
  const showErrors = (errors) => {
    body.querySelectorAll(".err").forEach((e) => (e.textContent = ""));
    for (const [k, v] of Object.entries(errors || {})) {
      const holder = k === "_" ? body.querySelector("#form-err") : body.querySelector(`[data-name="${k}"] .err`) || body.querySelector("#form-err");
      holder.textContent = k === "_" || !body.querySelector(`[data-name="${k}"]`) ? `${k === "_" ? "" : k + ": "}${v}` : v;
    }
  };
  modal(`${editing ? "Edit" : "New"} ${spec.label.replace(/s$/, "")}`, body, [
    { label: "Cancel", onClick: (c) => c() },
    { label: editing ? "Save changes" : "Create", cls: "primary", onClick: async (close, btns) => {
      const data = {};
      inputs.forEach((i) => { const v = i.get(); if (v !== undefined) data[i.f.name] = v; else if (editing) data[i.f.name] = ""; });
      btns.forEach((b) => (b.disabled = true));
      try {
        const res = editing ? await g(`/r/${spec.key}/${row.id}`, { method: "PATCH", body: data }) : await g(`/r/${spec.key}`, { method: "POST", body: data });
        let note = "";
        if (extras) {
          try {
            note = await extras.send();
          } catch (e) {  // the fields were saved; keep the dialog open so the stats/screenshots can be retried
            showErrors({ _: `Saved the match, but the stat sheet / screenshots failed: ${e.errors?.report || e.errors?.image || e.message}` });
            btns.forEach((b) => (b.disabled = false));
            return;
          }
        }
        close();
        toast(note || res.notice || (editing ? "Saved" : "Created"), res.queued ? "warn" : "");
        onSaved?.(res);
      } catch (e) {
        showErrors(e.errors || { _: e.message });
        btns.forEach((b) => (b.disabled = false));
      }
    } },
  ]);
}

// ───────── cells ─────────
function cell(spec, col, row) {
  const v = row[col];
  if (v == null || v === "") return "—";
  if (col === "status" || col === "level") return h("span", { class: `badge ${v}` }, String(v).replace(/_/g, " "));
  if (col.endsWith("_at") || ["start", "end", "date", "played_at", "send_at", "remind_at", "starts_at"].includes(col)) return fmtDate(v);
  if (col === "channel_id") return nameOfChannel(v);
  if (col === "role_id" || col === "ping_role_id" || col === "required_role_id") return nameOfRole(v);
  if (col === "ff") return row.ff ? h("button", { class: "btn small", onclick: () => showFusion(row.ff) }, "Stats") : "—";
  if (col === "shot") return row.shot ? h("button", { class: "btn small", onclick: async () => {
    try {
      const res = await g(`/matches/${row.id}/shots`);
      modal("Stat sheet", h("div", { class: "shot-gallery" }, res.images.map((im, n) => h("div", {},
        res.images.length > 1 ? h("p", { class: "page-sub" }, `Screenshot ${n + 1} of ${res.images.length}`) : null,
        h("img", { src: im.data_url, alt: `Stat sheet ${n + 1}`, class: "stat-sheet" })))),
        [{ label: "Close", onClick: (c) => c() }], { wide: true });
    } catch (e) { toast(e.message, "err"); }
  } }, row.shots > 1 ? `Screenshots (${row.shots})` : "Screenshot") : "—";
  if (typeof v === "boolean") return v ? "✓" : "✗";
  if (col === "user_id" || col === "author_id" || col.endsWith("_user_id")) return row[col.replace("_id", "_name")] || row.username || String(v);
  if (col === "logo" || col === "image") return h("a", { href: v, target: "_blank", rel: "noopener noreferrer" }, "view");
  if (Array.isArray(v)) return v.join(", ");
  const s = String(v);
  return s.length > 90 ? s.slice(0, 90) + "…" : s;
}
const headLabel = (spec, col) => (spec.fields.find((f) => f.name === col)?.label) || col.replace(/_/g, " ").replace(/\bid\b/, "ID").replace(/^./, (c) => c.toUpperCase());

// ───────── page ─────────
export async function renderResource(container, key, { embedded = false } = {}) {
  const spec = state.specs[key];
  let page = 1, q = "", status = "";
  const statusField = spec.fields.find((f) => f.name === "status" && f.type === "select");

  const head = embedded ? null : pageHead({ kicker: spec.group, title: plain(spec.label), sub: spec.help });
  const table = h("div", {});
  const searchBox = spec.search?.length ? h("input", { type: "search", placeholder: `Search ${plain(spec.label).toLowerCase()}…`, "aria-label": "Search", oninput: (e) => { clearTimeout(searchBox._t); searchBox._t = setTimeout(() => { q = e.target.value; page = 1; load(); }, 300); } }) : null;
  const statusSel = statusField ? h("select", { onchange: (e) => { status = e.target.value; page = 1; load(); } }, option("", "All statuses"), statusField.choices.map((c) => option(c, c.replace(/_/g, " ")))) : null;
  const newBtn = spec.create && can(spec.write) ? h("button", { class: "btn primary small", onclick: () => openForm(spec, null, load) }, "New") : null;
  const bar = h("div", { class: "card tight filters" }, searchBox && h("div", { class: "search" }, searchBox), statusSel, h("span", { class: "spacer" }), newBtn);
  clear(container).append(...[head, bar, table].filter(Boolean));

  async function runAction(row, a) {
    let body = {};
    if (a.params?.length) {
      const inputs = a.params.map((p) => fieldInput(p, undefined));
      const ok = await new Promise((resolve) => modal(a.label, h("div", {}, inputs.map((i) => i.wrap)), [
        { label: "Cancel", onClick: (c) => { c(); resolve(false); } },
        { label: a.label, cls: a.danger ? "danger" : "primary", onClick: (c) => { inputs.forEach((i) => { const v = i.get(); if (v !== undefined) body[i.f.name] = v; }); c(); resolve(true); } }]));
      if (!ok) return;
    } else if (a.confirm && !(await confirmDialog(a.label, "Are you sure?", { danger: !!a.danger, confirmLabel: a.label }))) return;
    try {
      const res = await g(`/r/${spec.key}/${row.id}/actions/${a.name}`, { method: "POST", body });
      toast(res.notice || `${a.label} ✓`, res.queued ? "warn" : "");
      load();
    } catch (e) { toast(e.message, "err"); }
  }

  async function load() {
    clear(table).append(spinner());
    try {
      const qs = new URLSearchParams({ page, per_page: 25, ...(q ? { q } : {}), ...(status ? { status } : {}) });
      const data = await g(`/r/${key}?${qs}`);
      clear(table);
      if (!data.items.length) { table.append(h("div", { class: "empty card" }, q || status ? "Nothing matches your filters." : "Nothing here yet.", can(spec.write) && spec.create ? " Use “New” to add the first one." : "")); return; }
      const showActions = (spec.update && can(spec.write)) || can(spec.delete) || spec.actions.length;
      table.append(
        h("div", { class: "table-wrap" }, h("table", {},
          h("thead", {}, h("tr", {}, spec.columns.map((c) => h("th", {}, headLabel(spec, c))), showActions ? h("th", {}, "") : null)),
          h("tbody", {}, data.items.map((row) => h("tr", {},
            spec.columns.map((c) => h("td", {}, cell(spec, c, row))),
            showActions ? h("td", {}, h("div", { class: "row end" },
              spec.actions.filter((a) => can(a.level || spec.write) && Object.entries(a.when || {}).every(([k, v]) => row[k] === v))
                .map((a) => h("button", { class: `btn small ${a.danger ? "danger" : ""}`, onclick: () => runAction(row, a) }, a.label)),
              spec.update && can(spec.write) ? h("button", { class: "btn small", onclick: () => openForm(spec, row, load) }, "Edit") : null,
              can(spec.delete) ? h("button", { class: "btn small danger", onclick: async () => {
                if (!(await confirmDialog("Delete", `Delete this ${spec.label.toLowerCase().replace(/s$/, "")}? This can't be undone.`, { confirmLabel: "Delete" }))) return;
                try { const r = await g(`/r/${key}/${row.id}`, { method: "DELETE" }); toast(r.notice || "Deleted", r.notice ? "warn" : ""); load(); } catch (e) { toast(e.message, "err"); }
              } }, "Delete") : null)) : null)))),
        ),
        h("div", { class: "pager" }, h("span", {}, `${data.total} total`),
          h("div", { class: "row" },
            h("button", { class: "btn small", disabled: page <= 1 || null, onclick: () => { page--; load(); } }, "← Prev"),
            h("span", {}, `Page ${page} of ${Math.max(1, Math.ceil(data.total / data.per_page))}`),
            h("button", { class: "btn small", disabled: page * data.per_page >= data.total || null, onclick: () => { page++; load(); } }, "Next →"))));
    } catch (e) { clear(table).append(errorBox(e)); }
  }
  await load();
}
