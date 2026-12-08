const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

const state = {
  config: null,
  overview: null,
  slots: [],
  skills: [],
  view: "dashboard",
  videosLoaded: false,
};

const VIEW_META = {
  dashboard: ["Dashboard", "KONTROL KONTEN"],
  calendar: ["Kalender", "RENCANA TAYANG"],
  videos: ["Video", "PERPUSTAKAAN CHANNEL"],
  skills: ["Skill pack", "PLAYBOOK & LINTER"],
  studio: ["Studio", "VIDEO → PROMPT → VIDEO"],
  agent: ["Agent", "ASISTEN KONTEN"],
  settings: ["Pengaturan", "KONEKSI & KONFIGURASI"],
};

const LLM_PROVIDERS = {
  openrouter: {
    label: "OpenRouter",
    base_url: "https://openrouter.ai/api/v1",
    model: "openai/gpt-4o-mini",
    placeholder: "sk-or-v1-…",
    key_url: "https://openrouter.ai/keys",
    key_label: "Buat key OpenRouter",
  },
  groq: {
    label: "Groq",
    base_url: "https://api.groq.com/openai/v1",
    model: "llama-3.3-70b-versatile",
    placeholder: "gsk_…",
    key_url: "https://console.groq.com/keys",
    key_label: "Buat key Groq",
  },
  openai: {
    label: "OpenAI",
    base_url: "https://api.openai.com/v1",
    model: "gpt-4o-mini",
    placeholder: "sk-…",
    key_url: "https://platform.openai.com/api-keys",
    key_label: "Buat key OpenAI",
  },
  ollama: {
    label: "Ollama",
    base_url: "http://localhost:11434/v1",
    model: "llama3.1",
    key: "ollama",
    placeholder: "tidak perlu key",
    no_key: true,
    key_url: "https://ollama.com/download",
    key_label: "",
  },
};

const STATUS_ORDER = [
  ["planned", "Planned", "blue"],
  ["drafted", "Drafted", "amber"],
  ["scheduled", "Scheduled", "blue"],
  ["published", "Published", "green"],
  ["failed", "Failed", "red"],
];

const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char],
  );

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const text = await response.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!response.ok) {
    const detail = data && data.detail ? data.detail : `HTTP ${response.status}`;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data;
}

function toast(message, kind = "ok") {
  const node = document.createElement("div");
  node.className = `toast ${kind}`;
  node.textContent = message;
  $("#toast-stack").appendChild(node);
  setTimeout(() => node.remove(), 4200);
}

function fmtDate(iso, opts = {}) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return esc(iso);
  return date.toLocaleString("id-ID", {
    timeZone: state.config?.timezone || undefined,
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    ...opts,
  });
}

function dayParts(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return { d: "?", m: "?" };
  const timeZone = state.config?.timezone || undefined;
  return {
    d: date.toLocaleDateString("id-ID", { timeZone, day: "2-digit" }),
    m: date.toLocaleDateString("id-ID", { timeZone, month: "short" }),
  };
}

function chip(status) {
  return `<span class="chip ${esc(status)}">${esc(status)}</span>`;
}

function setBusy(button, busy, label) {
  if (!button) return;
  if (busy) {
    button.dataset.label = button.innerHTML;
    button.disabled = true;
    button.innerHTML = `<span class="typing"><i></i><i></i><i></i></span>`;
  } else {
    button.disabled = false;
    button.innerHTML = label || button.dataset.label || button.innerHTML;
  }
}

/* ---------------- navigation ---------------- */
function go(view) {
  if (!VIEW_META[view]) view = "dashboard";
  state.view = view;
  $$(".view").forEach((node) => node.classList.add("hidden"));
  $(`#view-${view}`).classList.remove("hidden");
  $$(".nav-item").forEach((node) => node.classList.toggle("active", node.dataset.go === view));
  const [title, eyebrow] = VIEW_META[view];
  $("#page-title").textContent = title;
  $("#page-eyebrow").textContent = eyebrow;
  if (location.hash.slice(1) !== view) history.replaceState(null, "", `#${view}`);
  if (view === "videos" && !state.videosLoaded) loadVideos();
  if (view === "calendar") loadSlots();
  if (view === "settings") loadSettings().catch((error) => toast(error.message, "error"));
  window.scrollTo({ top: 0, behavior: "smooth" });
}

/* ---------------- config ---------------- */
async function loadConfig() {
  state.config = await api("/api/config");
  const config = state.config;
  $("#pill-timezone").textContent = config.timezone;
  $("#agent-model").textContent = config.llm_configured
    ? config.llm_verified
      ? config.llm_model
      : `${config.llm_model} (belum dites)`
    : "LLM belum diset";
  $("#llm-dot").className = `dot ${
    config.llm_configured ? (config.llm_verified ? "ok" : "warn") : "off"
  }`;
  $("#llm-label").textContent = config.llm_configured
    ? config.llm_verified
      ? `LLM · ${config.llm_model}`
      : "LLM · belum dites"
    : "LLM belum diset";
  const ytLogin = $("#yt-login");
  if (ytLogin) {
    const label = $("#yt-login-label");
    const avatar = $("#yt-login-avatar");
    const channel = config.channel;
    ytLogin.classList.toggle("connected", config.accounts.length > 0);
    if (config.accounts.length) {
      label.textContent = channel?.title || config.accounts[0];
      if (channel?.thumbnail) {
        avatar.src = channel.thumbnail;
        avatar.classList.remove("hidden");
      }
    } else {
      label.textContent = "Login dengan YouTube";
      avatar.classList.add("hidden");
      avatar.removeAttribute("src");
    }
  }

  $("#yt-dot").className = `dot ${config.accounts.length ? "ok" : "off"}`;
  $("#yt-label").textContent = config.accounts.length
    ? `YouTube · ${config.accounts.join(", ")}`
    : "YouTube belum terhubung";
  $("#foot-meta").textContent = `${config.skills.length} skill · ${config.voice_configured ? "voice siap" : "voice belum ada"}`;

  renderSetup();

  const select = $("#account-select");
  select.innerHTML = "";
  const accounts = config.accounts.length ? config.accounts : ["default"];
  accounts.forEach((account) => {
    const option = document.createElement("option");
    option.value = account;
    option.textContent = account;
    select.appendChild(option);
  });
}

/* ---------------- dashboard ---------------- */
function renderStats() {
  const overview = state.overview;
  if (!overview) return;
  const counts = overview.counts || {};
  const cards = [
    { label: "Total slot", value: overview.total, sub: "di kalender", cls: "" },
    ...STATUS_ORDER.map(([key, label, cls]) => ({
      label,
      value: counts[key] || 0,
      sub: key === "failed" ? "perlu retry" : "slot",
      cls,
    })),
  ];
  $("#stats").innerHTML = cards
    .map(
      (card) => `
      <div class="stat ${card.cls}">
        <div class="stat-label">${esc(card.label)}</div>
        <div class="stat-value">${esc(card.value)}</div>
        <div class="stat-sub">${esc(card.sub)}</div>
      </div>`,
    )
    .join("");
}

function renderUpcoming() {
  const upcoming = state.overview?.upcoming || [];
  const target = $("#upcoming");
  if (!upcoming.length) {
    target.innerHTML = `<div class="empty">Belum ada slot terjadwal.</div>`;
    return;
  }
  target.innerHTML = upcoming
    .map((slot) => {
      const { d, m } = dayParts(slot.scheduled_for);
      return `
      <div class="list-item">
        <div class="date-block"><div class="d">${esc(d)}</div><div class="m">${esc(m)}</div></div>
        <div class="list-body">
          <div class="list-title">${esc(slot.title || slot.topic)}</div>
          <div class="list-meta">#${esc(slot.id)} · ${esc(fmtDate(slot.scheduled_for, { year: undefined }))}</div>
        </div>
        ${chip(slot.status)}
      </div>`;
    })
    .join("");
}

function renderRecent() {
  const recent = state.overview?.recent || [];
  const target = $("#recent");
  if (!recent.length) {
    target.innerHTML = `<div class="empty">Belum ada aktivitas.</div>`;
    return;
  }
  target.innerHTML = recent
    .map((item) => {
      const time = item.ts
        ? new Date(item.ts).toLocaleTimeString("id-ID", {
            timeZone: state.config?.timezone || undefined,
            hour: "2-digit",
            minute: "2-digit",
          })
        : "—";
      const targetText = item.target ? ` · ${item.target}` : "";
      return `<div class="feed-item"><span class="feed-time">${esc(time)}</span><span><span class="feed-action">${esc(item.action)}</span>${esc(targetText)}</span></div>`;
    })
    .join("");
}

function renderQuota() {
  const overview = state.overview;
  if (!overview) return;
  const used = overview.quota_today || 0;
  const limit = overview.quota_limit || 10000;
  const pct = Math.min(100, Math.round((used / limit) * 100));
  $("#quota-bar").style.width = `${pct}%`;
  $("#quota-label").textContent = `${used.toLocaleString("id-ID")} / ${limit.toLocaleString("id-ID")} unit`;
}

async function loadOverview() {
  state.overview = await api("/api/overview");
  renderStats();
  renderUpcoming();
  renderRecent();
  renderQuota();
}

/* ---------------- calendar ---------------- */
async function loadSlots() {
  const status = $("#status-filter").value;
  const query = status ? `?status=${encodeURIComponent(status)}` : "";
  state.slots = await api(`/api/slots${query}`);
  renderSlots();
}

function renderSlots() {
  const body = $("#slots-body");
  const slots = state.slots;
  $("#slots-empty").classList.toggle("hidden", slots.length > 0);
  body.innerHTML = slots
    .map((slot) => {
      const title = slot.title || slot.topic;
      const file = slot.source_file ? esc(slot.source_file.split("/").pop()) : "—";
      const error = slot.error ? `<div class="cell-sub" style="color:var(--red)">${esc(slot.error)}</div>` : "";
      const retry = slot.status === "failed" ? `<button class="ghost mini" data-retry="${slot.id}">Retry</button>` : "";
      return `
      <tr>
        <td class="mono">${esc(slot.id)}</td>
        <td class="mono">${esc(fmtDate(slot.scheduled_for, { year: undefined }))}</td>
        <td>${chip(slot.status)}</td>
        <td>
          <div class="cell-title">${esc(title)}</div>
          <div class="cell-sub">${esc(slot.topic)}${slot.video_id ? ` · ${esc(slot.video_id)}` : ""}</div>
          ${error}
        </td>
        <td class="mono">${file}</td>
        <td class="w-actions">
          <button class="ghost mini" data-draft="${slot.id}">Draft</button>
          <button class="ghost mini" data-attach="${slot.id}">Attach</button>
          ${retry}
        </td>
      </tr>`;
    })
    .join("");
}

async function draftSlot(id) {
  toast(`Drafting slot #${id}…`, "info");
  const draft = await api(`/api/slots/${id}/draft`, { method: "POST" });
  const lint = draft.lint ? ` · skor judul ${draft.lint.score}/100` : "";
  toast(`Draft siap: ${draft.title}${lint}`);
  await Promise.all([loadSlots(), loadOverview()]);
}

async function retrySlot(id) {
  await api(`/api/slots/${id}/retry`, { method: "POST" });
  toast(`Slot #${id} direset untuk dicoba ulang.`);
  await Promise.all([loadSlots(), loadOverview()]);
}

function attachSlot(id) {
  openModal({
    title: `Attach file ke slot #${id}`,
    fields: [{ name: "path", label: "Path file master", placeholder: "/home/user/master/ep01.mp4" }],
    submitLabel: "Attach",
    onSubmit: async (values) => {
      await api(`/api/slots/${id}/attach`, {
        method: "POST",
        body: JSON.stringify({ path: values.path }),
      });
      toast(`File terpasang ke slot #${id}.`);
      await Promise.all([loadSlots(), loadOverview()]);
    },
  });
}

/* ---------------- modal ---------------- */
let modalHandler = null;

function openModal({ title, fields = [], submitLabel = "Simpan", onSubmit, content = null }) {
  $("#modal-title").textContent = title;
  const body = $("#modal-body");
  body.innerHTML = "";
  if (content) body.innerHTML = content;

  fields.forEach((field) => {
    const label = document.createElement("label");
    label.textContent = field.label;
    let input;
    if (field.type === "textarea") {
      input = document.createElement("textarea");
      input.rows = field.rows || 4;
    } else if (field.type === "select") {
      input = document.createElement("select");
      (field.options || []).forEach(([value, text]) => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = text;
        input.appendChild(option);
      });
    } else {
      input = document.createElement("input");
      input.type = field.type || "text";
    }
    input.name = field.name;
    if (field.placeholder) input.placeholder = field.placeholder;
    if (field.value !== undefined) input.value = field.value;
    if (field.step) input.step = field.step;
    label.appendChild(input);
    body.appendChild(label);
  });

  const submit = $("#modal-submit");
  submit.textContent = submitLabel;
  submit.disabled = false;
  modalHandler = async () => {
    const values = {};
    fields.forEach((field) => {
      const node = body.querySelector(`[name="${field.name}"]`);
      values[field.name] = node ? node.value : "";
    });
    submit.disabled = true;
    try {
      await onSubmit(values);
      closeModal();
    } catch (error) {
      toast(error.message, "error");
    } finally {
      submit.disabled = false;
    }
  };
  $("#modal").classList.remove("hidden");
}

function closeModal() {
  $("#modal").classList.add("hidden");
  modalHandler = null;
}

/* ---------------- videos ---------------- */
async function loadVideos() {
  if (!state.config) await loadConfig();
  const body = $("#videos-body");
  if (!state.config.accounts.length) {
    body.innerHTML = `
      <div class="empty">
        <p style="margin:0 0 6px">Belum ada akun YouTube terhubung.</p>
        <p class="hint" style="margin:0 0 14px">Butuh OAuth client dari Google Cloud, lalu setujui akses channel.</p>
        <div class="form-actions" style="justify-content:center">
          <button class="primary" id="video-connect">Login dengan YouTube</button>
          <button class="ghost" id="video-settings">Buka Pengaturan</button>
        </div>
      </div>`;
    $("#video-connect").addEventListener("click", connectFromVideo);
    $("#video-settings").addEventListener("click", () => go("settings"));
    return;
  }
  body.innerHTML = `<div class="empty">Memuat video…</div>`;
  try {
    const account = $("#account-select").value || "default";
    const videos = await api(`/api/videos?account=${encodeURIComponent(account)}&limit=50`);
    state.videosLoaded = true;
    if (!videos.length) {
      body.innerHTML = `<div class="empty">Channel ini belum punya video.</div>`;
      return;
    }
    body.innerHTML = `<div class="video-list">${videos
      .map(
        (video) => `
      <div class="video-row">
        <div class="thumb">${video.thumbnail ? `<img src="${esc(video.thumbnail)}" alt="" loading="lazy" />` : ""}</div>
        <div class="video-body">
          <div class="list-title">${esc(video.title)}</div>
          <div class="list-meta">${esc(video.id)} · ${esc(video.privacy)}${video.publish_at ? ` · ${esc(fmtDate(video.publish_at))}` : ""}</div>
        </div>
        <div class="row">
          <button class="ghost mini" data-edit="${esc(video.id)}">Edit</button>
          <button class="ghost mini" data-schedule="${esc(video.id)}">Jadwalkan</button>
        </div>
      </div>`,
      )
      .join("")}</div>`;
    $$("[data-edit]").forEach((button) => {
      button.addEventListener("click", () => editVideo(videos.find((v) => v.id === button.dataset.edit)));
    });
    $$("[data-schedule]").forEach((button) => {
      button.addEventListener("click", () => scheduleVideo(button.dataset.schedule));
    });
  } catch (error) {
    body.innerHTML = `<div class="empty">${esc(error.message)}</div>`;
  }
}

function editVideo(video) {
  if (!video) return;
  openModal({
    title: "Edit metadata",
    fields: [
      { name: "title", label: "Judul", value: video.title },
      { name: "description", label: "Deskripsi", type: "textarea", value: video.description, rows: 6 },
      { name: "tags", label: "Tags (pisahkan koma)", value: (video.tags || []).join(", ") },
      {
        name: "privacy",
        label: "Privasi",
        type: "select",
        value: video.privacy,
        options: [
          ["private", "private"],
          ["unlisted", "unlisted"],
          ["public", "public"],
        ],
      },
    ],
    submitLabel: "Simpan perubahan",
    onSubmit: async (values) => {
      const tags = values.tags
        .split(",")
        .map((tag) => tag.trim())
        .filter(Boolean);
      await api(`/api/videos/${video.id}/update`, {
        method: "POST",
        body: JSON.stringify({
          title: values.title,
          description: values.description,
          tags,
          privacy: values.privacy,
        }),
      });
      toast("Metadata diperbarui.");
      state.videosLoaded = false;
      loadVideos();
    },
  });
}

function scheduleVideo(videoId) {
  const tomorrow = new Date(Date.now() + 86400000);
  tomorrow.setMinutes(0, 0, 0);
  const local = new Date(tomorrow.getTime() - tomorrow.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  openModal({
    title: "Jadwalkan tayang",
    fields: [{ name: "publish_at", label: "Waktu tayang (lokal)", type: "datetime-local", value: local }],
    submitLabel: "Set jadwal",
    onSubmit: async (values) => {
      await api(`/api/videos/${videoId}/schedule`, {
        method: "POST",
        body: JSON.stringify({ publish_at: new Date(values.publish_at).toISOString() }),
      });
      toast("Jadwal tayang disimpan.");
      state.videosLoaded = false;
      loadVideos();
    },
  });
}

/* ---------------- skills ---------------- */
async function loadSkills() {
  state.skills = await api("/api/skills");
  $("#skills-grid").innerHTML = state.skills
    .map(
      (skill) => `
      <div class="skill-card">
        <div class="skill-name">/${esc(skill.name)}</div>
        <div class="skill-desc">${esc(skill.description)}</div>
        <button class="ghost mini" data-skill="${esc(skill.name)}">Lihat playbook</button>
      </div>`,
    )
    .join("");
  $$("[data-skill]").forEach((button) => {
    button.addEventListener("click", () => showSkill(button.dataset.skill));
  });
}

async function showSkill(name) {
  const skill = await api(`/api/skills/${encodeURIComponent(name)}`);
  $("#skill-title").textContent = `/${skill.name}`;
  $("#skill-body").textContent = skill.body;
  $("#skill-reader").classList.remove("hidden");
  $("#skill-reader").scrollIntoView({ behavior: "smooth", block: "start" });
}

async function runHooks() {
  const button = $("#btn-hook");
  const hooks = $("#hook-input").value.split("\n").map((line) => line.trim()).filter(Boolean);
  if (!hooks.length) {
    toast("Isi minimal satu hook.", "error");
    return;
  }
  setBusy(button, true);
  try {
    const data = await api("/api/tools/hooks", {
      method: "POST",
      body: JSON.stringify({ hooks }),
    });
    $("#hook-results").innerHTML = data.results
      .map((row) => {
        const bars = Object.entries(row.properties || {})
          .map(
            ([key, value]) => `
            <div class="bar-row">${esc(key)}
              <div class="bar"><i style="width:${Math.max(2, Number(value))}%"></i></div>
            </div>`,
          )
          .join("");
        const tone = row.verdict >= 70 ? "good" : row.verdict >= 45 ? "warn" : "bad";
        return `
        <div class="result">
          <div class="result-head">
            <div class="result-title">${esc(row.hook)}</div>
            <div class="score ${tone}">${esc(row.verdict)}</div>
          </div>
          <div class="row" style="margin-bottom:10px">
            <span class="badge">${esc(row.band)}</span>
            <span class="badge">${esc(row.formula)}</span>
          </div>
          <div class="bars">${bars}</div>
        </div>`;
      })
      .join("");
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

async function runLint() {
  const title = $("#lint-title").value.trim();
  if (!title) {
    toast("Isi judul terlebih dahulu.", "error");
    return;
  }
  const button = $("#btn-lint");
  setBusy(button, true);
  try {
    const result = await api("/api/tools/lint", {
      method: "POST",
      body: JSON.stringify({ title, thumbnail: $("#lint-thumb").value.trim() || null }),
    });
    const tone = result.score >= 80 ? "good" : result.score >= 55 ? "warn" : "bad";
    const issues = (result.issues || [])
      .map(([kind, message]) => `<li><span><strong>${esc(kind)}</strong> — ${esc(message)}</span></li>`)
      .join("");
    const good = (result.good || []).map((message) => `<li class="ok"><span>${esc(message)}</span></li>`).join("");
    $("#lint-result").innerHTML = `
      <div class="result">
        <div class="result-head">
          <div class="result-title">${esc(result.title)}</div>
          <div class="score ${tone}">${esc(result.score)}/100</div>
        </div>
        <div class="list-meta" style="margin-bottom:10px">${esc(result.chars)} karakter</div>
        <ul class="issues">${issues}${good}</ul>
      </div>`;
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

/* ---------------- studio ---------------- */
async function runMimic(event) {
  event.preventDefault();
  const form = event.target;
  const data = Object.fromEntries(new FormData(form).entries());
  const payload = {
    source_file: data.source_file,
    rights: data.rights || null,
    license_ref: data.license_ref || null,
    video_id: data.video_id || null,
    variations: Number(data.variations || 1),
    duration: Number(data.duration || 8),
    aspect_ratio: data.aspect_ratio || "16:9",
    attach_slot: data.attach_slot ? Number(data.attach_slot) : null,
    dry_run: Boolean(data.dry_run),
    out: "data/mimic",
  };
  const button = form.querySelector("button[type=submit]");
  setBusy(button, true);
  try {
    const result = await api("/api/mimic", { method: "POST", body: JSON.stringify(payload) });
    renderMimic(result);
    toast(result.dry_run ? "Prompt tersimpan (dry-run)." : "Video baru selesai dirender.");
    await loadOverview();
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

function renderMimic(result) {
  const brief = result.brief || {};
  const briefRows = Object.entries(brief)
    .map(([key, value]) => `<div class="brief-row"><span>${esc(key)}</span><strong>${esc(value)}</strong></div>`)
    .join("");
  const prompts = (result.prompts || [])
    .map(
      (prompt, index) => `
      <div class="result">
        <div class="result-head"><div class="result-title">Prompt ${index + 1}</div></div>
        <div class="prompt-text">${esc(prompt)}</div>
      </div>`,
    )
    .join("");
  const outputs = (result.outputs || [])
    .map((path) => `<div class="mono">${esc(path)}</div>`)
    .join("");
  const rights = result.rights || {};
  $("#mimic-result").innerHTML = `
    <div class="result">
      <div class="result-head">
        <div class="result-title">Scene brief</div>
        <span class="badge">${esc(rights.mode || "—")} · ${rights.verified ? "verified" : "attested"}</span>
      </div>
      <div class="brief-grid">${briefRows}</div>
    </div>
    ${prompts}
    <div class="result">
      <div class="result-head"><div class="result-title">Output</div>${result.dry_run ? '<span class="badge">dry-run</span>' : ""}</div>
      ${outputs || '<div class="muted">Tidak ada output.</div>'}
    </div>`;
}

/* ---------------- agent ---------------- */
function appendMessage(role, text, tools = null) {
  $("#chat-empty")?.classList.add("hidden");
  const wrapper = document.createElement("div");
  wrapper.className = `msg ${role}`;
  const avatar = document.createElement("div");
  avatar.className = "msg-avatar";
  avatar.innerHTML = role === "user" ? "You" : '<svg class="icon"><use href="#i-bot" /></svg>';
  if (role === "user") avatar.textContent = "Anda";
  const bubble = document.createElement("div");
  bubble.className = "msg-bubble";
  bubble.textContent = text;
  if (tools && tools.length) {
    const details = document.createElement("details");
    details.className = "msg-tools";
    const summary = document.createElement("summary");
    summary.className = "tool-line";
    summary.textContent = `${tools.length} tool dijalankan`;
    details.appendChild(summary);
    tools.forEach((tool) => {
      const line = document.createElement("div");
      line.className = "tool-line";
      const args = JSON.stringify(tool.arguments || {});
      line.textContent = `${tool.name}(${args.length > 70 ? `${args.slice(0, 70)}…` : args})`;
      details.appendChild(line);
    });
    bubble.appendChild(details);
  }
  wrapper.appendChild(avatar);
  wrapper.appendChild(bubble);
  $("#chat-log").appendChild(wrapper);
  $("#chat-log").scrollTop = $("#chat-log").scrollHeight;
  return bubble;
}

async function sendAgent(event) {
  event.preventDefault();
  const input = $("#agent-input");
  const message = input.value.trim();
  if (!message) return;
  input.value = "";
  appendMessage("user", message);
  const placeholder = appendMessage("assistant", "");
  placeholder.innerHTML = `<span class="typing"><i></i><i></i><i></i></span>`;
  try {
    const result = await api("/api/agent", { method: "POST", body: JSON.stringify({ message }) });
    placeholder.remove();
    appendMessage("assistant", result.reply || "(tanpa jawaban)", result.tools);
    await loadOverview();
  } catch (error) {
    placeholder.remove();
    appendMessage("assistant", `Gagal: ${error.message}`);
  }
}



function renderSetup() {
  const config = state.config;
  const banner = $("#setup-banner");
  if (!config || !banner) return;
  const needsLLM = !config.llm_verified;
  const needsYT = !config.accounts.length;
  if (!needsLLM && !needsYT) {
    banner.innerHTML = "";
    banner.classList.add("hidden");
    return;
  }
  banner.classList.remove("hidden");
  banner.innerHTML = [
    needsLLM
      ? `<div class="setup-card">
          <span class="setup-icon"><svg class="icon"><use href="#i-spark" /></svg></span>
          <div class="setup-body">
            <strong>${config.llm_configured ? "LLM belum dites" : "LLM belum diset"}</strong>
            <p>${
              config.llm_configured
                ? "Key sudah tersimpan tetapi belum lolos tes. Buka Pengaturan dan klik Simpan & tes."
                : "Draft metadata dan agent butuh API key. Bisa OpenAI, OpenRouter, Groq, atau Ollama."
            }</p>
          </div>
          <button class="primary" data-setup="llm">${config.llm_configured ? "Tes LLM" : "Atur LLM"}</button>
        </div>`
      : "",
    needsYT
      ? `<div class="setup-card">
          <span class="setup-icon"><svg class="icon"><use href="#i-video" /></svg></span>
          <div class="setup-body">
            <strong>YouTube belum terhubung</strong>
            <p>Hubungkan channel supaya upload, jadwal, dan edit metadata aktif.</p>
          </div>
          <button class="primary" data-setup="yt">Login dengan YouTube</button>
        </div>`
      : "",
  ].join("");
  banner.querySelector('[data-setup="llm"]')?.addEventListener("click", () => go("settings"));
  banner.querySelector('[data-setup="yt"]')?.addEventListener("click", connectFromVideo);
}

async function connectFromVideo() {
  if (!state.settings?.youtube?.client_secret) {
    go("settings");
    toast("Tempel client_secret.json dulu, lalu klik Login dengan YouTube.", "info");
    return;
  }
  go("settings");
  await connectYouTube();
}

/* ---------------- settings ---------------- */
function statusRow(kind, label, value, mono = false) {
  return `
    <div class="status-row">
      <span class="dot ${kind}"></span>
      <div class="status-body">
        <div class="status-label">${esc(label)}</div>
        <div class="status-value ${mono ? "mono" : ""}">${esc(value)}</div>
      </div>
    </div>`;
}

async function loadSettings() {
  const data = await api("/api/settings");
  state.settings = data;

  const llmPill = $("#set-llm-pill");
  llmPill.textContent = !data.llm.key_set
    ? "belum diset"
    : data.llm.verified
      ? `${data.llm.model} · siap`
      : "belum dites";
  llmPill.classList.toggle("accent", !data.llm.verified);

  const ytPill = $("#set-yt-pill");
  ytPill.textContent = data.youtube.accounts.length
    ? `${data.youtube.accounts.length} akun terhubung`
    : "belum terhubung";
  ytPill.classList.toggle("accent", !data.youtube.accounts.length);

  const form = $("#llm-form");
  form.base_url.value = data.llm.base_url || "";
  form.model.value = data.llm.model || "";
  form.language.value = data.llm.language || "id";
  form.timezone.value = data.llm.timezone || "UTC";
  $("#llm-key").placeholder = data.llm.key_set
    ? "key tersimpan — biarkan kosong untuk mempertahankan"
    : "sk-… / key provider Anda";
  $("#set-env-path").textContent = data.env_file;

  const providerKey = Object.keys(LLM_PROVIDERS).find(
    (name) => LLM_PROVIDERS[name].base_url === data.llm.base_url,
  );
  if (providerKey) {
    selectProvider(providerKey);
    $("#quick-summary").textContent = `${LLM_PROVIDERS[providerKey].label} · ${data.llm.model}`;
  } else {
    state.provider = null;
    $$("#provider-grid .provider").forEach((element) => element.classList.remove("active"));
    $("#quick-summary").textContent = `Kustom · ${data.llm.base_url} · ${data.llm.model}`;
    $("#quick-key").disabled = false;
    $("#quick-key-hint").classList.remove("hidden");
  }
  $("#quick-key").placeholder = data.llm.key_set
    ? "key tersimpan — kosongkan untuk memakai key itu"
    : providerKey
      ? LLM_PROVIDERS[providerKey].placeholder
      : "sk-…";

  $("#yt-status").innerHTML = [
    statusRow(
      data.youtube.client_secret ? "ok" : "off",
      "client_secret.json",
      data.youtube.client_secret ? data.youtube.client_secret_path : "belum ada — tempel di bawah",
      true,
    ),
    statusRow(
      data.youtube.accounts.length ? "ok" : "off",
      "Akun",
      data.youtube.accounts.length ? data.youtube.accounts.join(", ") : "belum ada token OAuth",
      true,
    ),
  ].join("");

  const secretName = $("#secret-name");
  if (secretName) {
    secretName.textContent = data.youtube.client_secret
      ? `${data.youtube.client_secret_path} · tipe ${data.youtube.client_type || "tidak dikenal"}`
      : "Belum ada client_secret.json.";
  }

  const publicUrl = $("#public-url");
  if (publicUrl) publicUrl.value = data.youtube.public_url || "";
  const redirectHint = $("#redirect-hint");
  if (redirectHint) redirectHint.textContent = `redirect: ${data.youtube.redirect_uri}`;
  const keyStatus = $("#yt-key-status");
  if (keyStatus) {
    keyStatus.textContent = data.youtube.public_key_set
      ? "API key tersimpan (mode baca)."
      : "Belum ada API key.";
  }
  const tip = $("#client-tip");
  if (tip) {
    const remote = !["localhost", "127.0.0.1", "::1"].includes(location.hostname);
    tip.textContent = remote
      ? "Studio dibuka lewat domain publik. Pilih Web application dan daftarkan URI di langkah 3 supaya login kembali otomatis."
      : "Studio lokal. Pilih Desktop app; callback otomatis ke localhost:8000.";
  }

  const secretBox = $("#client-secret");
  if (!secretBox.value) {
    secretBox.placeholder = data.youtube.client_secret
      ? "client secret sudah tersimpan — tempel yang baru untuk mengganti"
      : '{"installed":{"client_id":"...","client_secret":"..."}}';
  }
  if (data.youtube.accounts.length) loadChannel().catch(() => {});
  return data;
}


function selectProvider(name) {
  const provider = LLM_PROVIDERS[name];
  if (!provider) return;
  state.provider = name;
  $$("#provider-grid .provider").forEach((element) => {
    element.classList.toggle("active", element.dataset.provider === name);
  });
  const keyInput = $("#quick-key");
  keyInput.placeholder = provider.placeholder;
  keyInput.disabled = Boolean(provider.no_key);
  if (provider.no_key) keyInput.value = "";
  $("#quick-key-hint").classList.toggle("hidden", Boolean(provider.no_key));
  const link = $("#quick-key-link");
  if (link && provider.key_url) {
    link.href = provider.key_url;
    link.textContent = provider.key_label;
  }
  $("#quick-summary").textContent = `${provider.label} · ${provider.model}`;
  const form = $("#llm-form");
  form.base_url.value = provider.base_url;
  form.model.value = provider.model;
}

function quickPayload() {
  const provider = LLM_PROVIDERS[state.provider] || LLM_PROVIDERS.openrouter;
  const typed = ($("#quick-key").value || "").trim();
  return {
    base_url: provider.base_url,
    model: provider.model,
    api_key: provider.no_key ? provider.key : typed || null,
    language: state.settings?.llm?.language || "id",
    timezone: state.settings?.llm?.timezone || "UTC",
  };
}

async function saveQuickPayload(payload) {
  await api("/api/settings/llm", { method: "POST", body: JSON.stringify(payload) });
  await Promise.all([loadConfig(), loadSettings()]);
}

async function saveAnyway(payload) {
  try {
    await saveQuickPayload(payload);
    toast("Pengaturan disimpan tanpa tes.");
    $("#quick-result").innerHTML = `
      <div class="result">
        <div class="result-title">Disimpan</div>
        <p class="hint">Klik <strong>Tes koneksi</strong> nanti untuk memastikan key benar.</p>
      </div>`;
  } catch (error) {
    toast(error.message, "error");
  }
}

async function quickSave() {
  const payload = quickPayload();
  if (!payload.api_key && !state.settings?.llm?.key_set) {
    toast("Tempel API key dulu, atau pilih Ollama.", "error");
    $("#quick-key").focus();
    return;
  }
  const button = $("#btn-quick-save");
  setBusy(button, true);
  $("#quick-result").innerHTML = `<div class="result"><p class="hint">Menguji ${esc(payload.model)}…</p></div>`;
  try {
    const test = await api("/api/settings/test-llm", {
      method: "POST",
      body: JSON.stringify({
        base_url: payload.base_url,
        model: payload.model,
        api_key: payload.api_key,
      }),
    });
    await saveQuickPayload(payload);
    $("#quick-key").value = "";
    $("#quick-result").innerHTML = `
      <div class="result">
        <div class="result-head">
          <div class="result-title">LLM aktif</div>
          <span class="badge">${esc(payload.model)}</span>
        </div>
        <p class="hint">Draft dan agent sekarang memakai model ini. Jawaban tes: ${esc((test.reply || "ok").slice(0, 80))}</p>
      </div>`;
    toast(`LLM aktif: ${payload.model}`);
  } catch (error) {
    $("#quick-result").innerHTML = `
      <div class="result">
        <div class="result-title" style="color:var(--red)">Belum berhasil</div>
        <p class="hint">${esc(error.message)}</p>
        <div class="form-actions" style="justify-content: flex-start">
          ${
            /kuota|429|billing/i.test(error.message) && state.provider !== "groq"
              ? '<button class="ghost mini" id="btn-switch-groq">Pakai Groq (gratis)</button>'
              : ""
          }
          <button class="ghost mini" id="btn-save-anyway">Simpan tanpa tes</button>
        </div>
      </div>`;
    $("#btn-save-anyway").addEventListener("click", () => saveAnyway(payload));
    $("#btn-switch-groq")?.addEventListener("click", () => {
      selectProvider("groq");
      $("#quick-key").focus();
      toast("Buat key Groq gratis di console.groq.com/keys, lalu tempel di sini.", "info");
    });
  } finally {
    setBusy(button, false);
  }
}

async function loadChannel() {
  const account = state.config?.accounts?.[0];
  const box = $("#yt-channel");
  if (!box) return;
  if (!account) {
    box.innerHTML = "";
    return;
  }
  try {
    const info = await api(`/api/channel?account=${encodeURIComponent(account)}`);
    box.innerHTML = `
      <div class="channel-card">
        ${
          info.thumbnail
            ? `<img src="${esc(info.thumbnail)}" alt="" />`
            : '<div class="channel-avatar"></div>'
        }
        <div class="channel-body">
          <strong>${esc(info.title || "(tanpa judul)")}</strong>
          <span class="hint mono">${esc(info.id || "")}</span>
        </div>
        <div class="channel-stats">
          <span>${esc(info.subscribers ?? "—")} subs</span>
          <span>${esc(info.videos ?? "—")} video</span>
        </div>
        <button class="ghost mini" data-logout="${esc(info.account || "")}">Keluar</button>
      </div>`;
  } catch (error) {
    box.innerHTML = `<div class="result"><p class="hint">Gagal membaca channel: ${esc(error.message)}</p></div>`;
  }
}

function initSecretDrop() {
  const zone = $("#secret-drop");
  const input = $("#secret-file");
  if (!zone || !input) return;
  $("#secret-pick").addEventListener("click", () => input.click());
  input.addEventListener("change", () => {
    if (input.files[0]) readSecretFile(input.files[0]);
  });
  ["dragenter", "dragover"].forEach((name) =>
    zone.addEventListener(name, (event) => {
      event.preventDefault();
      zone.classList.add("drag");
    }),
  );
  ["dragleave", "drop"].forEach((name) =>
    zone.addEventListener(name, (event) => {
      event.preventDefault();
      zone.classList.remove("drag");
    }),
  );
  zone.addEventListener("drop", (event) => {
    const file = event.dataTransfer?.files?.[0];
    if (file) readSecretFile(file);
  });
}

async function readSecretFile(file) {
  try {
    await saveSecretText(await file.text());
  } catch (error) {
    toast(error.message, "error");
  }
}

async function saveSecretText(text) {
  const content = (text || "").trim();
  if (!content) {
    toast("File atau JSON kosong.", "error");
    return null;
  }
  let result;
  try {
    result = await api("/api/settings/client-secret", {
      method: "POST",
      body: JSON.stringify({ content }),
    });
  } catch (error) {
    $("#yt-result").innerHTML = `
      <div class="result">
        <div class="result-title" style="color:var(--red)">client_secret.json ditolak</div>
        <p class="hint">${esc(error.message)}</p>
      </div>`;
    throw error;
  }
  $("#client-secret").value = "";
  toast(`Client secret tersimpan (${result.client_type || "tipe tidak dikenal"}).`);
  await loadSettings();
  return result;
}

async function exchangeRedirect() {
  const url = $("#redirect-url").value.trim();
  if (!url) {
    toast("Tempel URL hasil redirect dulu.", "error");
    return;
  }
  const button = $("#btn-exchange");
  setBusy(button, true);
  try {
    const result = await api("/api/auth/exchange", {
      method: "POST",
      body: JSON.stringify({ redirect_url: url }),
    });
    $("#redirect-url").value = "";
    toast(`Channel terhubung: ${result.account}`);
    await Promise.all([loadConfig(), loadSettings()]);
    await loadChannel();
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

async function saveLLM(event) {
  event.preventDefault();
  const form = event.target;
  const data = Object.fromEntries(new FormData(form).entries());
  const button = form.querySelector("button[type=submit]");
  setBusy(button, true);
  try {
    const result = await api("/api/settings/llm", {
      method: "POST",
      body: JSON.stringify({
        base_url: data.base_url,
        model: data.model,
        api_key: data.api_key || null,
        language: data.language || "id",
        timezone: data.timezone || "UTC",
      }),
    });
    form.api_key.value = "";
    toast(result.key_set ? `LLM tersimpan: ${result.model}` : "Pengaturan disimpan, key masih kosong.");
    await Promise.all([loadConfig(), loadSettings()]);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

async function testLLM() {
  const form = $("#llm-form");
  const data = Object.fromEntries(new FormData(form).entries());
  const button = $("#btn-test-llm");
  setBusy(button, true);
  $("#llm-result").innerHTML = "";
  try {
    const result = await api("/api/settings/test-llm", {
      method: "POST",
      body: JSON.stringify({
        base_url: data.base_url,
        model: data.model,
        api_key: data.api_key || null,
      }),
    });
    $("#llm-result").innerHTML = `
      <div class="result">
        <div class="result-head">
          <div class="result-title">Koneksi berhasil</div>
          <span class="badge">${esc(result.model)}</span>
        </div>
        <div class="prompt-text">${esc(result.reply || "(kosong)")}</div>
      </div>`;
    toast("LLM merespons.");
  } catch (error) {
    $("#llm-result").innerHTML = `<div class="result"><div class="result-title" style="color:var(--red)">Gagal</div><p class="hint">${esc(error.message)}</p></div>`;
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

async function savePublicUrl() {
  const button = $("#btn-save-url");
  setBusy(button, true);
  try {
    const result = await api("/api/settings/youtube", {
      method: "POST",
      body: JSON.stringify({ public_url: $("#public-url").value.trim() }),
    });
    toast(result.public_url ? `Public URL disimpan: ${result.public_url}` : "Public URL dikosongkan.");
    await loadSettings();
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

async function saveClientSecret() {
  const button = $("#btn-save-secret");
  setBusy(button, true);
  try {
    await saveSecretText($("#client-secret").value);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

function renderPublicChannel(data) {
  const channel = data.channel || {};
  const videos = data.videos || [];
  $("#yt-public-result").innerHTML = `
    <div class="channel-card">
      ${channel.thumbnail ? `<img src="${esc(channel.thumbnail)}" alt="" />` : '<div class="channel-avatar"></div>'}
      <div class="channel-body">
        <strong>${esc(channel.title || "")}</strong>
        <span class="hint mono">${esc(channel.id || "")}</span>
      </div>
      <div class="channel-stats">
        <span>${esc(channel.subscribers ?? "—")} subs</span>
        <span>${esc(channel.videos ?? "—")} video</span>
      </div>
    </div>
    <div class="video-list">
      ${videos
        .map(
          (video) => `
        <div class="video-row">
          ${video.thumbnail ? `<img src="${esc(video.thumbnail)}" alt="" />` : '<div class="channel-avatar"></div>'}
          <div class="video-meta">
            <strong>${esc(video.title)}</strong>
            <span class="hint">${esc(video.views ?? "—")} views · ${esc((video.published_at || "").slice(0, 10))}</span>
          </div>
          <button class="ghost mini" data-idea="${esc(video.title)}">Jadikan ide</button>
        </div>`,
        )
        .join("")}
    </div>`;
}

async function saveYouTubeKey() {
  const key = $("#yt-api-key").value.trim();
  if (!key) {
    toast("Tempel API key dulu.", "error");
    return;
  }
  const button = $("#btn-save-yt-key");
  setBusy(button, true);
  try {
    await api("/api/youtube/api-key", { method: "POST", body: JSON.stringify({ api_key: key }) });
    $("#yt-api-key").value = "";
    toast("API key tersimpan dan valid.");
    await loadSettings();
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

async function lookupPublicChannel() {
  const q = $("#yt-lookup").value.trim();
  if (!q) {
    toast("Isi URL channel, @handle, atau ID channel.", "error");
    return;
  }
  const button = $("#btn-yt-lookup");
  setBusy(button, true);
  try {
    const data = await api(`/api/youtube/public/channel?q=${encodeURIComponent(q)}`);
    renderPublicChannel(data);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

async function connectYouTube() {
  if (!state.settings?.youtube?.client_secret) {
    go("settings");
    toast("Tambahkan client_secret.json dulu, lalu klik Login dengan YouTube.", "info");
    return;
  }
  const button = $("#btn-connect-yt");
  setBusy(button, true);
  const tab = window.open("", "_blank");
  try {
    const result = await api("/api/auth/google-url");
    if (tab) tab.location = result.url;
    else window.location = result.url;
    $("#yt-result").innerHTML = `
      <div class="result">
        <div class="result-title">Tab Google dibuka</div>
        <p class="hint">
          Setujui akses. Kalau halaman redirect gagal dibuka (mis. Studio di server remote),
          copy URL di address bar lalu tempel di <strong>Tempel URL redirect</strong>.
        </p>
        <p class="mono" style="margin:6px 0 0">redirect: ${esc(result.redirect_uri)}</p>
      </div>`;
  } catch (error) {
    if (tab) tab.close();
    $("#yt-result").innerHTML = `<div class="result"><div class="result-title" style="color:var(--red)">Tidak bisa memulai OAuth</div><p class="hint">${esc(error.message)}</p></div>`;
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

async function checkYouTube() {
  const button = $("#btn-check-yt");
  setBusy(button, true);
  try {
    const data = await loadSettings();
    await loadConfig();
    if (data.youtube.accounts.length) {
      await loadChannel();
      toast(`Terhubung: ${data.youtube.accounts.join(", ")}`);
    }
    else toast("Belum ada akun. Selesaikan OAuth lalu cek lagi.", "info");
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

/* ---------------- events ---------------- */
function bindEvents() {
  $$("[data-go]").forEach((button) => button.addEventListener("click", () => go(button.dataset.go)));
  $("#btn-refresh").addEventListener("click", refresh);
  $("#btn-plan-toggle").addEventListener("click", () => $("#plan-form").classList.toggle("hidden"));
  $("#btn-plan-cancel").addEventListener("click", () => $("#plan-form").classList.add("hidden"));
  $("#btn-tick").addEventListener("click", runTick);
  $("#btn-videos").addEventListener("click", () => {
    state.videosLoaded = false;
    loadVideos();
  });
  $("#status-filter").addEventListener("change", loadSlots);
  $("#plan-form").addEventListener("submit", createPlan);
  $("#btn-hook").addEventListener("click", runHooks);
  $("#btn-lint").addEventListener("click", runLint);
  $("#skill-close").addEventListener("click", () => $("#skill-reader").classList.add("hidden"));
  $("#mimic-form").addEventListener("submit", runMimic);
  $("#llm-form").addEventListener("submit", saveLLM);
  $("#btn-test-llm").addEventListener("click", testLLM);
  $("#btn-quick-save").addEventListener("click", quickSave);
  $("#provider-grid").addEventListener("click", (event) => {
    const button = event.target.closest(".provider");
    if (button) selectProvider(button.dataset.provider);
  });
  $("#btn-save-secret").addEventListener("click", saveClientSecret);
  $("#btn-save-yt-key").addEventListener("click", saveYouTubeKey);
  $("#btn-clear-yt-key").addEventListener("click", async () => {
    try {
      await api("/api/youtube/api-key", { method: "DELETE" });
      toast("API key dihapus.");
      await loadSettings();
    } catch (error) {
      toast(error.message, "error");
    }
  });
  $("#btn-yt-lookup").addEventListener("click", lookupPublicChannel);
  $("#yt-lookup").addEventListener("keydown", (event) => {
    if (event.key === "Enter") lookupPublicChannel();
  });
  $("#yt-public-result").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-idea]");
    if (!button) return;
    try {
      await api("/api/plan", {
        method: "POST",
        body: JSON.stringify({
          topics: [button.dataset.idea],
          days: 14,
          per_week: 1,
          account: "default",
        }),
      });
      toast("Ide ditambahkan ke kalender.");
      await Promise.all([loadSlots(), loadOverview()]);
    } catch (error) {
      toast(error.message, "error");
    }
  });
  $("#btn-copy-redirect").addEventListener("click", async () => {
    const uri = state.settings?.youtube?.redirect_uri;
    if (!uri) return;
    try {
      await navigator.clipboard.writeText(uri);
      toast("URI callback disalin.");
    } catch {
      toast(uri, "info");
    }
  });
  $("#btn-save-url").addEventListener("click", savePublicUrl);
  $("#btn-clear-url").addEventListener("click", async () => {
    $("#public-url").value = "";
    await savePublicUrl();
  });
  $("#btn-exchange").addEventListener("click", exchangeRedirect);
  initSecretDrop();
  $("#btn-connect-yt").addEventListener("click", connectYouTube);
  $("#yt-login").addEventListener("click", async () => {
    if (state.config?.accounts?.length) {
      go("settings");
      return;
    }
    await connectYouTube();
  });
  $("#yt-channel").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-logout]");
    if (!button) return;
    try {
      await api(`/api/auth/accounts/${encodeURIComponent(button.dataset.logout)}`, {
        method: "DELETE",
      });
      toast("Akun YouTube dilepas.");
      $("#yt-channel").innerHTML = "";
      await Promise.all([loadConfig(), loadSettings()]);
    } catch (error) {
      toast(error.message, "error");
    }
  });
  $("#btn-check-yt").addEventListener("click", checkYouTube);
  $("#agent-form").addEventListener("submit", sendAgent);
  $$("#agent-chips button").forEach((button) =>
    button.addEventListener("click", () => {
      $("#agent-input").value = button.dataset.prompt;
      $("#agent-input").focus();
    }),
  );
  $("#slots-body").addEventListener("click", async (event) => {
    const draft = event.target.closest("[data-draft]");
    const attach = event.target.closest("[data-attach]");
    const retry = event.target.closest("[data-retry]");
    try {
      if (draft) await draftSlot(draft.dataset.draft);
      if (attach) attachSlot(attach.dataset.attach);
      if (retry) await retrySlot(retry.dataset.retry);
    } catch (error) {
      toast(error.message, "error");
    }
  });
  $("#modal-submit").addEventListener("click", () => modalHandler && modalHandler());
  $$("[data-close]").forEach((node) => node.addEventListener("click", closeModal));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeModal();
  });
  window.addEventListener("hashchange", () => go(location.hash.slice(1) || "dashboard"));
}

async function createPlan(event) {
  event.preventDefault();
  const form = event.target;
  const data = Object.fromEntries(new FormData(form).entries());
  const button = form.querySelector("button[type=submit]");
  setBusy(button, true);
  try {
    const slots = await api("/api/plan", {
      method: "POST",
      body: JSON.stringify({
        topics: data.topics,
        start: data.start || null,
        days: Number(data.days || 30),
        per_week: Number(data.per_week || 3),
        at: data.at || "10:00",
        account: data.account || "default",
      }),
    });
    toast(`${slots.length} slot dibuat.`);
    form.classList.add("hidden");
    await Promise.all([loadSlots(), loadOverview()]);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

async function runTick() {
  const button = $("#btn-tick");
  setBusy(button, true);
  try {
    const results = await api("/api/tick", { method: "POST" });
    if (!results.length) toast("Tidak ada slot yang jatuh tempo.", "info");
    else {
      const failed = results.filter((row) => !row.ok).length;
      toast(`${results.length} aksi dijalankan${failed ? `, ${failed} gagal` : ""}.`, failed ? "error" : "ok");
    }
    await Promise.all([loadSlots(), loadOverview()]);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

async function refresh() {
  try {
    await loadConfig();
    await loadOverview();
    if (state.view === "calendar") await loadSlots();
    if (state.view === "videos") {
      state.videosLoaded = false;
      await loadVideos();
    }
    if (state.view === "skills") await loadSkills();
    if (state.view === "settings") await loadSettings();
    toast("Data dimuat ulang.", "info");
  } catch (error) {
    toast(error.message, "error");
  }
}

async function init() {
  bindEvents();
  try {
    await loadConfig();
    await Promise.all([loadOverview(), loadSkills()]);
    await loadSettings();
  } catch (error) {
    toast(error.message, "error");
  }
  go(location.hash.slice(1) || "dashboard");
  setInterval(() => {
    if (state.view === "dashboard") loadOverview().catch(() => {});
  }, 60000);
}

document.addEventListener("DOMContentLoaded", init);
