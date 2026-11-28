const KIND_LABELS = [
  ["skill", "skills"],
  ["prompt", "prompts"],
  ["memory", "memories"],
  ["lesson", "lessons"],
];

const state = {
  kind: "",
  selected: null,
  detail: null,
  editing: null,
  followLive: true,
  lastShown: null,
  jobId: null,
  catalog: [],
  enabled: [],
  scope: [],
  scanPaths: [],
  roots: {},
  spots: [],
  pickerPath: "",
  openStacks: new Set(),
  inboxItems: [],
  showApplied: false,
  pickerMode: "spot",
  bench: null,
  compare: null,
  pausedKind: null,
  pausedArm: null,
  tab: "review",
  lastJob: null,
};

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "content-type": "application/json" },
    ...opts,
  });
  const text = await res.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { detail: text };
  }
  if (!res.ok) {
    const msg = data.detail || data.error || res.statusText;
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return data;
}

function $(sel) {
  return document.querySelector(sel);
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function scoreClass(n) {
  return n < 60 ? "low" : "";
}

function scoredModels() {
  const enabled = new Set(state.enabled || []);
  return (state.catalog || []).filter((m) => enabled.has(m.id));
}

function applyModels(data) {
  if (!data) return;
  if (Array.isArray(data.catalog)) state.catalog = data.catalog;
  if (Array.isArray(data.enabled)) state.enabled = data.enabled;
  renderModelPicks();
}

const TABS = ["review", "bench", "compare"];

function tabFromHash() {
  const name = (location.hash || "").replace("#", "");
  return TABS.includes(name) ? name : "review";
}

function tabForJob(job) {
  if (!job) return "review";
  if (job.kind === "bench") return "bench";
  if (job.kind === "compare") return "compare";
  if (job.kind === "topics") return job.detail?.target === "compare" ? "compare" : "bench";
  return "review";
}

function setTab(name, { hash = true } = {}) {
  state.tab = TABS.includes(name) ? name : "review";
  const review = $("#pane-review");
  const bench = $("#bench");
  const compare = $("#compare");
  if (review) review.hidden = state.tab !== "review";
  if (bench) bench.hidden = state.tab !== "bench";
  if (compare) compare.hidden = state.tab !== "compare";
  const lede = $(".lede");
  if (lede) lede.hidden = state.tab !== "review";
  document.querySelectorAll("#tabs [data-tab]").forEach((btn) => {
    btn.classList.toggle("on", btn.dataset.tab === state.tab);
  });
  if (hash) {
    const next = `#${state.tab}`;
    if (location.hash !== next) history.replaceState(null, "", next);
  }
  if (state.lastJob) renderProgress(state.lastJob);
}

function applySettings(data) {
  applyModels(data);
  if (Array.isArray(data.scope)) state.scope = data.scope;
  else if (typeof data.scope === "string" && data.scope) state.scope = [data.scope];
  else if ("scope" in (data || {})) state.scope = [];
  if (Array.isArray(data.scan_paths)) state.scanPaths = data.scan_paths;
  if (Array.isArray(data.spots)) state.spots = data.spots;
  if (data.roots) state.roots = data.roots;
  if (data.bench) state.bench = { ...(state.bench || {}), ...data.bench };
  if (data.compare) state.compare = { ...(state.compare || {}), ...data.compare };
  renderScope();
  renderScanTip();
  if (data.bench) renderBench();
  if (data.compare) renderCompare();
}

function shortPath(path) {
  return String(path || "").replace(/^\/Users\/[^/]+/, "~");
}

const ALL_KINDS = KIND_LABELS.map(([id]) => id);

function pathsOverlap(a, b) {
  const na = shortPath(a);
  const nb = shortPath(b);
  return na === nb || na.startsWith(nb + "/") || nb.startsWith(na + "/");
}

function rootInScan(path) {
  const scopes = state.scope || [];
  if (!scopes.length) return true;
  return scopes.some((s) => pathsOverlap(path, s));
}

function kindNames(kinds) {
  return (kinds || []).map((k) => {
    const hit = KIND_LABELS.find(([id]) => id === k);
    return hit ? hit[1] : k;
  });
}

function scanTipPaths() {
  const spots = state.spots || [];
  if (spots.length) {
    return spots.map((s) => {
      const names = kindNames(s.kinds);
      return names.length
        ? `${shortPath(s.path)} · ${names.join(", ")}`
        : `${shortPath(s.path)} · off`;
    });
  }
  if (state.scanPaths && state.scanPaths.length) return state.scanPaths.map(shortPath);
  if ((state.scope || []).length) return state.scope.map(shortPath);
  const roots = state.roots || {};
  return [
    ...(roots.skills || []),
    ...(roots.prompts || []),
    ...(roots.memories || []),
    ...(roots.projects || []),
  ].map(shortPath);
}

function renderScanTip() {
  const tip = $("#scan-tip");
  if (!tip) return;
  const paths = scanTipPaths();
  const scoped = (state.scope || []).length > 0;
  const lines = paths.length ? paths.map(escapeHtml).join("<br />") : "no folders configured";
  tip.innerHTML = `<p class="tip-kicker">${scoped ? "limited scan" : "scan spots"}</p><p class="tip-paths">${lines}</p>`;
}

function renderSpots() {
  const body = $("#spots-body");
  if (!body) return;
  const spots = state.spots || [];
  if (!spots.length) {
    body.innerHTML = `<tr><td class="spots-empty" colspan="6">No folders yet. Add a folder to scan.</td></tr>`;
    return;
  }
  const scoped = (state.scope || []).length > 0;
  body.innerHTML = spots
    .map((spot, i) => {
      const kinds = new Set(spot.kinds || []);
      const live = !scoped || rootInScan(spot.path);
      const idle = !live || kinds.size === 0;
      const checks = KIND_LABELS.map(([id, label]) => {
        const on = kinds.has(id);
        return `<td class="kind">
          <label class="spot-check ${on ? "on" : ""}" title="${escapeHtml(label)}">
            <input type="checkbox" data-spot="${i}" data-kind="${id}" ${on ? "checked" : ""} />
          </label>
        </td>`;
      }).join("");
      return `<tr class="${idle ? "off" : ""}">
        <td class="spots-path" title="${escapeHtml(spot.path)}">${escapeHtml(shortPath(spot.path))}</td>
        ${checks}
        <td class="spots-drop">
          <button type="button" class="ghost x" data-forget="${i}" aria-label="Remove folder">×</button>
        </td>
      </tr>`;
    })
    .join("");
  body.querySelectorAll("[data-kind]").forEach((box) => {
    box.addEventListener("change", onSpotKindToggle);
  });
  body.querySelectorAll("[data-forget]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const next = (state.spots || []).filter((_, idx) => idx !== Number(btn.dataset.forget));
      setSpots(next, "folder removed — scan to refresh files");
    });
  });
}

function copySpots() {
  return (state.spots || []).map((s) => ({
    path: s.path,
    kinds: [...(s.kinds || [])],
  }));
}

async function onSpotKindToggle(ev) {
  const i = Number(ev.target.dataset.spot);
  const kind = ev.target.dataset.kind;
  const next = copySpots();
  const spot = next[i];
  if (!spot) return;
  const set = new Set(spot.kinds);
  if (ev.target.checked) set.add(kind);
  else set.delete(kind);
  spot.kinds = ALL_KINDS.filter((id) => set.has(id));
  await setSpots(next);
}

function sameSpot(a, b) {
  return shortPath(a) === shortPath(b);
}

async function addSpotPath(path) {
  if (!path) return;
  const spots = copySpots();
  if (spots.some((s) => sameSpot(s.path, path))) {
    setJobNote("that folder is already a scan spot");
    return;
  }
  spots.push({ path, kinds: [...ALL_KINDS] });
  await setSpots(spots, "folder added — scan to pick up files");
}

async function setSpots(spots, note) {
  try {
    const data = await api("/api/settings/spots", {
      method: "PUT",
      body: JSON.stringify({ spots }),
    });
    applySettings(data);
    setJobNote(note || "scan spots saved — scan to refresh files");
    await refreshStats();
    await refreshInbox();
  } catch (exc) {
    setJobNote(exc.message, true);
    renderSpots();
  }
}

function renderScope() {
  renderSpots();
  const empty = $("#scope-empty");
  const chips = $("#scope-chips");
  const clear = $("#scope-clear");
  if (!chips) return;
  const paths = state.scope || [];
  if (empty) empty.hidden = paths.length === 0;
  if (clear) clear.hidden = paths.length === 0;
  chips.innerHTML = paths
    .map(
      (p) => `<span class="chip on scope-chip" title="${escapeHtml(p)}">
        <span>${escapeHtml(shortPath(p))}</span>
        <button type="button" class="x" data-drop="${escapeHtml(p)}" aria-label="Remove folder">×</button>
      </span>`
    )
    .join("");
  chips.querySelectorAll("[data-drop]").forEach((btn) => {
    btn.addEventListener("click", () => {
      setScope(state.scope.filter((p) => p !== btn.dataset.drop));
    });
  });
}

async function setScope(paths) {
  try {
    const data = await api("/api/settings/scope", {
      method: "PUT",
      body: JSON.stringify({ paths }),
    });
    applySettings(data);
    const n = (data.scope || []).length;
    setJobNote(
      n
        ? `scoped to ${n} folder${n === 1 ? "" : "s"} — scan then audit to rescore`
        : "using the default scan roots"
    );
    await refreshStats();
    await refreshInbox();
  } catch (exc) {
    setJobNote(exc.message, true);
    renderScope();
  }
}

async function addScopePath(path) {
  if (!path) return;
  const next = [...(state.scope || [])];
  if (!next.includes(path)) next.push(path);
  await setScope(next);
}

function fmtNum(n, digits = 0) {
  if (n == null || Number.isNaN(n)) return "–";
  if (Math.abs(n) >= 1000 && digits === 0) return Math.round(n).toLocaleString();
  return Number(n).toLocaleString(undefined, { maximumFractionDigits: digits });
}

function fmtCell(cell) {
  if (!cell) return "–";
  const after = fmtNum(cell.after, cell.after != null && Math.abs(cell.after) < 10 ? 2 : 0);
  if (cell.pct == null || cell.before === cell.after) return after;
  const sign = cell.pct > 0 ? "+" : "";
  return `${after} (${sign}${Math.round(cell.pct)}%)`;
}

function cellClass(cell, lowerIsBetter = true) {
  if (!cell || cell.delta == null || cell.delta === 0) return "";
  const win = lowerIsBetter ? cell.delta < 0 : cell.delta > 0;
  return win ? "win" : "lose";
}

function whenLabel(run) {
  if (!run?.created_at) return "";
  const d = new Date(run.created_at);
  if (Number.isNaN(d.getTime())) return run.created_at.replace("T", " ").slice(0, 16);
  return d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

function statusPill(label, value, tip) {
  const text = value ? `${label} · ${value}` : label;
  return `<span class="tip-wrap"><span class="bench-pill">${escapeHtml(text)}</span><span class="tip" role="tooltip">${escapeHtml(tip)}</span></span>`;
}

function collectTopics(listId = "bench-topic-list") {
  return [...document.querySelectorAll(`#${listId} .bench-topic`)].map((el) => ({
    id: el.dataset.id || "",
    title: el.querySelector("[data-title]")?.value || "",
    prompt: el.querySelector("[data-prompt]")?.value || "",
  }));
}

function renderTopicList(topics, listId = "bench-topic-list") {
  const list = document.getElementById(listId);
  if (!list) return;
  list.innerHTML = (topics || [])
    .map(
      (t) => `<li class="bench-topic" data-id="${escapeHtml(t.id || "")}">
        <input data-title type="text" value="${escapeHtml(t.title || "")}" placeholder="Title" />
        <textarea data-prompt placeholder="The question Claude should answer">${escapeHtml(t.prompt || "")}</textarea>
        <button type="button" class="ghost bench-drop">Remove</button>
      </li>`
    )
    .join("");
  list.querySelectorAll(".bench-drop").forEach((btn) => {
    btn.addEventListener("click", () => btn.closest("li")?.remove());
  });
}

function renderBenchTable(data, root) {
  if (!root) return;
  const rows = data.rows || [];
  const baseline = data.baseline;
  const after = data.after;
  if (!baseline && !after) {
    root.innerHTML = "";
    return;
  }
  if (rows.length) {
    const cols = [
      ["duration_ms", "duration", "Median wall time in milliseconds"],
      ["input_tokens", "input", "Uncached input tokens"],
      ["output_tokens", "output", "Output tokens"],
      ["cache_read_input_tokens", "cache read", "Tokens read from the prompt cache"],
      ["cache_creation_input_tokens", "cache write", "Tokens written into the prompt cache"],
      ["num_turns", "turns", "Claude Code turns, including tools"],
      ["cost_usd", "cost", "Estimated US dollars"],
      ["word_count", "words", "Words in the final answer"],
    ];
    root.innerHTML = `<table class="bench-table">
      <thead><tr><th>question</th>${cols.map(([, l, tip]) => `<th title="${escapeHtml(tip)}">${l}</th>`).join("")}</tr></thead>
      <tbody>
        ${rows
          .map(
            (row) => `<tr>
              <td class="topic">${escapeHtml(row.title)}</td>
              ${cols
                .map(
                  ([key]) =>
                    `<td class="${key === "word_count" ? "" : cellClass(row[key])}">${key === "cost_usd" ? (row[key] ? fmtNum(row[key].after, 3) + (row[key].pct != null ? ` (${row[key].pct > 0 ? "+" : ""}${Math.round(row[key].pct)}%)` : "") : "–") : fmtCell(row[key])}</td>`
                )
                .join("")}
            </tr>`
          )
          .join("")}
      </tbody>
    </table>`;
    return;
  }
  const summary = (after || baseline)?.summary || {};
  const ids = Object.keys(summary);
  if (!ids.length) {
    root.innerHTML = "";
    return;
  }
  root.innerHTML = `<table class="bench-table">
    <thead><tr><th>question</th><th title="Median wall time">duration</th><th title="Uncached input tokens">input</th><th title="Output tokens">output</th><th title="Tokens read from the prompt cache">cache read</th><th title="Claude Code turns, including tools">turns</th><th title="Estimated US dollars">cost</th><th title="Words in the final answer">words</th></tr></thead>
    <tbody>
      ${ids
        .map((id) => {
          const row = summary[id];
          return `<tr>
            <td class="topic">${escapeHtml(row.title || id)}</td>
            <td>${fmtNum(row.duration_ms)}</td>
            <td>${fmtNum(row.input_tokens)}</td>
            <td>${fmtNum(row.output_tokens)}</td>
            <td>${fmtNum(row.cache_read_input_tokens)}</td>
            <td>${fmtNum(row.num_turns)}</td>
            <td>${fmtNum(row.cost_usd, 3)}</td>
            <td>${fmtNum(row.word_count)}</td>
          </tr>`;
        })
        .join("")}
    </tbody>
  </table>`;
}

function renderBench() {
  const data = state.bench;
  if (!data) return;
  const cwd = $("#bench-cwd-label");
  if (cwd) cwd.textContent = data.cwd ? `Project · ${shortPath(data.cwd)}` : "Project folder";
  const repeats = $("#bench-repeats");
  if (repeats && document.activeElement !== repeats) repeats.value = data.repeats || 3;
  const status = $("#bench-status");
  if (status) {
    const bits = [];
    if (data.baseline) {
      bits.push(
        statusPill(
          "Before",
          whenLabel(data.baseline),
          "First measurement, taken before you apply a batch."
        )
      );
    }
    if (data.after) {
      bits.push(
        statusPill("After", whenLabel(data.after), "Measurement taken after you applied a batch.")
      );
    } else if (data.baseline) {
      bits.push(statusPill("After", "not yet", "Apply a batch, then measure after apply."));
    }
    if (data.open) {
      bits.push(
        statusPill("Paused", data.open.arm === "after" ? "after apply" : "before apply", "Resume continues this measurement.")
      );
    }
    status.hidden = bits.length === 0;
    status.innerHTML = bits.join("");
  }
  if (!$("#bench-topic-list")?.querySelector(".bench-topic")) {
    renderTopicList(data.topics);
  }
  renderBenchTable(data, $("#bench-table"));
}

async function loadBench() {
  const data = await api("/api/bench");
  state.bench = data;
  const list = $("#bench-topic-list");
  const editing = list && list.contains(document.activeElement);
  if (!editing) renderTopicList(data.topics);
  renderBench();
}

async function saveBench(fields) {
  const data = await api("/api/bench", {
    method: "PUT",
    body: JSON.stringify(fields),
  });
  state.bench = data;
  if (fields.topics) renderTopicList(data.topics);
  renderBench();
  return data;
}

async function startBench(arm, resume = false) {
  setTab("bench");
  document.querySelectorAll("[data-job], .bench-run, .compare-run").forEach((b) => {
    b.disabled = true;
  });
  try {
    const data = await api("/api/jobs/bench", {
      method: "POST",
      body: JSON.stringify({ arm, resume }),
    });
    await pollJob(data.job_id);
    await loadBench();
  } catch (exc) {
    hideProgress();
    setJobNote(exc.message, true);
    document.querySelectorAll("[data-job], .bench-run, .compare-run").forEach((b) => {
      b.disabled = false;
    });
  }
}

async function startTopics() {
  const existing = collectTopics().filter((t) => t.prompt);
  if (
    existing.length &&
    !confirm(
      "Replace the current topics with ones generated from this machine's CLAUDE.md, skills, and memory?"
    )
  ) {
    return;
  }
  setTab("bench");
  const details = $("#bench-topics");
  if (details) details.open = true;
  document.querySelectorAll("[data-job], .bench-run, .compare-run").forEach((b) => {
    b.disabled = true;
  });
  try {
    const data = await api("/api/jobs/topics", { method: "POST", body: JSON.stringify({ target: "bench" }) });
    await pollJob(data.job_id);
    await loadBench();
  } catch (exc) {
    hideProgress();
    setJobNote(exc.message, true);
    document.querySelectorAll("[data-job], .bench-run, .compare-run").forEach((b) => {
      b.disabled = false;
    });
  }
}

function modelOptions(data) {
  const catalog = data.catalog || state.catalog || [];
  const ids = catalog.map((m) => m.id);
  const current = data.model || "";
  const extras = current && !ids.includes(current) ? [{ id: current, label: current }] : [];
  return [...catalog, ...extras];
}

function renderCompareModel(data) {
  const sel = $("#compare-model");
  if (!sel) return;
  const current = data.model || "";
  if (document.activeElement === sel) return;
  sel.innerHTML = modelOptions(data)
    .map(
      (m) =>
        `<option value="${escapeHtml(m.id)}" ${m.id === current ? "selected" : ""}>${escapeHtml(m.label || m.id)}</option>`
    )
    .join("");
}

function renderCompareRuns(data) {
  const list = $("#compare-run-list");
  if (!list) return;
  const runs = data.runs || [];
  const beforeId = data.baseline?.id;
  const afterId = data.after?.id;
  if (!runs.length) {
    list.innerHTML = `<li class="bench-hint">No runs yet. Add a note, then measure before.</li>`;
    return;
  }
  list.innerHTML = runs
    .map((run) => {
      const on = run.id === beforeId || run.id === afterId;
      const arm = run.arm === "after" ? "after" : "before";
      return `<li class="compare-run-item${on ? " on" : ""}" data-id="${escapeHtml(run.id)}" data-arm="${escapeHtml(run.arm || "")}" data-baseline="${escapeHtml(run.baseline_id || "")}">
        <span class="id">${escapeHtml(run.id)}</span>
        <span class="arm">${escapeHtml(arm)}</span>
        <span class="mod">${escapeHtml(run.model || "")}</span>
        <span class="note">${escapeHtml(run.description || "")}</span>
      </li>`;
    })
    .join("");
  list.querySelectorAll(".compare-run-item").forEach((el) => {
    el.addEventListener("click", () => selectCompareRun(el.dataset.id, el.dataset.arm, el.dataset.baseline));
  });
}

function renderCompare() {
  const data = state.compare;
  if (!data) return;
  const cwd = $("#compare-cwd-label");
  if (cwd) cwd.textContent = data.cwd ? `Project · ${shortPath(data.cwd)}` : "Project folder";
  const repeats = $("#compare-repeats");
  if (repeats && document.activeElement !== repeats) repeats.value = data.repeats || 3;
  renderCompareModel(data);
  const status = $("#compare-status");
  if (status) {
    const bits = [];
    if (data.baseline) {
      bits.push(
        statusPill(
          "Before",
          `${data.baseline.id}${data.baseline.description ? " · " + data.baseline.description : ""}`,
          "First measurement for this pair."
        )
      );
    }
    if (data.after) {
      bits.push(
        statusPill(
          "After",
          `${data.after.id}${data.after.description ? " · " + data.after.description : ""}`,
          "Second measurement, paired with the before run."
        )
      );
    } else if (data.baseline) {
      bits.push(statusPill("After", "not yet", "Change the files, then measure after."));
    }
    if (data.model) {
      bits.push(statusPill("Model", data.model, "Only this model is used for a new run."));
    }
    if (data.open) {
      bits.push(
        statusPill("Paused", `${data.open.id} · ${data.open.arm === "after" ? "after" : "before"}`, "Resume continues this run.")
      );
    }
    status.hidden = bits.length === 0;
    status.innerHTML = bits.join("");
  }
  const warning = $("#compare-warning");
  if (warning) {
    warning.hidden = !data.warning;
    warning.textContent = data.warning || "";
  }
  if (!$("#compare-topic-list")?.querySelector(".bench-topic")) {
    renderTopicList(data.topics, "compare-topic-list");
  }
  renderBenchTable(data, $("#compare-table"));
  renderCompareRuns(data);
}

async function loadCompare(pair = {}) {
  const params = new URLSearchParams();
  if (pair.before) params.set("before", pair.before);
  if (pair.after) params.set("after", pair.after);
  const q = params.toString();
  const data = await api(`/api/compare${q ? `?${q}` : ""}`);
  state.compare = data;
  const list = $("#compare-topic-list");
  const editing = list && list.contains(document.activeElement);
  if (!editing) renderTopicList(data.topics, "compare-topic-list");
  renderCompare();
}

async function saveCompare(fields) {
  const data = await api("/api/compare", {
    method: "PUT",
    body: JSON.stringify(fields),
  });
  state.compare = data;
  if (fields.topics) renderTopicList(data.topics, "compare-topic-list");
  renderCompare();
  return data;
}

async function selectCompareRun(id, arm, baselineId) {
  let before = state.compare?.baseline?.id;
  let after = state.compare?.after?.id;
  if (arm === "after") {
    after = id;
    before = baselineId || before;
  } else {
    before = id;
  }
  await loadCompare({ before, after });
}

function readCompareNote() {
  return ($("#compare-note")?.value || "").trim();
}

async function startCompare(arm, resume = false) {
  if (!resume) {
    const note = readCompareNote();
    if (!note) {
      setJobNote("add a note for this run", true);
      $("#compare-note")?.focus();
      return;
    }
  }
  setTab("compare");
  document.querySelectorAll("[data-job], .bench-run, .compare-run").forEach((b) => {
    b.disabled = true;
  });
  try {
    const model = $("#compare-model")?.value || state.compare?.model;
    const data = await api("/api/jobs/compare", {
      method: "POST",
      body: JSON.stringify({
        arm,
        resume,
        note: readCompareNote(),
        model,
      }),
    });
    await pollJob(data.job_id);
    await loadCompare();
  } catch (exc) {
    hideProgress();
    setJobNote(exc.message, true);
    document.querySelectorAll("[data-job], .bench-run, .compare-run").forEach((b) => {
      b.disabled = false;
    });
  }
}

async function startCompareTopics() {
  const existing = collectTopics("compare-topic-list").filter((t) => t.prompt);
  if (
    existing.length &&
    !confirm(
      "Replace the current topics with ones generated from this machine's CLAUDE.md, skills, and memory? Benchmark questions stay as they are."
    )
  ) {
    return;
  }
  setTab("compare");
  const details = $("#compare-topics");
  if (details) details.open = true;
  document.querySelectorAll("[data-job], .bench-run, .compare-run").forEach((b) => {
    b.disabled = true;
  });
  try {
    const data = await api("/api/jobs/topics", {
      method: "POST",
      body: JSON.stringify({ target: "compare" }),
    });
    await pollJob(data.job_id);
    await loadCompare();
  } catch (exc) {
    hideProgress();
    setJobNote(exc.message, true);
    document.querySelectorAll("[data-job], .bench-run, .compare-run").forEach((b) => {
      b.disabled = false;
    });
  }
}

async function openPicker(mode = "spot") {
  const picker = $("#picker");
  if (!picker) return;
  state.pickerMode = mode;
  const choose = $("#picker-choose");
  if (choose) {
    choose.textContent =
      mode === "bench-cwd" || mode === "compare-cwd"
        ? "Use this project folder"
        : mode === "scope"
          ? "Limit to this folder"
          : "Add this folder";
  }
  picker.hidden = false;
  const start =
    mode === "bench-cwd" && state.bench?.cwd
      ? state.bench.cwd
      : mode === "compare-cwd" && state.compare?.cwd
        ? state.compare.cwd
        : state.pickerPath || "";
  try {
    await loadPicker(start);
  } catch (exc) {
    setJobNote(exc.message, true);
  }
}

function closePicker() {
  const picker = $("#picker");
  if (picker) picker.hidden = true;
}

async function loadPicker(path) {
  const data = await api(path ? `/api/browse?path=${encodeURIComponent(path)}` : "/api/browse");
  state.pickerPath = data.path;
  const label = $("#picker-path");
  if (label) label.textContent = shortPath(data.path);
  const up = $("#picker-up");
  if (up) up.disabled = !data.parent;
  up && (up.dataset.parent = data.parent || "");
  const list = $("#picker-list");
  if (!list) return;
  list.innerHTML = "";
  for (const entry of data.entries || []) {
    const li = document.createElement("li");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = entry.name;
    btn.addEventListener("click", () => loadPicker(entry.path).catch((err) => setJobNote(err.message, true)));
    li.appendChild(btn);
    list.appendChild(li);
  }
}

function renderModelPicks() {
  const root = $("#model-picks");
  if (!root) return;
  root.innerHTML = (state.catalog || [])
    .map((m) => {
      const on = (state.enabled || []).includes(m.id);
      return `<label class="chip model-chip ${on ? "on" : ""}">
        <input type="checkbox" data-model="${escapeHtml(m.id)}" ${on ? "checked" : ""} />
        ${escapeHtml(m.label)}
      </label>`;
    })
    .join("");
  root.querySelectorAll("[data-model]").forEach((box) => {
    box.addEventListener("change", onModelToggle);
  });
}

async function onModelToggle() {
  const enabled = [...document.querySelectorAll("#model-picks [data-model]:checked")].map(
    (el) => el.dataset.model
  );
  if (!enabled.length) {
    setJobNote("leave at least one model on", true);
    renderModelPicks();
    return;
  }
  try {
    const data = await api("/api/settings/models", {
      method: "PUT",
      body: JSON.stringify({ enabled }),
    });
    applyModels(data);
    setJobNote("next files will score the ticked models");
    await refreshInbox();
    if (state.selected) await openArtifact(state.selected);
  } catch (exc) {
    setJobNote(exc.message, true);
    renderModelPicks();
  }
}

function worstLabel(scores) {
  let worst = null;
  let value = 101;
  for (const m of scoredModels()) {
    const pair = scores[m.id];
    if (!pair) continue;
    const min = Math.min(pair.efficiency ?? 100, pair.bug ?? 100);
    if (min < value) {
      value = min;
      worst = m.label;
    }
  }
  return worst && value < 80 ? `weakest on ${worst}` : "";
}

async function refreshStats() {
  const stats = await api("/api/stats");
  applySettings({
    ...stats.models,
    scope: stats.scope,
    roots: stats.roots,
    spots: stats.spots,
    scan_paths: stats.scan_paths,
  });
  const kinds = stats.artifacts || {};
  const fileCount = Object.values(kinds).reduce((n, v) => n + (v || 0), 0);
  const pack = stats.pack ? `rules ${stats.pack.id}` : "seed rules";
  $("#stats").innerHTML = `<strong>${stats.pending}</strong> to review · ${fileCount} files on this machine · ${pack}`;
  syncApplyAll(stats.reviewable ?? stats.pending);
}

function syncApplyAll(n) {
  const btn = $("#apply-all");
  if (!btn) return;
  const count = Number(n) || 0;
  btn.hidden = count < 1;
  btn.disabled = false;
  btn.textContent = count ? `Apply all · ${count}` : "Apply all";
}

function makeInboxCard(item, { onClick } = {}) {
  const btn = document.createElement("button");
  btn.type = "button";
  const pending = item.pending_count || 0;
  const applied = item.applied_count || 0;
  btn.className = "card" + (state.selected === item.artifact_id ? " on" : "") + (pending ? "" : " applied");
  const scores = item.scores || {};
  const lines = scoredModels()
    .map((m) => {
      const pair = scores[m.id] || {};
      const e = pair.efficiency ?? "–";
      const b = pair.bug ?? "–";
      const bad = (pair.efficiency ?? 100) < 60 || (pair.bug ?? 100) < 60;
      return `<span class="${bad ? "bad" : ""}">${m.label}  E ${e}  B ${b}</span>`;
    })
    .join("");
  const place = item.place ? `<div class="place">${escapeHtml(item.place)}</div>` : "";
  const meta = pending
    ? `${pending} to review${item.high_count ? ` · ${item.high_count} high` : ""}${worstLabel(scores) ? " · " + worstLabel(scores) : ""}`
    : applied
      ? `${applied} applied`
      : "";
  btn.innerHTML = `
      <div class="kicker">${item.kind}</div>
      <div class="name">${escapeHtml(item.name)}</div>
      ${place}
      <div class="scores">${lines}</div>
      <div class="meta">${meta}</div>
    `;
  btn.addEventListener("click", (ev) => {
    if (onClick) {
      ev.preventDefault();
      onClick();
      return;
    }
    state.followLive = false;
    syncFollowButton();
    openArtifact(item.artifact_id);
  });
  return btn;
}

function stackKey(item) {
  return item.name || item.path || "";
}

function isLiveItem(item) {
  return (item.pending_count || 0) > 0;
}

function visibleInboxItems() {
  const items = state.inboxItems || [];
  return state.showApplied ? items : items.filter(isLiveItem);
}

function sortStackItems(items) {
  return [...items].sort((a, b) => {
    const live = Number(isLiveItem(b)) - Number(isLiveItem(a));
    if (live) return live;
    return (b.pending_count || 0) - (a.pending_count || 0);
  });
}

function stackForSelected() {
  const art = state.detail?.artifact;
  if (!art) return null;
  const key = stackKey(art);
  const items = (state.inboxItems || []).filter((item) => stackKey(item) === key && isLiveItem(item));
  if (items.length < 2) return null;
  const pending = items.reduce((n, item) => n + (item.pending_count || 0), 0);
  if (!pending) return null;
  return { name: key, items, pending };
}

function groupInbox(items) {
  const groups = [];
  const index = new Map();
  for (const item of items) {
    const key = stackKey(item);
    if (!index.has(key)) {
      index.set(key, groups.length);
      groups.push({ name: key, items: [] });
    }
    groups[index.get(key)].items.push(item);
  }
  return groups;
}

async function refreshInbox() {
  const params = new URLSearchParams({ include_applied: "true" });
  if (state.kind) params.set("kind", state.kind);
  const data = await api(`/api/inbox?${params}`);
  state.inboxItems = data.items || [];
  const list = $("#inbox-list");
  const empty = $("#inbox-empty");
  list.innerHTML = "";
  const items = visibleInboxItems();
  if (!items.length) {
    empty.hidden = false;
    const hasCorpus = /\b([1-9]\d*) files on this machine\b/.test($("#stats").textContent);
    empty.textContent = hasCorpus
      ? state.showApplied
        ? "Nothing here. Scan, then run an audit."
        : "Nothing pending. Run an audit to score what's on disk."
      : "Nothing pending. Scan, then run an audit.";
    return;
  }
  empty.hidden = true;
  for (const group of groupInbox(items)) {
    const li = document.createElement("li");
    const ordered = sortStackItems(group.items);
    const [face, ...rest] = ordered;
    const stacked = rest.length > 0;
    li.className = "stack" + (stacked ? " has-more" : "") + (stacked && state.openStacks.has(group.name) ? " open" : "");
    const toggle = () => {
      const open = li.classList.toggle("open");
      if (open) state.openStacks.add(group.name);
      else state.openStacks.delete(group.name);
    };
    const selectFace = () => {
      if (state.selected === face.artifact_id) return;
      state.followLive = false;
      syncFollowButton();
      openArtifact(face.artifact_id);
    };
    const onFaceClick = () => {
      const open = state.openStacks.has(group.name);
      if (open && state.selected === face.artifact_id) {
        toggle();
        return;
      }
      if (!open) toggle();
      selectFace();
    };
    const faceBtn = stacked
      ? makeInboxCard(face, { onClick: onFaceClick })
      : makeInboxCard(face);
    faceBtn.classList.add("face");
    if (stacked) faceBtn.title = "Show this stack, or hide it if it is already open";
    li.appendChild(faceBtn);
    if (stacked) {
      const count = document.createElement("button");
      count.type = "button";
      count.className = "stack-count";
      count.textContent = String(ordered.length);
      count.title = "Show or hide the rest of this stack";
      count.addEventListener("click", (ev) => {
        ev.stopPropagation();
        const willOpen = !state.openStacks.has(group.name);
        toggle();
        if (willOpen) selectFace();
      });
      li.appendChild(count);
      const restBox = document.createElement("div");
      restBox.className = "stack-rest";
      for (const item of ordered) restBox.appendChild(makeInboxCard(item));
      li.appendChild(restBox);
    }
    list.appendChild(li);
  }
}

async function openArtifact(id) {
  state.selected = id;
  state.editing = null;
  state.detail = await api(`/api/artifacts/${id}`);
  await refreshInbox();
  renderReview();
}

function renderReview() {
  const root = $("#review");
  const detail = state.detail;
  if (!detail) {
    root.innerHTML = `<p class="empty-review">Pick something on the left. I'll show the scores, the why, and the suggested change.</p>`;
    return;
  }
  const art = detail.artifact;
  const pending = detail.findings.filter((f) => f.status === "pending" || f.status === "snoozed");
  const visibleFindings = detail.findings
    .filter((f) => state.showApplied || f.status !== "applied")
    .slice()
    .sort((a, b) => {
      const live = (s) => (s === "pending" || s === "snoozed" ? 0 : 1);
      return live(a.status) - live(b.status);
    });
  const models = scoredModels()
    .map((m) => {
      const pair = (detail.scores || {})[m.id] || {};
      return `<div class="model">
      <h3>${escapeHtml(m.label)}</h3>
      <div class="pair"><span>efficiency</span><span class="n ${scoreClass(pair.efficiency)}">${pair.efficiency ?? "–"}</span></div>
      <div class="pair"><span>bug</span><span class="n ${scoreClass(pair.bug)}">${pair.bug ?? "–"}</span></div>
    </div>`;
    })
    .join("");

  const findings = visibleFindings.map((f) => renderFinding(f)).join("");

  const stack = stackForSelected();
  const fileBtn = pending.length
    ? `<div class="tip-wrap">
         <button type="button" class="olive" data-bulk="file" aria-describedby="file-apply-tip">Apply all · ${pending.length}</button>
         <div class="tip" id="file-apply-tip" role="tooltip">Every pending suggestion on this file. You do not need to tick the boxes.</div>
       </div>`
    : "";
  const selectedBtn = pending.length
    ? `<button type="button" class="ghost" data-bulk="selected">Apply selected</button>
       <span class="meta" id="selected-count"></span>`
    : "";
  const stackBtn = stack
    ? `<button type="button" class="olive" data-bulk="stack">Apply whole stack · ${stack.pending} across ${stack.items.length} files</button>`
    : "";
  const rescoreBtn = `<div class="tip-wrap">
        <button type="button" class="ghost" data-rescore aria-describedby="rescore-tip">Re-score this file</button>
        <div class="tip" id="rescore-tip" role="tooltip">Score this file again for the current rule pack, even if it was already scored or skipped.</div>
      </div>`;
  const bulk = `<div class="bulk-bar">${rescoreBtn}${fileBtn}${selectedBtn}${stackBtn}</div>`;
  const headMeta = stack
    ? `${pending.length} on this file · ${stack.pending} across ${stack.items.length} ${escapeHtml(stack.name)} files`
    : `${pending.length} still need a decision`;

  root.innerHTML = `
    <div class="review-head">
      <div>
        <div class="kicker">${art.kind}${detail.judge_model ? " · " + escapeHtml(detail.judge_model) : ""}</div>
        <h2>${escapeHtml(art.name)}</h2>
        <div class="path">${escapeHtml(art.path)}</div>
      </div>
      <p class="meta">${headMeta}</p>
    </div>
    <div class="model-row">${models}</div>
    ${bulk}
    ${findings ||
      (detail.findings.length
        ? "<p class='empty'>No pending suggestions. Tick Show applied to see what you already wrote.</p>"
        : "<p class='empty'>No findings on the latest audit.</p>")}
  `;
  bindFindingActions(root);
  syncSelectedCount();
}

function renderDiff(diff) {
  if (!diff || !diff.length) return "<div class='diff'><div class='eq'>(no text change)</div></div>";
  return `<div class="diff">${diff
    .filter((h) => h.text)
    .map((h) => `<div class="${h.type}">${escapeHtml(h.text)}</div>`)
    .join("")}</div>`;
}

function renderFinding(f) {
  const enabled = new Set(state.enabled || []);
  const tagged = (f.models || []).filter((id) => !enabled.size || enabled.has(id));
  const models = tagged.join(", ") || "enabled models";
  const editing = state.editing === f.id;
  const done = !["pending", "snoozed"].includes(f.status);
  const source = f.source_url
    ? `<p class="source"><a href="${escapeHtml(f.source_url)}" target="_blank" rel="noreferrer">why this rule exists</a></p>`
    : "";
  const editor = editing
    ? `<textarea class="edit-box" data-edit="${f.id}">${escapeHtml(f.new_text)}</textarea>`
    : "";
  const actions = done
    ? f.status === "applied"
      ? `<button type="button" data-act="undo" data-id="${f.id}">Undo</button>
         <span class="meta">applied</span>`
      : `<span class="meta">${f.status}</span>`
    : `
      <button type="button" class="olive" data-act="apply" data-id="${f.id}">Apply this</button>
      <button type="button" data-act="edit" data-id="${f.id}">${editing ? "Hide edit" : "Edit first"}</button>
      <button type="button" class="ghost" data-act="skip" data-id="${f.id}">Skip</button>
      <button type="button" class="ghost" data-act="snooze" data-id="${f.id}">Ask later</button>
    `;
  return `<article class="finding ${done ? "done" : ""}" data-finding="${f.id}">
    ${done ? "" : `<label class="pick"><input type="checkbox" data-pick="${f.id}" /></label>`}
    <div class="badges">
      <span class="badge ${f.severity}">${f.severity}</span>
      <span class="badge ${f.axis}">${f.axis}</span>
      <span class="badge">${escapeHtml(models)}</span>
      <span class="badge">${escapeHtml(f.rule_id)}</span>
    </div>
    <h3>${escapeHtml(f.title)}</h3>
    <p class="why">${escapeHtml(f.why)}</p>
    ${source}
    ${renderDiff(f.diff)}
    ${editor}
    <div class="finding-actions">${actions}</div>
    <p class="err" hidden></p>
  </article>`;
}

function renderApplyFails(result) {
  const box = $("#apply-fails");
  if (!box) return;
  const failed = result?.failed || [];
  const stale = result?.stale || [];
  const rows = [
    ...failed.map((row) => ({ ...row, tone: "fail" })),
    ...stale.map((row) => ({ ...row, tone: "stale" })),
  ];
  if (!rows.length) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  box.hidden = false;
  box.innerHTML = rows
    .map((row) => {
      const name = escapeHtml(row.name || row.path || "file");
      const title = escapeHtml(row.title || "");
      const path = escapeHtml(row.path || "");
      const err = escapeHtml(
        row.tone === "stale"
          ? "another apply on this file already changed the quoted text"
          : row.error || "could not apply cleanly"
      );
      const id = escapeHtml(row.artifact_id || "");
      return `<li>
        <button type="button" class="apply-fail ${row.tone}" data-open-artifact="${id}">
          <strong>${name}</strong>
          ${title ? `<span class="apply-fail-title">${title}</span>` : ""}
          <span class="apply-fail-err">${err}</span>
          ${path ? `<span class="apply-fail-path">${path}</span>` : ""}
        </button>
      </li>`;
    })
    .join("");
  box.querySelectorAll("[data-open-artifact]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = btn.dataset.openArtifact;
      if (id) openArtifact(id);
    });
  });
}

function noteApplyResult(result, label = "") {
  const failed = result.failed || [];
  const stale = result.stale || [];
  const applied = (result.applied || []).length;
  renderApplyFails(result);
  if (failed.length) {
    setJobNote(
      `applied ${applied}${label ? " on " + label : ""}, ${failed.length} could not apply cleanly`,
      true
    );
    return;
  }
  if (stale.length) {
    setJobNote(
      `applied ${applied}${label ? " on " + label : ""}. ${stale.length} already covered by another apply on the same file`
    );
    return;
  }
  if (applied) setJobNote(`applied ${applied}${label ? " on " + label : ""}`);
}

function selectedFindingIds(root) {
  return [...root.querySelectorAll("[data-pick]:checked")].map((el) => el.dataset.pick);
}

function syncSelectedCount() {
  const el = $("#selected-count");
  if (!el) return;
  const n = document.querySelectorAll("[data-pick]:checked").length;
  el.textContent = n ? `${n} selected` : "";
}

function bindFindingActions(root) {
  root.querySelectorAll("[data-rescore]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!state.selected) return;
      const ok = window.confirm(
        "Re-score this file against the current rule pack?"
      );
      if (!ok) return;
      await startAudit({ artifact_ids: [state.selected] });
    });
  });
  root.querySelectorAll("[data-pick]").forEach((box) => {
    box.addEventListener("change", syncSelectedCount);
  });
  root.querySelectorAll("[data-bulk]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const mode = btn.dataset.bulk;
      const lock = () => root.querySelectorAll("[data-bulk]").forEach((b) => {
        b.disabled = true;
      });
      const unlock = () => root.querySelectorAll("[data-bulk]").forEach((b) => {
        b.disabled = false;
      });
      if (mode === "file") {
        const n = (state.detail?.findings || []).filter(
          (f) => f.status === "pending" || f.status === "snoozed"
        ).length;
        if (!n) return;
        const ok = window.confirm(
          `Apply ${n} suggestion${n === 1 ? "" : "s"} on this file? You do not need to tick the boxes.`
        );
        if (!ok) return;
        lock();
        try {
          setJobNote(n === 1 ? "applying 1 on this file…" : `applying ${n} on this file…`);
          const result = await api(`/api/artifacts/${state.selected}/apply`, {
            method: "POST",
            body: JSON.stringify({}),
          });
          noteApplyResult(result, "this file");
          if (state.selected) await openArtifact(state.selected);
          await refreshStats();
        } catch (exc) {
          setJobNote(exc.message, true);
          unlock();
        }
        return;
      }
      if (mode === "stack") {
        const stack = stackForSelected();
        if (!stack?.pending) return;
        const ok = window.confirm(
          `Apply ${stack.pending} suggestions across ${stack.items.length} ${stack.name} files on disk?`
        );
        if (!ok) return;
        lock();
        try {
          setJobNote(`applying ${stack.pending} across ${stack.items.length} files…`);
          const result = await api("/api/stacks/apply", {
            method: "POST",
            body: JSON.stringify({ name: stack.name, kind: state.kind || null }),
          });
          noteApplyResult(result, `stack ${stack.name}`);
          if (state.selected) await openArtifact(state.selected);
          await refreshStats();
        } catch (exc) {
          setJobNote(exc.message, true);
          unlock();
        }
        return;
      }
      const ids = selectedFindingIds(root);
      if (!ids.length) {
        setJobNote("tick the findings you want to apply first", true);
        return;
      }
      try {
        const result = await api(`/api/artifacts/${state.selected}/apply`, {
          method: "POST",
          body: JSON.stringify({ finding_ids: ids }),
        });
        noteApplyResult(result);
        await openArtifact(state.selected);
        await refreshStats();
        await refreshInbox();
      } catch (exc) {
        setJobNote(exc.message, true);
      }
    });
  });
  root.querySelectorAll("[data-act]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.dataset.id;
      const act = btn.dataset.act;
      const card = btn.closest(".finding");
      const err = card.querySelector(".err");
      err.hidden = true;
      try {
        if (act === "edit") {
          state.editing = state.editing === id ? null : id;
          renderReview();
          return;
        }
        if (act === "apply") {
          const box = card.querySelector("[data-edit]");
          const body = box ? { new_text: box.value } : {};
          await api(`/api/findings/${id}/apply`, { method: "POST", body: JSON.stringify(body) });
        } else if (act === "skip") {
          await api(`/api/findings/${id}/skip`, { method: "POST", body: JSON.stringify({ status: "skipped" }) });
        } else if (act === "snooze") {
          await api(`/api/findings/${id}/skip`, { method: "POST", body: JSON.stringify({ status: "snoozed" }) });
        } else if (act === "undo") {
          await api(`/api/findings/${id}/undo`, { method: "POST" });
        }
        await openArtifact(state.selected);
        await refreshStats();
      } catch (exc) {
        err.hidden = false;
        err.textContent = exc.message;
      }
    });
  });
}

function setControlVisibility(job) {
  const pause = $("#pause-job");
  const stop = $("#stop-job");
  const resume = $("#resume-job");
  const running = job && job.status === "running";
  const paused = job && job.status === "paused";
  if (pause) pause.hidden = !running || job.kind === "topics";
  if (stop) stop.hidden = !running;
  if (resume) resume.hidden = !paused;
}

function setJobNote(text, isError = false) {
  const el = $("#job-note");
  if (!text) {
    el.hidden = true;
    el.textContent = "";
    return;
  }
  el.hidden = false;
  el.textContent = text;
  el.style.color = isError ? "var(--rust)" : "var(--muted)";
}

function formatDuration(seconds) {
  if (seconds == null || Number.isNaN(seconds)) return "";
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  const rm = m % 60;
  return rm ? `${h}h ${rm}m` : `${h}h`;
}

function setProgressBar(pct, mode) {
  const track = $("#progress-track");
  const fill = $("#progress-fill");
  if (!track || !fill) return;
  track.classList.remove("is-busy", "is-paused", "is-done");
  if (mode) track.classList.add(mode);
  const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
  fill.style.width = `${clamped}%`;
  fill.style.minWidth = clamped > 0 && mode !== "is-busy" ? "16px" : "0";
}

function renderKindTable(d) {
  const box = $("#progress-kinds");
  if (!box) return;
  const totals = d.kind_totals || {};
  const remaining = d.remaining_kinds || {};
  const ids = KIND_LABELS.filter(([id]) => (totals[id] || remaining[id] || 0) > 0);
  if (!ids.length) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  const sessionDone = d.session_done ?? d.done ?? 0;
  const elapsed = d.elapsed_s || 0;
  const rate =
    typeof d.rate === "number" && d.rate > 0
      ? d.rate
      : sessionDone && elapsed > 0
        ? sessionDone / elapsed
        : 0;
  box.hidden = false;
  box.innerHTML = ids
    .map(([id, label]) => {
      const z = totals[id] || remaining[id] || 0;
      const left = remaining[id] || 0;
      const n = totals[id] != null ? Math.max(0, z - left) : null;
      const pct = n == null || !z ? 0 : (n / z) * 100;
      const frac = n == null ? `<span class="z">${left} left</span>` : `${n}<span class="z">/${z}</span>`;
      let eta = "";
      if (n != null && !left) eta = "done";
      else if (rate && left && sessionDone >= 3) eta = `~${formatDuration(left / rate)}`;
      else if (left) eta = `${left} left`;
      return `<div class="kind-row">
        <span class="kind-name">${label}</span>
        <span class="kind-frac">${frac}</span>
        <span class="kind-bar"><i style="width:${pct}%"></i></span>
        <span class="kind-eta">${eta}</span>
      </div>`;
    })
    .join("");
}

function hideProgress() {
  const el = $("#progress");
  el.hidden = true;
  setProgressBar(0);
  $("#progress-label").textContent = "";
  const title = $("#progress-title");
  const eta = $("#progress-eta");
  if (title) title.textContent = "";
  if (eta) eta.textContent = "";
  const kinds = $("#progress-kinds");
  if (kinds) {
    kinds.hidden = true;
    kinds.innerHTML = "";
  }
  const follow = $("#follow-latest");
  if (follow) follow.hidden = true;
  setControlVisibility(null);
}

function syncFollowButton() {
  const btn = $("#follow-latest");
  if (!btn) return;
  btn.classList.toggle("on", state.followLive);
  btn.textContent = state.followLive ? "Following latest" : "Follow latest";
}

function progressNowLine(d) {
  if (d.halt_requested === "pause") return "Pausing after this run.";
  if (d.halt_requested === "stop") return "Stopping after this run.";
  if (d.current) return d.arm ? `${d.arm}: ${d.current}` : `Now scoring ${d.current}`;
  const last = d.last;
  if (last?.name && last.error) return `Failed ${last.name}`;
  if (last?.name) {
    const n = last.finding_count ?? 0;
    return n ? `Just scored ${last.name} · ${n} new` : `Just scored ${last.name}`;
  }
  return "";
}

function renderProgress(job) {
  const el = $("#progress");
  const title = $("#progress-title");
  const etaEl = $("#progress-eta");
  const label = $("#progress-label");
  const follow = $("#follow-latest");
  const d = job.detail || {};
  state.lastJob = job;
  state.jobId = job.id;
  if (job.status === "paused") {
    state.pausedKind = job.kind;
    state.pausedArm = d.arm || null;
  }
  if (state.tab !== tabForJob(job)) {
    if (el) el.hidden = true;
    setControlVisibility(null);
    if (follow) follow.hidden = true;
    return;
  }
  setControlVisibility(job);

  const paintCounted = (mode) => {
    const total = d.total ?? 0;
    const done = d.done ?? 0;
    const pct = total ? Math.min(100, (done / total) * 100) : 0;
    setProgressBar(pct, mode);
    const worker = d.worker_model ? ` · ${d.worker_model}` : "";
    const compareJob = job.kind === "compare" || (job.kind === "topics" && d.target === "compare");
    const arm = compareJob
      ? d.arm === "after"
        ? " after"
        : d.arm === "baseline"
          ? " before"
          : d.arm
            ? ` ${d.arm}`
            : ""
      : d.arm === "after"
        ? " after apply"
        : d.arm === "baseline"
          ? " before apply"
          : d.arm
            ? ` ${d.arm}`
            : "";
    if (job.kind === "bench" || job.kind === "compare") {
      const noun = job.kind === "compare" ? "Compare" : "Benchmark";
      title.textContent = total
        ? `${mode === "is-paused" ? "Paused" : mode === "is-done" ? "Finished" : noun} ${done} of ${total}${arm}`
        : `Starting ${job.kind === "compare" ? "compare" : "benchmark"}${arm}`;
      const kinds = $("#progress-kinds");
      if (kinds) {
        kinds.hidden = true;
        kinds.innerHTML = "";
      }
      etaEl.textContent = mode === "is-paused" ? "resume continues from the next run" : "";
    } else {
      title.textContent = total
        ? `${mode === "is-paused" ? "Paused" : mode === "is-done" ? "Scored" : "Scoring"} ${done} of ${total}${worker}`
        : `Starting audit${worker}`;
      const bits = [];
      if (d.finding_count) bits.push(`${d.finding_count} findings so far`);
      if (d.error_count) bits.push(`${d.error_count} errors`);
      if (mode === "is-paused") bits.push("resume keeps these totals and scores the next file");
      else if (d.eta_s != null && mode !== "is-done") bits.push(`about ${formatDuration(d.eta_s)} left`);
      etaEl.textContent = bits.join(" · ");
      renderKindTable(d);
    }
    label.textContent = progressNowLine(d);
  };

  if (job.status === "paused") {
    el.hidden = false;
    if (follow) follow.hidden = true;
    paintCounted("is-paused");
    setJobNote("");
    return;
  }
  if (job.status !== "running") {
    if (follow) follow.hidden = true;
    if (job.status === "ok" && d.total) {
      el.hidden = false;
      paintCounted("is-done");
    } else {
      hideProgress();
    }
    return;
  }
  el.hidden = false;
  if (follow && job.kind === "audit") {
    follow.hidden = false;
    syncFollowButton();
  } else if (follow) {
    follow.hidden = true;
  }
  if (job.kind === "bench" || job.kind === "compare") {
    paintCounted(d.total ? "" : "is-busy");
    setJobNote("");
    return;
  }
  if (job.kind !== "audit") {
    title.textContent =
      job.kind === "scan"
        ? "Scanning this machine"
        : job.kind === "ingest"
          ? "Refreshing rules"
          : job.kind === "topics"
            ? d.current || "Generating topics"
            : "Working";
    etaEl.textContent = "";
    setProgressBar(35, "is-busy");
    const kinds = $("#progress-kinds");
    if (kinds) {
      kinds.hidden = true;
      kinds.innerHTML = "";
    }
    label.textContent = "";
    setJobNote("");
    return;
  }
  paintCounted(d.total ? "" : "is-busy");
  setJobNote("");
}

async function showLatestResult(job) {
  if (job.kind !== "audit") return;
  const last = job.detail?.last;
  if (!last?.artifact_id || last.artifact_id === state.lastShown) return;
  if (last.error) {
    state.lastShown = last.artifact_id;
    await refreshStats();
    await refreshInbox();
    return;
  }
  if (!state.followLive || state.editing) {
    await refreshStats();
    await refreshInbox();
    state.lastShown = last.artifact_id;
    return;
  }
  try {
    await refreshStats();
    await refreshInbox();
    await openArtifact(last.artifact_id);
    state.lastShown = last.artifact_id;
  } catch (exc) {
    setJobNote(exc.message, true);
  }
}

async function reloadAfterJob(job) {
  if (job.kind === "compare" || (job.kind === "topics" && job.detail?.target === "compare")) {
    await loadCompare();
  } else if (job.kind === "bench" || job.kind === "topics") {
    await loadBench();
  }
}

async function pollJob(jobId) {
  const buttons = document.querySelectorAll("[data-job], .bench-run, .compare-run, [data-rescore]");
  buttons.forEach((b) => {
    b.disabled = true;
  });
  state.followLive = true;
  state.lastShown = null;
  state.jobId = jobId;
  syncFollowButton();
  try {
    while (true) {
      const job = await api(`/api/jobs/${jobId}`);
      renderProgress(job);
      if (job.status === "running") {
        await showLatestResult(job);
        await new Promise((r) => setTimeout(r, 1500));
        continue;
      }
      if (job.status === "paused") {
        await showLatestResult(job);
        await refreshStats();
        await refreshInbox();
        if (job.kind === "bench" || job.kind === "topics" || job.kind === "compare") await reloadAfterJob(job);
        return;
      }
      if (job.status === "error" || job.detail?.error) {
        hideProgress();
        setJobNote(job.detail?.error || "job failed", true);
        if (job.kind === "bench" || job.kind === "topics" || job.kind === "compare") await reloadAfterJob(job);
        return;
      }
      const extra =
        job.kind === "audit"
          ? ` ${job.detail.audited ?? 0} scored` +
            (job.detail.error_count ? `, ${job.detail.error_count} errors` : "") +
            (job.detail.finding_count ? `, ${job.detail.finding_count} findings` : "")
          : job.kind === "scan"
            ? ` found ${job.detail.count ?? 0}`
            : job.kind === "ingest"
              ? ` pack ${job.detail.pack_id}`
              : job.kind === "bench" || job.kind === "compare"
                ? ` ${job.detail.run_id || job.detail.arm || ""} ${job.detail.done ?? 0}/${job.detail.total ?? 0}`
                : job.kind === "topics"
                  ? job.detail?.used_defaults
                    ? ` ${job.detail.reason || "kept starter topics"}`
                    : ` ${job.detail.topics?.length ?? 0} topics from ${job.detail.source || "local files"}`
                  : "";
      setJobNote(`${job.kind} done.${extra}`);
      await refreshStats();
      await refreshInbox();
      await showLatestResult(job);
      if (job.kind === "bench" || job.kind === "topics" || job.kind === "compare") await reloadAfterJob(job);
      return;
    }
  } finally {
    buttons.forEach((b) => {
      b.disabled = false;
    });
  }
}

async function startJob(kind) {
  if (kind === "audit") {
    await startAudit();
    return;
  }
  try {
    renderApplyFails({});
    const data = await api(`/api/jobs/${kind}`, { method: "POST" });
    await pollJob(data.job_id);
  } catch (exc) {
    hideProgress();
    setJobNote(exc.message, true);
    document.querySelectorAll("[data-job], .bench-run, .compare-run, [data-rescore]").forEach((b) => {
      b.disabled = false;
    });
  }
}

async function startAudit(opts = {}) {
  setTab("review");
  try {
    renderApplyFails({});
    const body = {};
    if (opts.force) body.force = true;
    if (opts.resume) body.resume = true;
    if (opts.artifact_ids) body.artifact_ids = opts.artifact_ids;
    const data = await api("/api/jobs/audit", {
      method: "POST",
      body: JSON.stringify(body),
    });
    await pollJob(data.job_id);
  } catch (exc) {
    hideProgress();
    setJobNote(exc.message, true);
    document.querySelectorAll("[data-job], .bench-run, .compare-run, [data-rescore]").forEach((b) => {
      b.disabled = false;
    });
  }
}

async function resumeRunningJob() {
  const running = await api("/api/jobs?status=running");
  const live = (running.items || [])[0];
  if (live) {
    if (live.kind === "bench" || live.kind === "compare" || live.kind === "topics") {
      setTab(tabForJob(live));
    }
    await pollJob(live.id);
    return;
  }
  const paused = await api("/api/jobs?status=paused");
  const held = (paused.items || []).find(
    (j) => j.kind === "audit" || j.kind === "bench" || j.kind === "compare"
  );
  if (held) {
    if (held.kind === "bench" || held.kind === "compare") setTab(tabForJob(held));
    state.pausedKind = held.kind;
    state.pausedArm = held.detail?.arm || null;
    renderProgress(held);
  }
}

function bindChrome() {
  document.addEventListener("click", (e) => {
    const wrap = e.target.closest(".tip-wrap");
    if (!wrap) return;
    const active = wrap.querySelector(":focus");
    if (active && typeof active.blur === "function") active.blur();
  });
  document.querySelectorAll("#tabs [data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => setTab(btn.dataset.tab));
  });
  window.addEventListener("hashchange", () => setTab(tabFromHash(), { hash: false }));
  setTab(tabFromHash(), { hash: false });
  document.querySelectorAll("[data-job]").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      if (btn.dataset.job === "audit") startAudit({ force: ev.shiftKey });
      else startJob(btn.dataset.job);
    });
  });
  document.querySelectorAll("#filters [data-kind]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.kind = btn.dataset.kind;
      document.querySelectorAll("#filters [data-kind]").forEach((b) => b.classList.toggle("on", b === btn));
      refreshInbox();
    });
  });
  const applyAll = $("#apply-all");
  if (applyAll) {
    applyAll.addEventListener("click", async () => {
      const n = Number(String(applyAll.textContent).replace(/\D/g, "")) || 0;
      if (!n) return;
      const ok = window.confirm(
        `Apply ${n} suggestion${n === 1 ? "" : "s"} across every file still in Needs a look? Skills, prompts, memories, and lessons. This writes the files.`
      );
      if (!ok) return;
      applyAll.disabled = true;
      try {
        setJobNote(n === 1 ? "applying 1 across the inbox…" : `applying ${n} across the inbox…`);
        const result = await api("/api/inbox/apply", { method: "POST", body: JSON.stringify({}) });
        noteApplyResult(result, "every file");
        if (state.selected) await openArtifact(state.selected);
        else await refreshInbox();
        await refreshStats();
      } catch (exc) {
        setJobNote(exc.message, true);
        applyAll.disabled = false;
      }
    });
  }
  const showApplied = $("#show-applied");
  if (showApplied) {
    showApplied.checked = state.showApplied;
    showApplied.addEventListener("change", () => {
      state.showApplied = showApplied.checked;
      refreshInbox();
      if (state.detail) renderReview();
    });
  }
  const follow = $("#follow-latest");
  if (follow) {
    const wrap = follow.closest(".tip-wrap");
    follow.addEventListener("click", () => {
      state.followLive = !state.followLive;
      if (state.followLive) state.lastShown = null;
      syncFollowButton();
      follow.blur();
      if (wrap) wrap.classList.add("tip-off");
    });
    if (wrap) {
      wrap.addEventListener("mouseleave", () => wrap.classList.remove("tip-off"));
    }
  }
  const pause = $("#pause-job");
  if (pause) {
    pause.addEventListener("click", async () => {
      if (!state.jobId) return;
      try {
        await api(`/api/jobs/${state.jobId}/pause`, { method: "POST" });
        setJobNote("pausing after this run");
      } catch (exc) {
        setJobNote(exc.message, true);
      }
    });
  }
  const stop = $("#stop-job");
  if (stop) {
    stop.addEventListener("click", async () => {
      if (!state.jobId) return;
      try {
        await api(`/api/jobs/${state.jobId}/stop`, { method: "POST" });
        setJobNote("stopping");
      } catch (exc) {
        setJobNote(exc.message, true);
      }
    });
  }
  const resume = $("#resume-job");
  if (resume) {
    resume.addEventListener("click", () => {
      if (state.pausedKind === "bench") startBench(state.pausedArm || "baseline", true);
      else if (state.pausedKind === "compare") startCompare(state.pausedArm || "baseline", true);
      else startAudit({ resume: true });
    });
  }
  const spotAdd = $("#spot-add");
  if (spotAdd) spotAdd.addEventListener("click", () => openPicker("spot"));
  const browse = $("#scope-browse");
  if (browse) browse.addEventListener("click", () => openPicker("scope"));
  const benchCwd = $("#bench-cwd");
  if (benchCwd) benchCwd.addEventListener("click", () => openPicker("bench-cwd"));
  const benchBaseline = $("#bench-baseline");
  if (benchBaseline) benchBaseline.addEventListener("click", () => startBench("baseline"));
  const benchAfter = $("#bench-after");
  if (benchAfter) benchAfter.addEventListener("click", () => startBench("after"));
  const benchAdd = $("#bench-add-topic");
  if (benchAdd) {
    benchAdd.addEventListener("click", () => {
      const topics = collectTopics();
      topics.push({ id: "", title: "", prompt: "" });
      renderTopicList(topics);
    });
  }
  const benchGenerate = $("#bench-generate");
  if (benchGenerate) benchGenerate.addEventListener("click", () => startTopics());
  const benchSave = $("#bench-save-topics");
  if (benchSave) {
    benchSave.addEventListener("click", async () => {
      try {
        const repeats = Number($("#bench-repeats")?.value || 3);
        await saveBench({ topics: collectTopics(), repeats });
        setJobNote("topics saved");
      } catch (exc) {
        setJobNote(exc.message, true);
      }
    });
  }
  const clear = $("#scope-clear");
  if (clear) clear.addEventListener("click", () => setScope([]));
  const pickerClose = $("#picker-close");
  if (pickerClose) pickerClose.addEventListener("click", closePicker);
  const pickerUp = $("#picker-up");
  if (pickerUp) {
    pickerUp.addEventListener("click", () => {
      if (pickerUp.dataset.parent) loadPicker(pickerUp.dataset.parent).catch((err) => setJobNote(err.message, true));
    });
  }
  const pickerChoose = $("#picker-choose");
  if (pickerChoose) {
    pickerChoose.addEventListener("click", async () => {
      closePicker();
      if (state.pickerMode === "bench-cwd") {
        try {
          await saveBench({ cwd: state.pickerPath });
          setJobNote("bench folder set");
        } catch (exc) {
          setJobNote(exc.message, true);
        }
        return;
      }
      if (state.pickerMode === "scope") {
        await addScopePath(state.pickerPath);
        return;
      }
      await addSpotPath(state.pickerPath);
    });
  }
  const pickerNative = $("#picker-native");
  if (pickerNative) {
    pickerNative.addEventListener("click", async () => {
      try {
        const data = await api("/api/browse/native", { method: "POST" });
        if (data.path) {
          closePicker();
          if (state.pickerMode === "bench-cwd") {
            await saveBench({ cwd: data.path });
            setJobNote("bench folder set");
            return;
          }
          if (state.pickerMode === "scope") {
            await addScopePath(data.path);
            return;
          }
          await addSpotPath(data.path);
        }
      } catch (exc) {
        setJobNote(exc.message === "folder picker cancelled" ? "" : exc.message, true);
      }
    });
  }
}

bindChrome();
api("/api/settings")
  .then((data) => {
    applySettings(data);
    return Promise.all([refreshStats(), refreshInbox(), loadBench(), resumeRunningJob()]);
  })
  .catch((err) => setJobNote(err.message, true));
