// ClipApp frontend — polls /api/status and swaps sections per stage.

const $ = (id) => document.getElementById(id);

const sections = {
  upload: $("upload-section"),
  progress: $("progress-section"),
  paste: $("paste-section"),
  error: $("error-section"),
  results: $("results-section"),
};

let selectedFile = null;
let pollTimer = null;
let lastLogLength = 0;
let currentPrompt = null;
let resultsRendered = false;

// ---------------------------------------------------------------- upload UI

const dropzone = $("dropzone");
const fileInput = $("file-input");

dropzone.addEventListener("click", () => fileInput.click());
dropzone.addEventListener("dragover", (e) => {
  e.preventDefault();
  dropzone.classList.add("dragging");
});
dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragging"));
dropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  dropzone.classList.remove("dragging");
  if (e.dataTransfer.files.length) setFile(e.dataTransfer.files[0]);
});
fileInput.addEventListener("change", () => {
  if (fileInput.files.length) setFile(fileInput.files[0]);
});

function setFile(file) {
  if (!/\.(mp4|mov|m4v)$/i.test(file.name)) {
    $("file-name").textContent = "That doesn't look like an .mp4 — pick a video file.";
    return;
  }
  selectedFile = file;
  $("file-name").textContent =
    `${file.name} (${(file.size / 1024 / 1024).toFixed(1)} MB)`;
  $("process-btn").disabled = false;
}

$("process-btn").addEventListener("click", async () => {
  if (!selectedFile) return;
  $("process-btn").disabled = true;
  $("process-btn").textContent = "Uploading…";

  const form = new FormData();
  form.append("video", selectedFile);
  form.append("caption_style",
    document.querySelector('input[name="caption-style"]:checked')?.value || "highlight");
  form.append("trim_pauses", $("trim-pauses-check").checked ? "1" : "0");
  try {
    const res = await fetch("/api/process", { method: "POST", body: form });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Upload failed");
    lastLogLength = 0;
    startPolling();
  } catch (err) {
    $("file-name").textContent = "Upload failed: " + err.message;
    $("process-btn").disabled = false;
  }
  $("process-btn").textContent = "Process";
});

// ---------------------------------------------------------------- polling

function startPolling() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(poll, 1000);
  poll();
}

async function poll() {
  let status;
  try {
    const res = await fetch("/api/status");
    status = await res.json();
  } catch {
    return; // server briefly unreachable; try again next tick
  }
  render(status);
}

function show(...names) {
  for (const [name, el] of Object.entries(sections)) {
    el.classList.toggle("hidden", !names.includes(name));
  }
}

function render(status) {
  appendLog(status.log);

  switch (status.stage) {
    case "idle":
      show("upload");
      break;

    case "transcribing":
      $("stage-label").textContent = "🎙️ " + (status.message || "Transcribing…");
      show("progress");
      break;

    case "awaiting_paste":
      currentPrompt = status.prompt;
      $("stage-label").textContent = "⏸️ Waiting for your paste…";
      show("progress", "paste");
      if (status.paste_error) showPasteError(status.paste_error);
      break;

    case "cutting":
      $("stage-label").textContent = "✂️ " + (status.message || "Cutting clips…");
      show("progress");
      break;

    case "done":
      if (!resultsRendered) {
        renderResults(status.clips);
        loadPlatforms();
        resultsRendered = true;
      }
      updateUploadStatus(status.clips);
      show("results");
      // keep polling only while uploads are in flight
      if (!anyUploading(status.clips) && pollTimer) {
        clearInterval(pollTimer);
        pollTimer = null;
      }
      break;

    case "error":
      clearInterval(pollTimer);
      pollTimer = null;
      $("error-message").textContent = status.error || "Unknown error — check the terminal.";
      show("progress", "error");
      break;
  }
}

function appendLog(log) {
  if (!log || log.length <= lastLogLength) return;
  const el = $("log");
  const cursorLine = el.querySelector(".cursor-line");
  for (const entry of log.slice(lastLogLength)) {
    const line = document.createElement("div");
    line.className = "log-line";
    line.innerHTML =
      `<span class="log-time">${entry.t}</span>` +
      `<span class="log-prompt">$</span>${escapeHtml(entry.msg)}`;
    el.insertBefore(line, cursorLine);
  }
  lastLogLength = log.length;
  el.scrollTop = el.scrollHeight;
}

// ---------------------------------------------------------------- paste step

$("copy-prompt-btn").addEventListener("click", async () => {
  // Prefer the browser clipboard (works even if pyperclip failed server-side)
  if (currentPrompt) {
    try {
      await navigator.clipboard.writeText(currentPrompt);
      flash($("copy-prompt-btn"), "Copied ✓");
      return;
    } catch { /* fall through to server-side copy */ }
  }
  await fetch("/api/copy_prompt", { method: "POST" });
  flash($("copy-prompt-btn"), "Copied ✓");
});

$("show-prompt-btn").addEventListener("click", () => {
  const pre = $("prompt-preview");
  pre.textContent = currentPrompt || "(no prompt yet)";
  pre.classList.toggle("hidden");
});

$("continue-btn").addEventListener("click", async () => {
  const text = $("response-box").value;
  $("continue-btn").disabled = true;
  hidePasteError();
  try {
    const res = await fetch("/api/response", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    const data = await res.json();
    if (!res.ok) {
      showPasteError(data.error || "Couldn't parse that — try again.");
    }
  } catch (err) {
    showPasteError("Request failed: " + err.message);
  }
  $("continue-btn").disabled = false;
});

function showPasteError(msg) {
  const el = $("paste-error");
  el.textContent = msg;
  el.classList.remove("hidden");
}
function hidePasteError() {
  $("paste-error").classList.add("hidden");
}

function flash(btn, text) {
  const orig = btn.textContent;
  btn.textContent = text;
  setTimeout(() => (btn.textContent = orig), 1500);
}

// ---------------------------------------------------------------- results

function renderResults(clips) {
  const grid = $("results-grid");
  grid.innerHTML = "";
  clips.forEach((clip, idx) => {
    const card = document.createElement("div");
    card.className = "clip-card";

    const fmt = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

    const scoreBadge = (clip.virality_score !== null && clip.virality_score !== undefined)
      ? `<span class="score-badge">🔥 ${clip.virality_score}/10</span>` : "";
    const whyLine = clip.why
      ? `<p class="clip-why">${escapeHtml(clip.why)}</p>` : "";

    card.innerHTML = `
      <video controls preload="metadata" src="/output/${encodeURIComponent(clip.file)}"></video>
      <div class="clip-body">
        <p class="clip-time">${fmt(clip.start)} – ${fmt(clip.end)} ${scoreBadge}</p>
        <h3>${escapeHtml(clip.yt_title)}</h3>
        ${whyLine}
        <div class="field">
          <label>IG caption</label>
          <p>${escapeHtml(clip.ig_caption)}</p>
          <button class="copy-mini" data-copy="${escapeAttr(clip.ig_caption)}">copy</button>
        </div>
        <div class="field">
          <label>TikTok caption</label>
          <p>${escapeHtml(clip.tt_caption)}</p>
          <button class="copy-mini" data-copy="${escapeAttr(clip.tt_caption)}">copy</button>
        </div>
        <div class="field">
          <label>YT description</label>
          <p>${escapeHtml(clip.yt_description)}</p>
          <button class="copy-mini" data-copy="${escapeAttr(clip.yt_description)}">copy</button>
        </div>
        <a class="download-btn" href="/output/${encodeURIComponent(clip.file)}" download>⬇ Download</a>
        <button class="upload-one" data-idx="${idx}">🚀 Upload this clip</button>
        <div class="upload-status" data-idx="${idx}"></div>
      </div>`;
    grid.appendChild(card);
  });

  grid.querySelectorAll(".upload-one").forEach((btn) => {
    btn.addEventListener("click", () => startUpload(parseInt(btn.dataset.idx, 10)));
  });

  grid.querySelectorAll(".copy-mini").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await navigator.clipboard.writeText(btn.dataset.copy);
      flash(btn, "✓");
    });
  });
}

function escapeHtml(s) {
  const div = document.createElement("div");
  div.textContent = s || "";
  return div.innerHTML;
}
function escapeAttr(s) {
  return (s || "").replace(/&/g, "&amp;").replace(/"/g, "&quot;")
    .replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

// ---------------------------------------------------------------- uploads

const PF_LABEL = { youtube: "YouTube", instagram: "Instagram", tiktok: "TikTok" };
let platformsConfigured = {};

async function loadPlatforms() {
  try {
    const res = await fetch("/api/platforms");
    platformsConfigured = await res.json();
  } catch {
    platformsConfigured = {};
  }
  document.querySelectorAll(".pf-state").forEach((el) => {
    const ok = platformsConfigured[el.dataset.pf];
    el.textContent = ok ? "✓" : "not set up";
    el.classList.toggle("pf-ok", !!ok);
  });
  document.querySelectorAll(".pf-check").forEach((cb) => {
    const ok = platformsConfigured[cb.value];
    cb.disabled = !ok;
    cb.checked = !!ok;
  });
}

function selectedPlatforms() {
  return [...document.querySelectorAll(".pf-check:checked")].map((cb) => cb.value);
}

async function startUpload(clipIndex) {
  const platforms = selectedPlatforms();
  if (!platforms.length) {
    alert("No platforms selected (or none configured yet — see SETUP_UPLOADS.md).");
    return;
  }
  await fetch("/api/upload", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ clip_index: clipIndex, platforms }),
  });
  if (!pollTimer) startPolling(); // resume polling to track upload progress
}

$("upload-all-btn").addEventListener("click", () => startUpload(-1));

function anyUploading(clips) {
  return (clips || []).some((c) =>
    Object.values(c.uploads || {}).some((u) => u.state === "uploading"));
}

function updateUploadStatus(clips) {
  (clips || []).forEach((clip, idx) => {
    const box = document.querySelector(`.upload-status[data-idx="${idx}"]`);
    if (!box) return;
    box.innerHTML = Object.entries(clip.uploads || {}).map(([pf, u]) => {
      const cls = { uploading: "u-busy", done: "u-done", error: "u-err" }[u.state] || "";
      let detail = "";
      if (u.state === "done" && /^https?:/.test(u.detail)) {
        detail = ` <a href="${escapeAttr(u.detail)}" target="_blank">view</a>`;
      } else if (u.state === "error") {
        detail = `<span class="u-detail">${escapeHtml(u.detail)}</span>`;
      }
      const icon = { uploading: "⏳", done: "✅", error: "❌" }[u.state] || "";
      return `<div class="u-row ${cls}">${icon} ${PF_LABEL[pf] || pf}${detail}</div>`;
    }).join("");
  });
}

// ---------------------------------------------------------------- restart

async function reset() {
  await fetch("/api/reset", { method: "POST" });
  location.reload();
}
$("restart-btn").addEventListener("click", reset);
$("new-video-btn").addEventListener("click", reset);

// On load: resume an in-flight job if the page was refreshed mid-run
poll().then(() => {
  if (!pollTimer) startPolling();
});

// ==================================================================
// Lyric video mode — separate job/state, mirrors the clip pipeline's
// upload -> progress -> (review) -> results flow above.
// ==================================================================

const lyricSections = {
  upload: $("lyric-upload-section"),
  progress: $("lyric-progress-section"),
  review: $("lyric-review-section"),
  error: $("lyric-error-section"),
  results: $("lyric-results-section"),
};

function showLyric(...names) {
  for (const [name, el] of Object.entries(lyricSections)) {
    el.classList.toggle("hidden", !names.includes(name));
  }
}

$("mode-clip-btn").addEventListener("click", () => setMode("clip"));
$("mode-lyric-btn").addEventListener("click", () => setMode("lyric"));

function setMode(mode) {
  $("clip-app").classList.toggle("hidden", mode !== "clip");
  $("lyric-app").classList.toggle("hidden", mode !== "lyric");
  $("mode-clip-btn").classList.toggle("active", mode === "clip");
  $("mode-lyric-btn").classList.toggle("active", mode === "lyric");
}

// ---------------------------------------------------------- lyric upload UI

let lyricSelectedFile = null;
let lyricImageFile = null;
let lyricPollTimer = null;
let lyricLastLogLength = 0;
let lyricResultsRendered = false;

const lyricDropzone = $("lyric-dropzone");
const lyricFileInput = $("lyric-file-input");

lyricDropzone.addEventListener("click", () => lyricFileInput.click());
lyricDropzone.addEventListener("dragover", (e) => {
  e.preventDefault();
  lyricDropzone.classList.add("dragging");
});
lyricDropzone.addEventListener("dragleave", () => lyricDropzone.classList.remove("dragging"));
lyricDropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  lyricDropzone.classList.remove("dragging");
  if (e.dataTransfer.files.length) setLyricFile(e.dataTransfer.files[0]);
});
lyricFileInput.addEventListener("change", () => {
  if (lyricFileInput.files.length) setLyricFile(lyricFileInput.files[0]);
});

function setLyricFile(file) {
  if (!/\.mp3$/i.test(file.name)) {
    $("lyric-file-name").textContent = "That doesn't look like an .mp3 — pick an audio file.";
    return;
  }
  lyricSelectedFile = file;
  $("lyric-file-name").textContent =
    `${file.name} (${(file.size / 1024 / 1024).toFixed(1)} MB)`;
  $("lyric-process-btn").disabled = false;
}

$("lyric-image-input").addEventListener("change", () => {
  lyricImageFile = $("lyric-image-input").files[0] || null;
});

function updateLyricBackgroundRows() {
  const bg = document.querySelector('input[name="lyric-background"]:checked')?.value;
  $("lyric-color-row").classList.toggle("hidden", !(bg === "solid" || bg === "gradient"));
  $("lyric-image-row").classList.toggle("hidden", !(bg === "image" || bg === "image_blurred"));
}
document.querySelectorAll('input[name="lyric-background"]').forEach((el) => {
  el.addEventListener("change", updateLyricBackgroundRows);
});
updateLyricBackgroundRows();

$("lyric-process-btn").addEventListener("click", async () => {
  if (!lyricSelectedFile) return;
  const background = document.querySelector('input[name="lyric-background"]:checked')?.value || "solid";
  if ((background === "image" || background === "image_blurred") && !lyricImageFile) {
    $("lyric-file-name").textContent = "This background style needs an image — choose one above.";
    return;
  }

  $("lyric-process-btn").disabled = true;
  $("lyric-process-btn").textContent = "Uploading…";

  const form = new FormData();
  form.append("mp3", lyricSelectedFile);
  form.append("background", background);
  form.append("bg_color", $("lyric-bg-color").value.replace("#", ""));
  if (lyricImageFile) form.append("image", lyricImageFile);

  try {
    const res = await fetch("/api/lyricvideo/process", { method: "POST", body: form });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Upload failed");
    lyricLastLogLength = 0;
    startLyricPolling();
  } catch (err) {
    $("lyric-file-name").textContent = "Upload failed: " + err.message;
    $("lyric-process-btn").disabled = false;
  }
  $("lyric-process-btn").textContent = "Process";
});

// ---------------------------------------------------------------- polling

function startLyricPolling() {
  if (lyricPollTimer) clearInterval(lyricPollTimer);
  lyricPollTimer = setInterval(pollLyric, 1000);
  pollLyric();
}

async function pollLyric() {
  let status;
  try {
    const res = await fetch("/api/lyricvideo/status");
    status = await res.json();
  } catch {
    return;
  }
  renderLyric(status);
}

function renderLyric(status) {
  appendLyricLog(status.log);

  switch (status.stage) {
    case "idle":
      showLyric("upload");
      break;

    case "transcribing":
      $("lyric-stage-label").textContent = "🎙️ " + (status.message || "Transcribing…");
      showLyric("progress");
      break;

    case "awaiting_review":
      if (status.transcript_text !== null && !$("lyric-transcript-box").value) {
        $("lyric-transcript-box").value = status.transcript_text;
      }
      $("lyric-stage-label").textContent = "⏸️ Waiting for your review…";
      showLyric("progress", "review");
      clearInterval(lyricPollTimer);
      lyricPollTimer = null;
      break;

    case "rendering":
      $("lyric-stage-label").textContent = "🎬 " + (status.message || "Rendering…");
      showLyric("progress");
      break;

    case "done":
      if (!lyricResultsRendered) {
        renderLyricResults(status.out_file);
        lyricResultsRendered = true;
      }
      showLyric("results");
      clearInterval(lyricPollTimer);
      lyricPollTimer = null;
      break;

    case "error":
      clearInterval(lyricPollTimer);
      lyricPollTimer = null;
      $("lyric-error-message").textContent = status.error || "Unknown error — check the terminal.";
      showLyric("progress", "error");
      break;
  }
}

function appendLyricLog(log) {
  if (!log || log.length <= lyricLastLogLength) return;
  const el = $("lyric-log");
  const cursorLine = el.querySelector(".cursor-line");
  for (const entry of log.slice(lyricLastLogLength)) {
    const line = document.createElement("div");
    line.className = "log-line";
    line.innerHTML =
      `<span class="log-time">${entry.t}</span>` +
      `<span class="log-prompt">$</span>${escapeHtml(entry.msg)}`;
    el.insertBefore(line, cursorLine);
  }
  lyricLastLogLength = log.length;
  el.scrollTop = el.scrollHeight;
}

// ---------------------------------------------------------------- review step

$("lyric-render-btn").addEventListener("click", async () => {
  const text = $("lyric-transcript-box").value;
  $("lyric-render-btn").disabled = true;
  try {
    await fetch("/api/lyricvideo/review", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    startLyricPolling();
  } finally {
    $("lyric-render-btn").disabled = false;
  }
});

// ---------------------------------------------------------------- results

function renderLyricResults(outFile) {
  const grid = $("lyric-results-grid");
  grid.innerHTML = `
    <div class="clip-card">
      <video controls preload="metadata" src="/output/${encodeURIComponent(outFile)}"></video>
      <div class="clip-body">
        <a class="download-btn" href="/output/${encodeURIComponent(outFile)}" download>⬇ Download</a>
      </div>
    </div>`;
}

// ---------------------------------------------------------------- restart

async function resetLyric() {
  await fetch("/api/lyricvideo/reset", { method: "POST" });
  lyricResultsRendered = false;
  lyricLastLogLength = 0;
  lyricSelectedFile = null;
  lyricImageFile = null;
  location.reload();
}
$("lyric-restart-btn").addEventListener("click", resetLyric);
$("lyric-new-btn").addEventListener("click", resetLyric);

// On load: resume an in-flight lyric job if the page was refreshed mid-run
pollLyric().then(() => {
  if (!lyricPollTimer) startLyricPolling();
});
