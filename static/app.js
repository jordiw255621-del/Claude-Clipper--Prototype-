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
      $("stage-label").textContent = "🎙️ Transcribing…";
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
      clearInterval(pollTimer);
      pollTimer = null;
      renderResults(status.clips);
      show("results");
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
  for (const entry of log.slice(lastLogLength)) {
    const line = document.createElement("div");
    line.className = "log-line";
    line.textContent = `[${entry.t}] ${entry.msg}`;
    el.appendChild(line);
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
  for (const clip of clips) {
    const card = document.createElement("div");
    card.className = "clip-card";

    const fmt = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

    card.innerHTML = `
      <video controls preload="metadata" src="/output/${encodeURIComponent(clip.file)}"></video>
      <div class="clip-body">
        <p class="clip-time">${fmt(clip.start)} – ${fmt(clip.end)}</p>
        <h3>${escapeHtml(clip.yt_title)}</h3>
        <div class="field">
          <label>IG caption</label>
          <p>${escapeHtml(clip.ig_caption)}</p>
          <button class="copy-mini" data-copy="${escapeAttr(clip.ig_caption)}">copy</button>
        </div>
        <div class="field">
          <label>YT description</label>
          <p>${escapeHtml(clip.yt_description)}</p>
          <button class="copy-mini" data-copy="${escapeAttr(clip.yt_description)}">copy</button>
        </div>
        <a class="download-btn" href="/output/${encodeURIComponent(clip.file)}" download>⬇ Download</a>
      </div>`;
    grid.appendChild(card);
  }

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
