(() => {
  const TARGET_SAMPLE_RATE = 16000;
  const CHUNK_SAMPLES = 4000; // 250 ms at 16 kHz
  const PAGE_SIZE = 10;
  const QUIET_RMS_THRESHOLD = 0.008;
  const QUIET_HINT_MS = 3000;
  const LANG_LABELS = {
    auto: "Auto",
    en: "English (en)",
    hi: "Hindi (hi)",
    kn: "Kannada (kn)",
    hinglish: "Hinglish",
  };

  const WORKLET_SOURCE = `
    class PcmCaptureProcessor extends AudioWorkletProcessor {
      process(inputs) {
        const channel = inputs[0] && inputs[0][0];
        if (channel && channel.length) {
          this.port.postMessage(channel.slice(0));
        }
        return true;
      }
    }
    registerProcessor("pcm-capture-processor", PcmCaptureProcessor);
  `;

  // State
  const state = {
    isRecording: false,
    ws: null,
    wsRetryCount: 0,
    wsRetryTimer: null,
    audioCtx: null,
    mediaStream: null,
    sourceNode: null,
    processorNode: null,
    workletUrl: null,
    pcmQueue: [],
    pcmQueuedSamples: 0,
    timerInterval: null,
    startedAtMs: 0,
    lowLevelSinceMs: null,
    confirmedText: "",
    partialText: "",
    page: 1,
    total: 0,
    search: "",
    language: "",
    pendingDeleteId: null,
    searchDebounceTimer: null,
  };

  // DOM elements
  const wsStatusEl = document.getElementById("ws-status");
  const errorBanner = document.getElementById("error-banner");
  const errorBannerText = document.getElementById("error-banner-text");
  const errorBannerClose = document.getElementById("error-banner-close");

  const recordBtn = document.getElementById("record-btn");
  const recordBtnLabel = document.getElementById("record-btn-label");
  const recLanguageEl = document.getElementById("rec-language");
  const timerEl = document.getElementById("timer");
  const detectedLangEl = document.getElementById("detected-lang");
  const meterTrack = document.getElementById("meter-track");
  const meterFill = document.getElementById("meter-fill");
  const micQuietHint = document.getElementById("mic-quiet-hint");

  const confirmedEl = document.getElementById("confirmed-text");
  const partialEl = document.getElementById("partial-text");
  const placeholderEl = document.getElementById("transcript-placeholder");
  const copyLiveBtn = document.getElementById("copy-live-btn");

  const addForm = document.getElementById("add-form");
  const addTextEl = document.getElementById("add-text");
  const addLangEl = document.getElementById("add-language");
  const addDurationEl = document.getElementById("add-duration");
  const addSubmitBtn = document.getElementById("add-submit-btn");

  const searchInput = document.getElementById("search-input");
  const filterLanguage = document.getElementById("filter-language");
  const historyLoading = document.getElementById("history-loading");
  const historyEmpty = document.getElementById("history-empty");
  const historyTableWrap = document.getElementById("history-table-wrap");
  const historyTbody = document.getElementById("history-tbody");
  const paginationEl = document.getElementById("pagination");
  const prevPageBtn = document.getElementById("prev-page-btn");
  const nextPageBtn = document.getElementById("next-page-btn");
  const pageInfoEl = document.getElementById("page-info");

  const editModal = document.getElementById("edit-modal");
  const editForm = document.getElementById("edit-form");
  const editIdEl = document.getElementById("edit-id");
  const editTextEl = document.getElementById("edit-text");
  const editLangEl = document.getElementById("edit-language");
  const editSaveBtn = document.getElementById("edit-save-btn");
  const editCloseBtn = document.getElementById("edit-close-btn");
  const editCancelBtn = document.getElementById("edit-cancel-btn");

  const deleteModal = document.getElementById("delete-modal");
  const deleteConfirmBtn = document.getElementById("delete-confirm-btn");
  const deleteCloseBtn = document.getElementById("delete-close-btn");
  const deleteCancelBtn = document.getElementById("delete-cancel-btn");

  const toastContainer = document.getElementById("toast-container");

  // Utilities
  function showToast(message, isError = false) {
    const el = document.createElement("div");
    el.className = isError ? "toast toast-error" : "toast";
    el.textContent = message;
    toastContainer.appendChild(el);
    setTimeout(() => el.remove(), 2800);
  }

  function showError(message) {
    errorBannerText.textContent = message;
    errorBanner.classList.remove("hidden");
  }

  function hideError() {
    errorBanner.classList.add("hidden");
  }

  function formatDuration(seconds) {
    const secs = Number(seconds) || 0;
    return `${secs.toFixed(1)}s`;
  }

  function formatTimer(ms) {
    const totalSec = Math.max(0, Math.floor(ms / 1000));
    const mm = String(Math.floor(totalSec / 60)).padStart(2, "0");
    const ss = String(totalSec % 60).padStart(2, "0");
    return `${mm}:${ss}`;
  }

  function formatDate(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "—";
    return d.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  async function copyText(text) {
    if (!text) return;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const tmp = document.createElement("textarea");
        tmp.value = text;
        tmp.style.position = "fixed";
        tmp.style.opacity = "0";
        document.body.appendChild(tmp);
        tmp.select();
        document.execCommand("copy");
        tmp.remove();
      }
      showToast("Copied to clipboard");
    } catch {
      showToast("Could not copy text", true);
    }
  }

  async function apiFetch(url, options = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    if (!res.ok) {
      let detail = `Request failed (${res.status})`;
      try {
        const body = await res.json();
        if (typeof body.detail === "string") detail = body.detail;
      } catch {
        // Keep HTTP status fallback
      }
      throw new Error(detail);
    }
    if (res.status === 204) return null;
    return res.json();
  }

  // Transcript display
  function renderTranscript() {
    confirmedEl.textContent = state.confirmedText;
    partialEl.textContent =
      state.confirmedText && state.partialText
        ? ` ${state.partialText}`
        : state.partialText;

    const hasAny = Boolean(state.confirmedText || state.partialText);
    placeholderEl.classList.toggle("hidden", hasAny);
    copyLiveBtn.hidden = !state.confirmedText;
  }

  // WebSocket management with auto-retry
  function setWsStatus(status, label) {
    wsStatusEl.className = `status-pill status-${status}`;
    wsStatusEl.textContent = label;
  }

  function wsUrl() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${location.host}/ws/transcribe`;
  }

  function connectWebSocket() {
    if (
      state.ws &&
      (state.ws.readyState === WebSocket.OPEN ||
        state.ws.readyState === WebSocket.CONNECTING)
    ) {
      return;
    }

    setWsStatus("connecting", "Connecting…");
    const ws = new WebSocket(wsUrl());
    ws.binaryType = "arraybuffer";
    state.ws = ws;

    ws.onopen = () => {
      state.wsRetryCount = 0;
      setWsStatus("connected", "Connected");
      if (state.isRecording) {
        ws.send(JSON.stringify({ type: "start", language: recLanguageEl.value }));
      }
    };

    ws.onmessage = (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch {
        return;
      }

      if (msg.type === "language" && msg.code) {
        const label = LANG_LABELS[msg.code] || msg.code;
        detectedLangEl.textContent = `Locked: ${label}`;
        detectedLangEl.classList.remove("hidden");
      } else if (msg.type === "partial") {
        state.partialText = msg.text || "";
        renderTranscript();
      } else if (msg.type === "final") {
        if (msg.text) {
          state.confirmedText = state.confirmedText
            ? `${state.confirmedText}\n${msg.text}`
            : msg.text;
        }
        state.partialText = "";
        renderTranscript();

        if (msg.id) {
          showToast("Saved");
          state.page = 1;
          loadHistory();
        } else if (state.isRecording === false) {
          showToast("No speech detected");
        }

        if (state.isRecording) {
          // Server finalized (e.g. 5-min session cap)
          cleanupCapture();
        }
      } else if (msg.type === "error") {
        showError(msg.detail || "Transcription error");
      }
    };

    ws.onclose = () => {
      if (state.ws !== ws) return;
      state.ws = null;
      scheduleReconnect();
    };

    ws.onerror = () => {
      // onclose handles retry
    };
  }

  function scheduleReconnect() {
    if (state.wsRetryTimer) return;
    const delay = Math.min(10000, 1000 * 2 ** state.wsRetryCount);
    state.wsRetryCount += 1;
    setWsStatus("disconnected", `Reconnecting in ${Math.round(delay / 1000)}s…`);
    state.wsRetryTimer = setTimeout(() => {
      state.wsRetryTimer = null;
      connectWebSocket();
    }, delay);
  }

  function waitForSocketOpen(timeoutMs = 5000) {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      return Promise.resolve();
    }
    if (state.wsRetryTimer) {
      clearTimeout(state.wsRetryTimer);
      state.wsRetryTimer = null;
    }
    connectWebSocket();

    return new Promise((resolve, reject) => {
      const ws = state.ws;
      const timer = setTimeout(() => {
        reject(new Error("Could not connect to transcription server."));
      }, timeoutMs);

      const onOpen = () => {
        clearTimeout(timer);
        ws.removeEventListener("error", onErr);
        resolve();
      };
      const onErr = () => {
        clearTimeout(timer);
        ws.removeEventListener("open", onOpen);
        reject(new Error("WebSocket connection failed."));
      };

      ws.addEventListener("open", onOpen, { once: true });
      ws.addEventListener("error", onErr, { once: true });
    });
  }

  // Audio downsampling (low-pass filter + bin average) & PCM16 streaming
  function downsampleTo16k(floatSamples, inputRate) {
    if (inputRate === TARGET_SAMPLE_RATE) {
      return floatSamples;
    }
    // Simple 3-tap anti-alias low-pass pass before bin averaging.
    const filtered = new Float32Array(floatSamples.length);
    for (let i = 0; i < floatSamples.length; i += 1) {
      const prev = i > 0 ? floatSamples[i - 1] : floatSamples[i];
      const next = i + 1 < floatSamples.length ? floatSamples[i + 1] : floatSamples[i];
      filtered[i] = 0.25 * prev + 0.5 * floatSamples[i] + 0.25 * next;
    }

    const ratio = inputRate / TARGET_SAMPLE_RATE;
    const outLength = Math.floor(filtered.length / ratio);
    const out = new Float32Array(outLength);

    let offset = 0;
    for (let i = 0; i < outLength; i += 1) {
      const nextOffset = Math.min(
        filtered.length,
        Math.round((i + 1) * ratio)
      );
      let sum = 0;
      let count = 0;
      for (let j = offset; j < nextOffset; j += 1) {
        sum += filtered[j];
        count += 1;
      }
      out[i] = count > 0 ? sum / count : 0;
      offset = nextOffset;
    }
    return out;
  }

  function floatToPcm16(floatSamples) {
    const pcm = new Int16Array(floatSamples.length);
    for (let i = 0; i < floatSamples.length; i += 1) {
      const s = Math.max(-1, Math.min(1, floatSamples[i]));
      pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    return pcm;
  }

  function updateMeter(floatSamples) {
    let sumSq = 0;
    for (let i = 0; i < floatSamples.length; i += 1) {
      sumSq += floatSamples[i] * floatSamples[i];
    }
    const rms = Math.sqrt(sumSq / (floatSamples.length || 1));
    const pct = Math.min(100, Math.round(rms * 380));
    meterFill.style.width = `${pct}%`;
    meterTrack.setAttribute("aria-valuenow", String(pct));

    const now = Date.now();
    if (rms < QUIET_RMS_THRESHOLD) {
      if (state.lowLevelSinceMs === null) {
        state.lowLevelSinceMs = now;
      } else if (now - state.lowLevelSinceMs >= QUIET_HINT_MS) {
        micQuietHint.classList.remove("hidden");
      }
    } else {
      state.lowLevelSinceMs = null;
      micQuietHint.classList.add("hidden");
    }
  }

  function flushPcmQueue(force = false) {
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) return;

    while (
      state.pcmQueuedSamples >= CHUNK_SAMPLES ||
      (force && state.pcmQueuedSamples > 0)
    ) {
      const take = force
        ? state.pcmQueuedSamples
        : Math.min(CHUNK_SAMPLES, state.pcmQueuedSamples);
      const merged = new Int16Array(take);
      let written = 0;

      while (written < take && state.pcmQueue.length > 0) {
        const head = state.pcmQueue[0];
        const needed = take - written;
        if (head.length <= needed) {
          merged.set(head, written);
          written += head.length;
          state.pcmQueue.shift();
        } else {
          merged.set(head.subarray(0, needed), written);
          state.pcmQueue[0] = head.subarray(needed);
          written += needed;
        }
      }
      state.pcmQueuedSamples -= written;
      state.ws.send(merged.buffer);
    }
  }

  function handleAudioFrame(floatSamples, inputRate) {
    if (!state.isRecording) return;
    updateMeter(floatSamples);
    const downsampled = downsampleTo16k(floatSamples, inputRate);
    if (downsampled.length === 0) return;

    const pcm16 = floatToPcm16(downsampled);
    state.pcmQueue.push(pcm16);
    state.pcmQueuedSamples += pcm16.length;
    flushPcmQueue(false);
  }

  async function startRecording() {
    hideError();
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showError("Microphone capture is not supported in this browser.");
      return;
    }

    recordBtn.disabled = true;
    try {
      await waitForSocketOpen();

      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
          channelCount: 1,
        },
      });

      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      const ctx = new AudioCtx();
      if (ctx.state === "suspended") {
        await ctx.resume();
      }

      const source = ctx.createMediaStreamSource(stream);
      let processor;
      let workletUrl = null;

      if (ctx.audioWorklet && typeof AudioWorkletNode !== "undefined") {
        try {
          const blob = new Blob([WORKLET_SOURCE], {
            type: "application/javascript",
          });
          workletUrl = URL.createObjectURL(blob);
          await ctx.audioWorklet.addModule(workletUrl);
          processor = new AudioWorkletNode(ctx, "pcm-capture-processor");
          processor.port.onmessage = (e) => {
            handleAudioFrame(e.data, ctx.sampleRate);
          };
          source.connect(processor);
          // Connect to destination via silent gain so browsers keep pulling audio
          const silentGain = ctx.createGain();
          silentGain.gain.value = 0;
          processor.connect(silentGain);
          silentGain.connect(ctx.destination);
        } catch {
          if (workletUrl) URL.revokeObjectURL(workletUrl);
          workletUrl = null;
          processor = null;
        }
      }

      if (!processor) {
        // ScriptProcessor fallback for older browsers
        processor = ctx.createScriptProcessor(4096, 1, 1);
        processor.onaudioprocess = (e) => {
          handleAudioFrame(e.inputBuffer.getChannelData(0), ctx.sampleRate);
        };
        source.connect(processor);
        processor.connect(ctx.destination);
      }

      state.mediaStream = stream;
      state.audioCtx = ctx;
      state.sourceNode = source;
      state.processorNode = processor;
      state.workletUrl = workletUrl;
      state.pcmQueue = [];
      state.pcmQueuedSamples = 0;
      state.partialText = "";
      state.lowLevelSinceMs = null;
      micQuietHint.classList.add("hidden");
      detectedLangEl.classList.add("hidden");
      detectedLangEl.textContent = "";
      state.isRecording = true;

      state.ws.send(
        JSON.stringify({ type: "start", language: recLanguageEl.value })
      );

      state.startedAtMs = Date.now();
      timerEl.textContent = "00:00";
      state.timerInterval = setInterval(() => {
        timerEl.textContent = formatTimer(Date.now() - state.startedAtMs);
      }, 500);

      recordBtn.classList.add("recording");
      recordBtn.setAttribute("aria-pressed", "true");
      recordBtnLabel.textContent = "Stop Recording";
      recLanguageEl.disabled = true;
    } catch (err) {
      cleanupCapture();
      if (
        err &&
        (err.name === "NotAllowedError" || err.name === "PermissionDeniedError")
      ) {
        showError(
          "Microphone permission was denied. Please allow microphone access in your browser settings and try again."
        );
      } else if (err && err.name === "NotFoundError") {
        showError("No microphone was found on this device.");
      } else {
        showError((err && err.message) || "Unable to start recording.");
      }
    } finally {
      recordBtn.disabled = false;
    }
  }

  function cleanupCapture() {
    state.isRecording = false;
    if (state.timerInterval) {
      clearInterval(state.timerInterval);
      state.timerInterval = null;
    }
    if (state.processorNode) {
      state.processorNode.disconnect();
      state.processorNode = null;
    }
    if (state.sourceNode) {
      state.sourceNode.disconnect();
      state.sourceNode = null;
    }
    if (state.mediaStream) {
      state.mediaStream.getTracks().forEach((t) => t.stop());
      state.mediaStream = null;
    }
    if (state.audioCtx) {
      state.audioCtx.close().catch(() => {});
      state.audioCtx = null;
    }
    if (state.workletUrl) {
      URL.revokeObjectURL(state.workletUrl);
      state.workletUrl = null;
    }
    state.lowLevelSinceMs = null;
    micQuietHint.classList.add("hidden");
    meterFill.style.width = "0%";
    meterTrack.setAttribute("aria-valuenow", "0");
    recordBtn.classList.remove("recording");
    recordBtn.setAttribute("aria-pressed", "false");
    recordBtnLabel.textContent = "Start Recording";
    recLanguageEl.disabled = false;
  }

  function stopRecording() {
    flushPcmQueue(true);
    cleanupCapture();
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify({ type: "stop" }));
    }
  }

  recordBtn.addEventListener("click", () => {
    if (state.isRecording) {
      stopRecording();
    } else {
      startRecording();
    }
  });

  copyLiveBtn.addEventListener("click", () => copyText(state.confirmedText));
  errorBannerClose.addEventListener("click", hideError);

  // History CRUD
  async function loadHistory() {
    historyLoading.classList.remove("hidden");
    historyEmpty.classList.add("hidden");
    historyTableWrap.classList.add("hidden");
    paginationEl.classList.add("hidden");

    const params = new URLSearchParams({
      page: String(state.page),
      page_size: String(PAGE_SIZE),
    });
    if (state.search.trim()) params.set("search", state.search.trim());
    if (state.language) params.set("language", state.language);

    try {
      const data = await apiFetch(`/api/transcriptions?${params.toString()}`);
      state.total = data.total;
      renderHistoryRows(data.items);
      renderPagination(data.total, data.page, data.page_size);
    } catch (err) {
      showError(err.message || "Failed to load transcription history.");
    } finally {
      historyLoading.classList.add("hidden");
    }
  }

  function renderHistoryRows(items) {
    historyTbody.innerHTML = "";
    if (!items || items.length === 0) {
      historyEmpty.classList.remove("hidden");
      return;
    }

    historyTableWrap.classList.remove("hidden");

    for (const item of items) {
      const tr = document.createElement("tr");

      const textTd = document.createElement("td");
      textTd.className = "cell-text";
      textTd.textContent = item.text;

      const langTd = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = "lang-badge";
      badge.textContent = item.language;
      langTd.appendChild(badge);

      const durTd = document.createElement("td");
      durTd.textContent = formatDuration(item.duration_seconds);

      const dateTd = document.createElement("td");
      dateTd.textContent = formatDate(item.created_at);

      const actionsTd = document.createElement("td");
      actionsTd.className = "col-actions";
      const group = document.createElement("div");
      group.className = "action-group";

      const copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "btn btn-ghost btn-sm";
      copyBtn.textContent = "Copy";
      copyBtn.setAttribute("aria-label", `Copy transcription ${item.id}`);
      copyBtn.addEventListener("click", () => copyText(item.text));

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "btn btn-ghost btn-sm";
      editBtn.textContent = "Edit";
      editBtn.setAttribute("aria-label", `Edit transcription ${item.id}`);
      editBtn.addEventListener("click", () => openEditModal(item));

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-ghost btn-sm btn-danger-outline";
      delBtn.textContent = "Delete";
      delBtn.setAttribute("aria-label", `Delete transcription ${item.id}`);
      delBtn.addEventListener("click", () => openDeleteModal(item.id));

      group.append(copyBtn, editBtn, delBtn);
      actionsTd.appendChild(group);

      tr.append(textTd, langTd, durTd, dateTd, actionsTd);
      historyTbody.appendChild(tr);
    }
  }

  function renderPagination(total, page, pageSize) {
    const totalPages = Math.max(1, Math.ceil(total / pageSize));
    if (total === 0) return;

    paginationEl.classList.remove("hidden");
    pageInfoEl.textContent = `Page ${page} of ${totalPages} (${total} total)`;
    prevPageBtn.disabled = page <= 1;
    nextPageBtn.disabled = page >= totalPages;
  }

  prevPageBtn.addEventListener("click", () => {
    if (state.page > 1) {
      state.page -= 1;
      loadHistory();
    }
  });

  nextPageBtn.addEventListener("click", () => {
    const totalPages = Math.max(1, Math.ceil(state.total / PAGE_SIZE));
    if (state.page < totalPages) {
      state.page += 1;
      loadHistory();
    }
  });

  searchInput.addEventListener("input", () => {
    clearTimeout(state.searchDebounceTimer);
    state.searchDebounceTimer = setTimeout(() => {
      state.search = searchInput.value;
      state.page = 1;
      loadHistory();
    }, 300);
  });

  filterLanguage.addEventListener("change", () => {
    state.language = filterLanguage.value;
    state.page = 1;
    loadHistory();
  });

  // Manual Add Form
  addForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    hideError();
    const text = addTextEl.value.trim();
    if (!text) {
      showError("Please enter transcription text before saving.");
      addTextEl.focus();
      return;
    }

    addSubmitBtn.disabled = true;
    try {
      await apiFetch("/api/transcriptions", {
        method: "POST",
        body: JSON.stringify({
          text,
          language: addLangEl.value,
          duration_seconds: Math.max(0, Number(addDurationEl.value) || 0),
        }),
      });
      addTextEl.value = "";
      addDurationEl.value = "0";
      showToast("Saved");
      state.page = 1;
      await loadHistory();
    } catch (err) {
      showError(err.message || "Failed to save transcription.");
    } finally {
      addSubmitBtn.disabled = false;
    }
  });

  // Edit Modal
  function openEditModal(item) {
    editIdEl.value = String(item.id);
    editTextEl.value = item.text;
    if ([...editLangEl.options].some((opt) => opt.value === item.language)) {
      editLangEl.value = item.language;
    } else {
      const opt = document.createElement("option");
      opt.value = item.language;
      opt.textContent = item.language;
      editLangEl.appendChild(opt);
      editLangEl.value = item.language;
    }
    editModal.classList.remove("hidden");
    editTextEl.focus();
  }

  function closeEditModal() {
    editModal.classList.add("hidden");
  }

  editForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = editTextEl.value.trim();
    if (!text) {
      showToast("Text cannot be empty", true);
      return;
    }

    editSaveBtn.disabled = true;
    try {
      await apiFetch(`/api/transcriptions/${editIdEl.value}`, {
        method: "PUT",
        body: JSON.stringify({ text, language: editLangEl.value }),
      });
      closeEditModal();
      showToast("Updated");
      await loadHistory();
    } catch (err) {
      showError(err.message || "Failed to update transcription.");
    } finally {
      editSaveBtn.disabled = false;
    }
  });

  editCloseBtn.addEventListener("click", closeEditModal);
  editCancelBtn.addEventListener("click", closeEditModal);
  editModal.addEventListener("click", (e) => {
    if (e.target === editModal) closeEditModal();
  });

  // Delete Modal
  function openDeleteModal(id) {
    state.pendingDeleteId = id;
    deleteModal.classList.remove("hidden");
    deleteConfirmBtn.focus();
  }

  function closeDeleteModal() {
    state.pendingDeleteId = null;
    deleteModal.classList.add("hidden");
  }

  deleteConfirmBtn.addEventListener("click", async () => {
    if (!state.pendingDeleteId) return;
    deleteConfirmBtn.disabled = true;
    try {
      await apiFetch(`/api/transcriptions/${state.pendingDeleteId}`, {
        method: "DELETE",
      });
      closeDeleteModal();
      showToast("Deleted");
      if (historyTbody.children.length === 1 && state.page > 1) {
        state.page -= 1;
      }
      await loadHistory();
    } catch (err) {
      showError(err.message || "Failed to delete transcription.");
    } finally {
      deleteConfirmBtn.disabled = false;
    }
  });

  deleteCloseBtn.addEventListener("click", closeDeleteModal);
  deleteCancelBtn.addEventListener("click", closeDeleteModal);
  deleteModal.addEventListener("click", (e) => {
    if (e.target === deleteModal) closeDeleteModal();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!editModal.classList.contains("hidden")) closeEditModal();
      if (!deleteModal.classList.contains("hidden")) closeDeleteModal();
    }
  });

  // Init
  renderTranscript();
  connectWebSocket();
  loadHistory();
})();
