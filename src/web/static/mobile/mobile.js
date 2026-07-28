(() => {
  "use strict";

  const phaseOrder = ["validating", "downloading", "lyrics_review", "aligning", "segment_review", "matching", "selecting", "reviewing", "composing", "muxing", "completed"];
  const terminal = new Set(["completed", "failed", "cancelled"]);
  const appTabs = ["creation", "tasks", "works", "profile"];
  const activeTabStorageKey = "cutpilot.mobile.activeTab";
  const seenWorkStorageKey = "cutpilot.mobile.seenWork";
  const state = {
    token: localStorage.getItem("cutpilot.mobile.token") || "",
    activeTab: "creation",
    completedTaskNoticeId: "",
    system: null,
    candidate: null,
    taskId: null,
    taskStatus: null,
    pollTimer: null,
    videoUrl: "",
    browsePayload: null,
    selectedDirectory: "",
    librarySources: [],
    selectedSources: new Set(),
    candidateLimit: 30,
    lyricsReview: null,
    lyricsReviewSelection: null,
    lyricsReviewAutoOpenedFor: null,
    segmentReview: null,
    segmentStart: 0,
    segmentEnd: 0,
    segmentStartLyricIndex: null,
    segmentEndLyricIndex: null,
    segmentSelectionStage: "start",
    segmentReviewBusy: false,
    segmentCommitPayload: null,
    segmentCommitTaskId: null,
    segmentReviewAutoOpenedFor: null,
    segmentReviewReturnFocus: null,
    review: null,
    lyricIndex: 0,
    candidateIndexes: {},
    reviewAutoOpenedFor: null,
    reviewVideoUrl: "",
    reviewVideoPlaybackUrl: "",
    gesture: null,
    lastTap: null,
    lastTouchLockAt: 0,
    lockBusy: false,
    deleteBusy: false,
    bulkSelectBusy: false,
    reviewCommitBusy: false,
    autoplayBlocked: false,
    reviewHistoryActive: false,
    reviewReturnFocus: null,
    reducedMotion: window.matchMedia("(prefers-reduced-motion: reduce)").matches,
  };
  const $ = (id) => document.getElementById(id);
  const DEFAULT_CANDIDATE_LIMIT = 30;
  const MIN_CANDIDATE_LIMIT = 1;
  const MAX_CANDIDATE_LIMIT = 30;
  const candidateLimitStorageKey = "cutpilot.mobile.candidateLimit";
  const librarySourcesStorageKey = "cutpilot.mobile.materialSources.v1";
  const REVIEW_VIDEO_CACHE_LINE_COUNT = 5;
  const REVIEW_VIDEO_CACHE_LIMIT = MAX_CANDIDATE_LIMIT * REVIEW_VIDEO_CACHE_LINE_COUNT;
  const REVIEW_VIDEO_MEMORY_PRELOAD_CONCURRENCY = 12;
  const REVIEW_VIDEO_NATIVE_MAX_ITEM_BYTES = 1024 * 1024 * 1024;
  const REVIEW_VIDEO_NATIVE_MAX_TOTAL_BYTES = 8 * 1024 * 1024 * 1024;
  const REVIEW_VIDEO_MAX_ITEM_BYTES = 48 * 1024 * 1024;
  const REVIEW_VIDEO_MAX_TOTAL_BYTES = 96 * 1024 * 1024;
  const REVIEW_VIDEO_WINDOW_MAX_RETRY_ATTEMPTS = 4;
  const REVIEW_VIDEO_PRELOAD_TIMEOUT_MS = 45000;
  const REVIEW_LONG_PRESS_MS = 460;
  const REVIEW_FAST_PLAYBACK_RATE = 2;
  const reviewVideoCache = new Map();
  const reviewVideoPreloads = new Map();
  const activeReviewVideoPreloads = new Set();
  const reviewVideoPreloadFailures = new Map();
  let desiredReviewVideoUrls = new Set();
  let reviewVideoWindowSignature = "";
  let reviewVideoWindowRetryTimer = null;
  let reviewVideoWindowRetryCount = 0;
  let reviewVideoWindowDegraded = false;
  let reviewVideoWindowDegradedReason = "";
  let reviewCacheTaskId = null;
  let nativeReviewCacheSignature = "";
  let nativeReviewCacheCompatibilityWarned = false;
  const clearedNativeReviewCacheTasks = new Set();
  const nativeReviewCacheClearRetries = new Map();
  let nativeReviewCacheUrls = [];
  let nativeReviewCacheSources = new Map();
  let nativeReviewCacheStatus = null;
  let nativeReviewCacheStatusTimer = null;
  let nativeReviewCacheRetryTimer = null;
  let nativeReviewCachePriorityTimer = null;
  let nativeReviewCacheRetryCount = 0;
  let nativeReviewCacheReadyTaskId = null;
  let nativeReviewCacheFailureTaskId = null;
  let nativeReviewCacheFailureMessage = "";
  let nativeReviewCacheUnsupportedTaskId = null;
  let pendingReviewOpenTaskId = null;
  let pendingCandidateVideoRetry = null;
  let reviewLoadPromise = null;
  let reviewLoadTaskId = null;
  let reviewLoadShouldOpen = false;
  let transportReconnectPromise = null;
  let reviewMetadataDbPromise = null;
  const REVIEW_METADATA_DB_NAME = "cutpilot-mobile-review-metadata";
  const REVIEW_METADATA_DB_VERSION = 1;
  const REVIEW_METADATA_STORE = "reviews";
  const GET_RETRY_DELAYS_MS = [900, 1800, 3600];
  const lyricGraphemeSegmenter = typeof Intl.Segmenter === "function"
    ? new Intl.Segmenter("zh-CN", { granularity: "grapheme" })
    : null;

  function lyricCharacters(text) {
    return lyricGraphemeSegmenter
      ? [...lyricGraphemeSegmenter.segment(String(text || ""))].map((item) => item.segment)
      : Array.from(String(text || ""));
  }

  function wait(milliseconds) {
    return new Promise((resolve) => setTimeout(resolve, milliseconds));
  }

  function requestNativeTransportReconnect() {
    if (transportReconnectPromise) return transportReconnectPromise;
    if (typeof window.CutPilotApp?.reconnectTransport !== "function") {
      return Promise.resolve(false);
    }
    transportReconnectPromise = new Promise((resolve) => {
      let settled = false;
      const finish = (result) => {
        if (settled) return;
        settled = true;
        clearTimeout(timeout);
        window.removeEventListener("cutpilot:transport-reconnect", onResult);
        resolve(Boolean(result));
      };
      const onResult = (event) => finish(event.detail?.ok);
      const timeout = setTimeout(() => finish(false), 18000);
      window.addEventListener("cutpilot:transport-reconnect", onResult);
      try {
        if (window.CutPilotApp.reconnectTransport() === false) finish(false);
      } catch (_) {
        finish(false);
      }
    }).finally(() => {
      transportReconnectPromise = null;
    });
    return transportReconnectPromise;
  }

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (state.token) headers.set("X-Mobile-Token", state.token);
    const method = String(options.method || "GET").toUpperCase();
    let response;
    let lastNetworkError;
    const attempts = method === "GET" ? GET_RETRY_DELAYS_MS.length + 1 : 1;
    for (let attempt = 0; attempt < attempts; attempt += 1) {
      try {
        response = await fetch(path, { ...options, headers });
        lastNetworkError = null;
        break;
      } catch (error) {
        lastNetworkError = error;
        if (!(error instanceof TypeError) || attempt >= attempts - 1) throw error;
        if (attempt === 0) {
          const reconnected = await requestNativeTransportReconnect();
          if (reconnected) continue;
        }
        await wait(GET_RETRY_DELAYS_MS[attempt]);
      }
    }
    if (!response) throw lastNetworkError || new TypeError("Failed to fetch");
    let payload = {};
    try { payload = await response.json(); } catch (_) { payload = {}; }
    if (!response.ok) {
      const detail = payload.detail;
      const message = Array.isArray(detail)
        ? detail.map((item) => item.msg || String(item)).join("；")
        : detail || payload.error || `请求失败（HTTP ${response.status}）`;
      const error = new Error(message);
      error.status = response.status;
      throw error;
    }
    return payload;
  }

  function openReviewMetadataDb() {
    if (reviewMetadataDbPromise) return reviewMetadataDbPromise;
    if (!window.indexedDB) return Promise.resolve(null);
    reviewMetadataDbPromise = new Promise((resolve) => {
      const request = indexedDB.open(REVIEW_METADATA_DB_NAME, REVIEW_METADATA_DB_VERSION);
      request.onupgradeneeded = () => {
        const db = request.result;
        if (!db.objectStoreNames.contains(REVIEW_METADATA_STORE)) {
          db.createObjectStore(REVIEW_METADATA_STORE, { keyPath: "taskId" });
        }
      };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => resolve(null);
      request.onblocked = () => resolve(null);
    });
    return reviewMetadataDbPromise;
  }

  async function loadPersistedReviewPayload(taskId) {
    const db = await openReviewMetadataDb();
    if (!db || !taskId) return null;
    return new Promise((resolve) => {
      try {
        const request = db.transaction(REVIEW_METADATA_STORE, "readonly")
          .objectStore(REVIEW_METADATA_STORE)
          .get(String(taskId));
        request.onsuccess = () => {
          const record = request.result;
          const payload = record?.payload;
          resolve(
            payload
              && String(payload.task_id || "") === String(taskId)
              && Array.isArray(payload.lines)
              && payload.lines.length
              ? payload
              : null
          );
        };
        request.onerror = () => resolve(null);
      } catch (_) {
        resolve(null);
      }
    });
  }

  async function persistReviewPayload(taskId, payload) {
    if (!taskId || !payload || !Array.isArray(payload.lines) || !payload.lines.length) return false;
    const db = await openReviewMetadataDb();
    if (!db) return false;
    return new Promise((resolve) => {
      try {
        const transaction = db.transaction(REVIEW_METADATA_STORE, "readwrite");
        transaction.objectStore(REVIEW_METADATA_STORE).put({
          taskId: String(taskId),
          payload,
          savedAt: Date.now(),
        });
        transaction.oncomplete = () => resolve(true);
        transaction.onerror = () => resolve(false);
        transaction.onabort = () => resolve(false);
      } catch (_) {
        resolve(false);
      }
    });
  }

  async function deletePersistedReviewPayload(taskId) {
    if (!taskId) return false;
    const db = await openReviewMetadataDb();
    if (!db) return false;
    return new Promise((resolve) => {
      try {
        const transaction = db.transaction(REVIEW_METADATA_STORE, "readwrite");
        transaction.objectStore(REVIEW_METADATA_STORE).delete(String(taskId));
        transaction.oncomplete = () => resolve(true);
        transaction.onerror = () => resolve(false);
        transaction.onabort = () => resolve(false);
      } catch (_) {
        resolve(false);
      }
    });
  }

  function setBusy(button, busy, busyLabel, idleLabel) {
    button.disabled = busy;
    button.textContent = busy ? busyLabel : idleLabel;
  }

  let toastTimer = null;

  function hideToast() {
    const node = $("toast");
    clearTimeout(toastTimer);
    toastTimer = null;
    node.hidden = true;
  }

  function toast(message) {
    const node = $("toast");
    const text = String(message || "");
    if (!node.hidden && node.dataset.message === text) return;
    $("toast-message").textContent = text;
    node.dataset.message = text;
    node.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(hideToast, 3000);
  }

  function nativeSettings() {
    if (window.CutPilotApp && typeof window.CutPilotApp.openSettings === "function") {
      window.CutPilotApp.openSettings();
    } else {
      toast("请在 APP 连接页修改电脑地址");
    }
  }

  function setWorksTabBadge(visible) {
    const badge = $("works-tab-badge");
    const tab = $("works-tab");
    badge.hidden = !visible;
    tab.setAttribute("aria-label", visible ? "作品，有新成片" : "作品");
  }

  function acknowledgeCompletedWork(taskId = state.completedTaskNoticeId) {
    if (taskId) localStorage.setItem(seenWorkStorageKey, String(taskId));
    state.completedTaskNoticeId = "";
    setWorksTabBadge(false);
  }

  function notifyCompletedWork(task) {
    const taskId = String(task.task_id || state.taskId || task.final_video_url || "");
    if (!taskId) return;
    if (state.activeTab === "works") {
      acknowledgeCompletedWork(taskId);
      return;
    }
    if (localStorage.getItem(seenWorkStorageKey) === taskId) return;
    state.completedTaskNoticeId = taskId;
    setWorksTabBadge(true);
  }

  function activateTab(tabName, options = {}) {
    const name = appTabs.includes(tabName) ? tabName : "creation";
    const { focusTab = false, persist = true, scrollToTop = false } = options;
    document.querySelectorAll("[data-app-tab]").forEach((tab) => {
      const selected = tab.dataset.appTab === name;
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
    });
    document.querySelectorAll("[data-tab-panel]").forEach((panel) => {
      panel.hidden = panel.dataset.tabPanel !== name;
    });
    state.activeTab = name;
    if (persist) localStorage.setItem(activeTabStorageKey, name);
    if (name === "works") acknowledgeCompletedWork();
    if (focusTab) document.querySelector(`[data-app-tab="${name}"]`)?.focus({ preventScroll: true });
    if (scrollToTop) {
      window.scrollTo({ top: 0, behavior: state.reducedMotion ? "auto" : "smooth" });
    }
  }

  function handleTabKeydown(event) {
    const currentIndex = appTabs.indexOf(event.currentTarget.dataset.appTab);
    let nextIndex = currentIndex;
    if (event.key === "ArrowRight") nextIndex = (currentIndex + 1) % appTabs.length;
    else if (event.key === "ArrowLeft") nextIndex = (currentIndex - 1 + appTabs.length) % appTabs.length;
    else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = appTabs.length - 1;
    else return;
    event.preventDefault();
    activateTab(appTabs[nextIndex], { focusTab: true, scrollToTop: true });
  }

  function initializeTabs() {
    const stored = localStorage.getItem(activeTabStorageKey);
    activateTab(appTabs.includes(stored) ? stored : "creation", { persist: false });
  }

  function syncWorkstationStatus(system) {
    state.system = system;
    const serverName = String(system?.server_name || "已连接的工作站");
    $("connection-chip").lastChild.textContent = `已连接 · ${serverName}`;
    $("profile-connection-chip").lastChild.textContent = "已连接";
    $("workstation-name").textContent = serverName;
  }

  async function pair() {
    const button = $("pair-button");
    const error = $("pair-error");
    state.token = $("pair-token").value.trim();
    error.hidden = true;
    setBusy(button, true, "正在验证…", "连接工作站");
    try {
      const system = await api("/api/mobile/system");
      localStorage.setItem("cutpilot.mobile.token", state.token);
      syncWorkstationStatus(system);
      $("pair-screen").hidden = true;
      $("main-content").hidden = false;
      $("app-tabs").hidden = false;
      await Promise.all([restoreLatest(), loadRecent(), restoreLibrarySelection()]);
    } catch (err) {
      error.textContent = err.status === 401 ? "连接验证失败，请重启电脑端服务后重试。" : `连接失败：${err.message}`;
      error.hidden = false;
      error.focus();
    } finally {
      setBusy(button, false, "正在验证…", "连接工作站");
    }
  }

  async function searchSongs(event) {
    event.preventDefault();
    const button = $("search-button");
    const feedback = $("song-feedback");
    const query = $("song-query").value.trim();
    if (!query) {
      feedback.textContent = "请先填写歌曲名。";
      $("song-query").focus();
      return;
    }
    state.candidate = null;
    updateLaunchState();
    $("song-results").replaceChildren();
    feedback.textContent = "正在搜索远端歌曲与歌词…";
    setBusy(button, true, "搜索中…", "搜索");
    const form = new FormData();
    form.set("query", query);
    form.set("artist", $("song-artist").value.trim());
    form.set("source", $("song-source").value);
    form.set("limit", "12");
    form.set("timeout", "30");
    try {
      const payload = await api("/api/song/search", { method: "POST", body: form });
      renderSongs(payload.items || []);
      const errors = Object.keys(payload.errors || {}).length;
      feedback.textContent = payload.items && payload.items.length
        ? `找到 ${payload.items.length} 个版本${errors ? `，${errors} 个音乐源暂不可用` : ""}。`
        : "没有找到结果，请尝试精简关键词或切换音乐源。";
    } catch (err) {
      feedback.textContent = `搜索失败：${err.message}`;
    } finally {
      setBusy(button, false, "搜索中…", "搜索");
    }
  }

  function renderSongs(items) {
    const root = $("song-results");
    root.replaceChildren();
    items.forEach((item, index) => {
      const label = document.createElement("label");
      label.className = "song-card";
      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "song-candidate";
      radio.value = String(index);
      radio.setAttribute("aria-label", `选择 ${item.name}，${item.artist}`);
      const copy = document.createElement("span");
      const name = document.createElement("b");
      name.textContent = item.name || "未命名歌曲";
      const artist = document.createElement("small");
      artist.textContent = item.artist || "未知歌手";
      copy.append(name, artist);
      const source = document.createElement("span");
      source.className = "source-tag";
      source.textContent = item.source_label || item.source;
      radio.addEventListener("change", () => {
        state.candidate = item;
        updateLaunchState();
      });
      label.append(radio, copy, source);
      root.append(label);
    });
  }

  function normalizeCandidateLimit(value) {
    const parsed = Number.parseInt(String(value ?? ""), 10);
    if (!Number.isFinite(parsed)) return DEFAULT_CANDIDATE_LIMIT;
    return Math.max(MIN_CANDIDATE_LIMIT, Math.min(MAX_CANDIDATE_LIMIT, parsed));
  }

  function setCandidateLimit(value, { persist = true } = {}) {
    state.candidateLimit = normalizeCandidateLimit(value);
    $("candidate-limit").value = String(state.candidateLimit);
    if (persist) localStorage.setItem(candidateLimitStorageKey, String(state.candidateLimit));
    updateLaunchState();
  }

  function persistedLibrarySourceIds() {
    try {
      const parsed = JSON.parse(localStorage.getItem(librarySourcesStorageKey) || "[]");
      return Array.isArray(parsed) ? parsed.map((value) => String(value || "")).filter(Boolean) : [];
    } catch (_) {
      return [];
    }
  }

  function persistLibrarySourceIds() {
    localStorage.setItem(
      librarySourcesStorageKey,
      JSON.stringify([...state.selectedSources])
    );
  }

  function updateLibrarySourceSummary() {
    const total = state.librarySources.length;
    const selected = state.selectedSources.size;
    $("source-count").textContent = !total
      ? "默认素材库中没有可用视频"
      : selected
        ? `已选择 ${selected}/${total} 个素材分类`
        : `共 ${total} 个素材分类，请至少选择一个`;
    $("select-all-sources").disabled = !total || selected === total;
    $("clear-sources").disabled = selected === 0;
  }

  function renderLibrarySources() {
    const root = $("library-sources");
    root.replaceChildren();
    root.setAttribute("aria-busy", "false");
    if (!state.librarySources.length) {
      const empty = document.createElement("p");
      empty.className = "library-source-empty";
      empty.textContent = "没有发现可用的素材子文件夹";
      root.append(empty);
      updateLibrarySourceSummary();
      return;
    }
    for (const source of state.librarySources) {
      const label = document.createElement("label");
      label.className = "library-source-option";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.value = source.id;
      checkbox.checked = state.selectedSources.has(source.id);
      checkbox.setAttribute("aria-label", `使用素材分类 ${source.name}`);
      checkbox.addEventListener("change", () => {
        if (checkbox.checked) state.selectedSources.add(source.id);
        else state.selectedSources.delete(source.id);
        persistLibrarySourceIds();
        updateLibrarySourceSummary();
        updateLaunchState();
      });
      const name = document.createElement("span");
      name.textContent = source.name;
      label.append(checkbox, name);
      root.append(label);
    }
    updateLibrarySourceSummary();
  }

  function selectLibrarySources(selectAll) {
    state.selectedSources = selectAll
      ? new Set(state.librarySources.map((source) => source.id))
      : new Set();
    persistLibrarySourceIds();
    renderLibrarySources();
    updateLaunchState();
  }

  async function restoreLibrarySelection() {
    try {
      const payload = await api("/api/mobile/library/default");
      state.selectedDirectory = String(payload.path || "");
      const sources = Array.isArray(payload.available_libraries)
        ? payload.available_libraries
        : Array.isArray(payload.selected_libraries) ? payload.selected_libraries : [];
      state.librarySources = sources.map((id) => ({
        id: String(id),
        name: String(id) === "." ? "根目录视频" : String(id),
      }));
      const available = new Set(state.librarySources.map((source) => source.id));
      state.selectedSources = new Set(
        persistedLibrarySourceIds().filter((id) => available.has(id))
      );
      $("video-library").value = state.selectedDirectory;
      renderLibrarySources();
      $("library-auto-status").lastChild.textContent = sources.length
        ? "素材库已锁定"
        : "素材库不可用";
    } catch (error) {
      state.selectedDirectory = "";
      state.librarySources = [];
      state.selectedSources = new Set();
      renderLibrarySources();
      $("source-count").textContent = `默认素材库读取失败：${error.message}`;
      $("library-auto-status").lastChild.textContent = "等待电脑素材库";
    }
    updateLaunchState();
  }

  function updateLaunchState() {
    const ready = Boolean(state.candidate && state.selectedDirectory && state.selectedSources.size);
    $("start-workflow").disabled = !ready;
    if (!state.candidate) {
      $("selection-summary").textContent = "请先选择歌曲版本和素材分类。";
    } else if (!state.selectedDirectory) {
      $("selection-summary").textContent = `${state.candidate.name} · 正在准备默认素材库`;
    } else if (!state.selectedSources.size) {
      $("selection-summary").textContent = `${state.candidate.name} · 请至少选择一个素材分类`;
    } else {
      $("selection-summary").textContent = `${state.candidate.name} · 已选择 ${state.selectedSources.size} 个素材分类 · 每段 ${state.candidateLimit} 个候选`;
    }
  }

  async function startWorkflow() {
    if (!state.candidate || !state.selectedDirectory || !state.selectedSources.size) return;
    const button = $("start-workflow");
    setBusy(button, true, "正在提交…", "生成候选");
    try {
      const payload = {
        query: state.candidate.name,
        artist: state.candidate.artist,
        source: state.candidate.source,
        song_id: state.candidate.song_id,
        video_library_dir: state.selectedDirectory,
        selected_libraries: [...state.selectedSources],
        candidate_limit: state.candidateLimit,
        review_lyric_segments: true,
        timeout: 60,
      };
      const task = await api("/api/mobile/workflows/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (state.taskId && state.taskId !== task.task_id) {
        releaseReviewVideoCache({ clearNative: true, taskId: state.taskId });
      }
      state.taskId = task.task_id;
      state.review = null;
      state.candidateIndexes = {};
      state.lyricsReview = null;
      state.lyricsReviewSelection = null;
      state.lyricsReviewAutoOpenedFor = null;
      state.segmentReview = null;
      state.segmentStart = 0;
      state.segmentEnd = 0;
      state.segmentStartLyricIndex = null;
      state.segmentEndLyricIndex = null;
      state.segmentSelectionStage = "start";
      state.segmentCommitPayload = null;
      state.segmentCommitTaskId = null;
      state.segmentReviewAutoOpenedFor = null;
      state.reviewAutoOpenedFor = null;
      renderTask(task);
      startPolling();
      activateTab("tasks", { scrollToTop: true });
    } catch (err) {
      toast(`无法启动：${err.message}`);
    } finally {
      setBusy(button, false, "正在提交…", "生成候选");
      updateLaunchState();
    }
  }

  function startPolling() {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
    if (["awaiting_review", "awaiting_segment_review"].includes(state.taskStatus)) return;
    state.pollTimer = setInterval(refreshTask, 1800);
    refreshTask();
  }

  async function refreshTask() {
    if (!state.taskId) return;
    try {
      const task = await api(`/api/mobile/workflows/${encodeURIComponent(state.taskId)}`);
      renderTask(task);
      if (terminal.has(task.status)) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        loadRecent();
      }
    } catch (err) {
      toast(`进度刷新失败：${err.message}`);
    }
  }

  function renderTask(task) {
    const incomingTaskId = task.task_id || state.taskId;
    if (state.taskId && incomingTaskId && state.taskId !== incomingTaskId) {
      releaseReviewVideoCache({ clearNative: true, taskId: state.taskId });
      state.review = null;
      state.segmentReview = null;
      state.segmentStartLyricIndex = null;
      state.segmentEndLyricIndex = null;
      state.segmentSelectionStage = "start";
      state.segmentCommitPayload = null;
      state.segmentCommitTaskId = null;
      state.segmentReviewAutoOpenedFor = null;
    }
    state.taskId = incomingTaskId;
    state.taskStatus = task.status || null;
    if (["awaiting_review", "awaiting_segment_review"].includes(task.status) && state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
    const reachedPostReview = terminal.has(task.status)
      || ["composing", "muxing", "completed"].includes(String(task.phase || ""));
    if (incomingTaskId && task.status !== "awaiting_review" && reachedPostReview
      && String(reviewCacheTaskId || "") === String(incomingTaskId || "")) {
      releaseReviewVideoCache({ clearNative: true, taskId: incomingTaskId });
    } else if (incomingTaskId && task.status !== "awaiting_review" && reachedPostReview
      && typeof window.CutPilotApp?.clearReviewVideoCache === "function"
      && !clearedNativeReviewCacheTasks.has(String(incomingTaskId))) {
      clearNativeReviewCacheTask(String(incomingTaskId));
    }
    $("task-empty").hidden = true;
    $("task-panel").hidden = false;
    const progress = Math.max(0, Math.min(100, Number(task.progress_percent || (task.status === "completed" ? 100 : 0))));
    $("progress-value").textContent = `${Math.round(progress)}%`;
    $("progress-bar").style.width = `${progress}%`;
    $("task-message").textContent = task.message || "正在处理";
    const currentIndex = phaseOrder.indexOf(task.phase);
    document.querySelectorAll("#phase-rail li").forEach((node) => {
      const index = phaseOrder.indexOf(node.dataset.phase);
      node.classList.toggle("done", task.status === "completed" || (currentIndex >= 0 && index < currentIndex));
      node.classList.toggle("active", !terminal.has(task.status) && (
        node.dataset.phase === task.phase || (task.phase === "selecting" && node.dataset.phase === "matching")
      ));
    });
    $("cancel-workflow").hidden = terminal.has(task.status);
    $("open-lyrics-review").hidden = task.status !== "awaiting_lyrics_review";
    $("open-segment-review").hidden = task.status !== "awaiting_segment_review";
    syncReviewCacheTaskUi(task.status);
    $("task-logs").textContent = (task.logs || []).join("\n") || "暂无日志";
    if (task.status === "awaiting_lyrics_review" && state.lyricsReviewAutoOpenedFor !== task.task_id) {
      state.lyricsReviewAutoOpenedFor = task.task_id;
      toast("短句已自动划分，请先确认歌词断句");
      if (navigator.vibrate) navigator.vibrate([60, 40, 80]);
      loadLyricsReview(true);
    } else if (task.status !== "awaiting_lyrics_review" && !$("lyrics-review-screen").hidden) {
      closeLyricsReview();
    }
    if (task.status === "awaiting_segment_review"
      && state.segmentReviewAutoOpenedFor !== task.task_id) {
      state.segmentReviewAutoOpenedFor = task.task_id;
      toast("歌词时间已对齐，请选择本次成片使用的开头和结尾");
      if (navigator.vibrate) navigator.vibrate([55, 35, 80]);
      loadSegmentReview(true);
    } else if (task.status !== "awaiting_segment_review" && !$("segment-review-screen").hidden) {
      closeSegmentReview();
    }
    if (task.status === "awaiting_review" && state.reviewAutoOpenedFor !== task.task_id) {
      state.reviewAutoOpenedFor = task.task_id;
      toast("候选视频已就绪，请逐句确认");
      if (navigator.vibrate) navigator.vibrate([80, 60, 120]);
      loadReview(true);
    }
    if (task.status === "failed") {
      closeLyricsReview();
      closeSegmentReview();
      closeReview();
      toast(`任务失败：${task.message || "请查看日志"}`);
    }
    if (task.status === "cancelled") {
      closeLyricsReview();
      closeSegmentReview();
      closeReview();
      toast("任务已停止");
    }
    if (task.status === "completed" && task.final_video_url) showResult(task);
    if (terminal.has(task.status)) {
      releaseReviewVideoCache({ clearNative: true, taskId: incomingTaskId });
    }
  }

  async function loadLyricsReview(open = true) {
    if (!state.taskId) return false;
    try {
      const payload = await api(`/api/mobile/workflows/${encodeURIComponent(state.taskId)}/lyrics-review`);
      state.lyricsReview = {
        ...payload,
        lines: (payload.lines || []).map((line) => ({
          ...line,
          segments: [...(line.segments || [])],
        })),
      };
      state.lyricsReviewSelection = null;
      renderLyricsReview();
      if (open) openLyricsReview();
      return true;
    } catch (err) {
      toast(`歌词断句读取失败：${err.message}`);
      return false;
    }
  }

  function renderLyricsReview() {
    const payload = state.lyricsReview || { lines: [] };
    const song = payload.song || {};
    $("lyrics-review-song").textContent = [song.name, song.artist].filter(Boolean).join(" · ") || "只调整同一原始歌词行内的分隔位置。";
    const root = $("lyrics-review-lines");
    const previousScrollTop = root.scrollTop;
    root.replaceChildren();
    (payload.lines || []).forEach((line) => {
      const row = document.createElement("article");
      row.className = "lyrics-review-row";
      const header = document.createElement("div");
      header.className = "lyrics-review-row-header";
      const title = document.createElement("b");
      title.textContent = `原始行 ${line.original_line_num}`;
      const time = document.createElement("span");
      time.textContent = `${Number(line.start_time || 0).toFixed(1)}s — ${Number(line.end_time || 0).toFixed(1)}s`;
      header.append(title, time);
      const original = document.createElement("p");
      original.className = "lyrics-review-original";
      original.textContent = `原词：${line.original_text || ""}`;
      const track = document.createElement("div");
      track.className = "lyrics-segment-track";
      track.setAttribute("role", "listbox");
      track.setAttribute("aria-label", `原始行 ${line.original_line_num} 的短句`);
      (line.segments || []).forEach((segment, segmentIndex) => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "lyrics-segment-chip";
        chip.dataset.originalLineNum = String(line.original_line_num);
        chip.dataset.segmentIndex = String(segmentIndex);
        chip.setAttribute("role", "option");
        chip.setAttribute("aria-label", `第 ${line.original_line_num} 行第 ${segmentIndex + 1} 个短句：${segment}`);
        const ordinal = document.createElement("small");
        ordinal.textContent = String(segmentIndex + 1).padStart(2, "0");
        const text = document.createElement("b");
        text.textContent = segment;
        chip.append(ordinal, text);
        chip.addEventListener("click", () => selectLyricsReviewSegment(line.original_line_num, segmentIndex));
        track.append(chip);
      });
      row.append(header, original, track);
      root.append(row);
    });
    root.scrollTop = previousScrollTop;
    updateLyricsReviewSelection();
  }

  function selectedLyricsReviewSegment() {
    const selected = state.lyricsReviewSelection;
    if (!selected || !state.lyricsReview) return null;
    const line = state.lyricsReview.lines.find(
      (item) => Number(item.original_line_num) === Number(selected.originalLineNum)
    );
    const segment = line?.segments?.[selected.segmentIndex];
    return line && segment !== undefined ? { line, segment, index: selected.segmentIndex } : null;
  }

  function selectLyricsReviewSegment(originalLineNum, segmentIndex) {
    state.lyricsReviewSelection = {
      originalLineNum: Number(originalLineNum),
      segmentIndex: Number(segmentIndex),
    };
    $("lyrics-review-error").hidden = true;
    updateLyricsReviewSelection();
    if (navigator.vibrate) navigator.vibrate(12);
  }

  function lyricSegmentSplitParts(text) {
    const characters = lyricCharacters(text);
    if (characters.length < 2) return null;
    const trailingPunctuation = /^[\s,，。.!！?？、;；:：…~～—\-"'“”‘’()（）\[\]【】《》<>〈〉]+$/;
    let splitIndex = characters.length - 1;
    while (splitIndex > 0 && trailingPunctuation.test(characters[splitIndex])) {
      splitIndex -= 1;
    }
    if (splitIndex <= 0) return null;
    return {
      left: characters.slice(0, splitIndex).join(""),
      right: characters.slice(splitIndex).join(""),
    };
  }

  function updateLyricsReviewSelection() {
    const selected = selectedLyricsReviewSegment();
    document.querySelectorAll(".lyrics-segment-chip").forEach((chip) => {
      const active = Boolean(selected)
        && Number(chip.dataset.originalLineNum) === Number(selected.line.original_line_num)
        && Number(chip.dataset.segmentIndex) === selected.index;
      chip.classList.toggle("selected", active);
      chip.setAttribute("aria-selected", String(active));
    });
    $("lyrics-review-selected").textContent = selected
      ? `已选「${selected.segment}」· 调整它与左右短句的边界`
      : "先点选需要调整的短句";
    $("move-first-to-previous").disabled = !selected || selected.index <= 0;
    $("move-last-to-next").disabled = !selected || selected.index >= selected.line.segments.length - 1;
    $("split-lyrics-segment").disabled = !selected
      || selected.line.segments.length >= 80
      || !lyricSegmentSplitParts(selected.segment);
  }

  function splitLyricsReviewSegment() {
    const selected = selectedLyricsReviewSegment();
    const split = selected ? lyricSegmentSplitParts(selected.segment) : null;
    if (!selected || !split || selected.line.segments.length >= 80) return;
    selected.line.segments[selected.index] = split.left;
    selected.line.segments.splice(selected.index + 1, 0, split.right);
    $("lyrics-review-error").hidden = true;
    renderLyricsReview();
    $("lyrics-review-selected").textContent = `已新增下一句「${split.right}」· 可继续把末字移到下一句`;
    requestAnimationFrame(() => {
      const current = state.lyricsReviewSelection;
      const activeChip = [...document.querySelectorAll(".lyrics-segment-chip")].find((chip) => (
        Number(chip.dataset.originalLineNum) === Number(current?.originalLineNum)
        && Number(chip.dataset.segmentIndex) === Number(current?.segmentIndex)
      ));
      activeChip?.focus({ preventScroll: true });
      activeChip?.scrollIntoView({ block: "nearest", inline: "nearest" });
    });
    if (navigator.vibrate) navigator.vibrate(16);
  }

  function shiftLyricsReviewCharacter(direction) {
    const selected = selectedLyricsReviewSegment();
    if (!selected) return;
    const segments = selected.line.segments;
    const index = selected.index;
    const characters = lyricCharacters(selected.segment);
    let announcement = "";
    if (direction === "previous" && index > 0) {
      const moved = characters.shift();
      segments[index - 1] += moved;
      announcement = `已将「${moved}」移到上一句`;
      if (characters.length) {
        segments[index] = characters.join("");
      } else {
        segments.splice(index, 1);
        state.lyricsReviewSelection.segmentIndex = index - 1;
      }
    } else if (direction === "next" && index < segments.length - 1) {
      const moved = characters.pop();
      segments[index + 1] = `${moved}${segments[index + 1]}`;
      announcement = `已将「${moved}」移到下一句`;
      if (characters.length) {
        segments[index] = characters.join("");
      } else {
        segments.splice(index, 1);
        state.lyricsReviewSelection.segmentIndex = index;
      }
    } else {
      return;
    }
    $("lyrics-review-error").hidden = true;
    renderLyricsReview();
    const currentSelection = selectedLyricsReviewSegment();
    $("lyrics-review-selected").textContent = currentSelection
      ? `${announcement} · 当前「${currentSelection.segment}」`
      : announcement;
    requestAnimationFrame(() => {
      const current = state.lyricsReviewSelection;
      const activeChip = [...document.querySelectorAll(".lyrics-segment-chip")].find((chip) => (
        Number(chip.dataset.originalLineNum) === Number(current?.originalLineNum)
        && Number(chip.dataset.segmentIndex) === Number(current?.segmentIndex)
      ));
      activeChip?.focus({ preventScroll: true });
      activeChip?.scrollIntoView({ block: "nearest", inline: "nearest" });
    });
    if (navigator.vibrate) navigator.vibrate(16);
  }

  function setLyricsReviewBackgroundInert(inert) {
    [$("main-content"), document.querySelector(".topbar"), $("app-tabs")].forEach((node) => {
      if (node) node.inert = inert;
    });
  }

  function openLyricsReview() {
    if (!state.lyricsReview) {
      loadLyricsReview(true);
      return;
    }
    const screen = $("lyrics-review-screen");
    if (!$("review-screen").hidden) closeReview({ skipHistory: true });
    screen.hidden = false;
    document.documentElement.classList.add("modal-open");
    document.body.classList.add("modal-open");
    setLyricsReviewBackgroundInert(true);
    requestAnimationFrame(() => screen.querySelector(".lyrics-segment-chip")?.focus({ preventScroll: true }));
  }

  function closeLyricsReview() {
    const screen = $("lyrics-review-screen");
    if (screen.hidden) return;
    screen.hidden = true;
    document.documentElement.classList.remove("modal-open");
    document.body.classList.remove("modal-open");
    setLyricsReviewBackgroundInert(false);
    requestAnimationFrame(() => {
      if (!$("open-lyrics-review").hidden) $("open-lyrics-review").focus({ preventScroll: true });
    });
  }

  async function confirmLyricsReview() {
    if (!state.taskId) return;
    const button = $("confirm-lyrics-review");
    const error = $("lyrics-review-error");
    const lines = (state.lyricsReview?.lines || []).map((line) => ({
      original_line_num: Number(line.original_line_num),
      segments: [...(line.segments || [])],
    }));
    if (!lines.length || lines.some((line) => !line.segments.length)) {
      error.textContent = "每一行都必须至少保留一个短句。";
      error.hidden = false;
      return;
    }
    error.hidden = true;
    setBusy(button, true, "正在校验…", "确认断句并开始对齐");
    try {
      const payload = await api(`/api/mobile/workflows/${encodeURIComponent(state.taskId)}/lyrics-review/complete`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ lines }),
      });
      closeLyricsReview();
      renderTask(payload.task);
      startPolling();
      toast("歌词断句已确认，正在提取人声并对齐");
    } catch (err) {
      error.textContent = err.message;
      error.hidden = false;
      error.focus();
    } finally {
      setBusy(button, false, "正在校验…", "确认断句并开始对齐");
    }
  }

  function authorizedUrl(path) {
    const separator = path.includes("?") ? "&" : "?";
    return state.token ? `${path}${separator}token=${encodeURIComponent(state.token)}` : path;
  }

  function segmentMinDuration() {
    return Math.max(0.5, Number(state.segmentReview?.min_duration_seconds || 3));
  }

  function segmentStepSeconds() {
    const value = Number(state.segmentReview?.step_seconds || 0.1);
    return Number.isFinite(value) ? Math.max(0.05, value) : 0.1;
  }

  function hasCompleteSegmentLyricSelection() {
    return Number.isInteger(state.segmentStartLyricIndex)
      && Number.isInteger(state.segmentEndLyricIndex)
      && state.segmentEndLyricIndex >= state.segmentStartLyricIndex;
  }

  function segmentLyricAt(index) {
    return Number.isInteger(index) ? state.segmentReview?.lyrics?.[index] || null : null;
  }

  function selectedSegmentLyrics() {
    if (!hasCompleteSegmentLyricSelection()) return [];
    const start = Number(state.segmentStart || 0);
    const end = Number(state.segmentEnd || 0);
    return (state.segmentReview?.lyrics || []).filter((line) => (
      Number(line.end_time || 0) > start && Number(line.start_time || 0) < end
    ));
  }

  function stopSegmentPreview({ reset = false } = {}) {
    const audio = $("segment-audio");
    audio.pause();
    if (reset && Number.isFinite(state.segmentStart)) {
      try { audio.currentTime = state.segmentStart; } catch (_) {}
    }
    $("preview-segment").textContent = "试听所选片段";
    $("segment-preview-status").textContent = "";
  }

  function renderSegmentReview() {
    const payload = state.segmentReview;
    if (!payload) return;
    const submissionPending = Boolean(
      state.segmentCommitPayload
      && String(state.segmentCommitTaskId || "") === String(state.taskId || "")
    );
    const duration = Math.max(0, Number(payload.duration_seconds || 0));
    const minDuration = segmentMinDuration();
    const step = segmentStepSeconds();
    const rawStart = Number(state.segmentStart);
    const rawEnd = Number(state.segmentEnd);
    state.segmentStart = Math.max(0, Math.min(Number.isFinite(rawStart) ? rawStart : 0, duration));
    state.segmentEnd = Math.max(
      state.segmentStart,
      Math.min(Number.isFinite(rawEnd) ? rawEnd : duration, duration)
    );
    state.segmentStart = Number(state.segmentStart.toFixed(3));
    state.segmentEnd = Number(state.segmentEnd.toFixed(3));
    const selectionComplete = hasCompleteSegmentLyricSelection();
    const lyrics = selectedSegmentLyrics();
    const selectedDuration = Math.max(0, state.segmentEnd - state.segmentStart);
    const song = payload.song || {};
    const startLyric = segmentLyricAt(state.segmentStartLyricIndex);
    const endLyric = segmentLyricAt(state.segmentEndLyricIndex);
    const songIdentity = [song.name, song.artist].filter(Boolean).join(" · ");

    $("segment-review-song").textContent = songIdentity
      ? `${songIdentity} · 先点第一句，再点最后一句`
      : "先点第一句，再点最后一句；系统会直接裁剪对应音乐。";
    $("segment-total-duration").textContent = formatTime(duration);
    $("segment-start-value").textContent = formatTime(state.segmentStart);
    $("segment-end-value").textContent = formatTime(state.segmentEnd);
    $("segment-start-lyric").textContent = startLyric?.text || "尚未选择";
    $("segment-end-lyric").textContent = endLyric?.text
      || (startLyric ? "等待选择结尾" : "尚未选择");
    $("segment-selected-duration").textContent = selectionComplete
      ? "片段时长 " + formatTime(selectedDuration)
      : "等待选择完整歌词范围";
    $("segment-lyric-count").textContent = selectionComplete
      ? "包含 " + lyrics.length + " 句歌词"
      : "先选开头，再选结尾";

    if (!startLyric) {
      $("segment-selection-instruction").textContent = "第一步：点选开头歌词";
    } else if (!endLyric) {
      $("segment-selection-instruction").textContent = `第二步：已选开头「${startLyric.text}」，再点最后一句歌词`;
    } else if (selectedDuration + 0.001 < minDuration) {
      $("segment-selection-instruction").textContent = `当前片段不足 ${minDuration.toFixed(0)} 秒，请选择更后的结尾或用 0.1 秒微调`;
    } else {
      $("segment-selection-instruction").textContent = `已选择「${startLyric.text}」到「${endLyric.text}」；再点任意歌词可重选开头`;
    }

    const previewRoot = $("segment-lyrics-preview");
    previewRoot.replaceChildren();
    const allLyrics = Array.isArray(payload.lyrics) ? payload.lyrics : [];
    if (!allLyrics.length) {
      const empty = document.createElement("p");
      empty.className = "segment-lyrics-empty";
      empty.textContent = "没有读取到可选择的歌词。";
      previewRoot.append(empty);
    } else {
      allLyrics.forEach((line, index) => {
        const row = document.createElement("button");
        row.type = "button";
        row.className = "segment-lyric-row";
        row.dataset.index = String(index);
        const inSelectedRange = selectionComplete
          && index >= state.segmentStartLyricIndex
          && index <= state.segmentEndLyricIndex;
        const isStart = index === state.segmentStartLyricIndex;
        const isEnd = index === state.segmentEndLyricIndex;
        row.classList.toggle("is-in-range", inSelectedRange);
        row.classList.toggle("is-start", isStart);
        row.classList.toggle("is-end", isEnd);
        row.setAttribute("role", "option");
        row.setAttribute("aria-selected", String(inSelectedRange || isStart));
        row.setAttribute(
          "aria-label",
          `第 ${index + 1} 句歌词：${line.text || "无文本"}${isStart ? "，开头" : ""}${isEnd ? "，结尾" : ""}`
        );
        const ordinal = document.createElement("small");
        ordinal.textContent = String(index + 1).padStart(2, "0");
        const text = document.createElement("span");
        text.textContent = line.text || "（无文本）";
        const badges = document.createElement("span");
        badges.className = "segment-lyric-badges";
        if (isStart) {
          const badge = document.createElement("b");
          badge.textContent = "开头";
          badges.append(badge);
        }
        if (isEnd) {
          const badge = document.createElement("b");
          badge.textContent = "结尾";
          badges.append(badge);
        }
        row.append(ordinal, text, badges);
        row.addEventListener("click", () => selectSegmentLyric(index));
        previewRoot.append(row);
      });
    }

    const audio = $("segment-audio");
    const sourceUrl = payload.audio_url ? authorizedUrl(String(payload.audio_url)) : "";
    if (audio.dataset.sourceUrl !== sourceUrl) {
      stopSegmentPreview();
      audio.dataset.sourceUrl = sourceUrl;
      if (sourceUrl) {
        audio.src = sourceUrl;
        audio.load();
      } else {
        audio.removeAttribute("src");
        audio.load();
      }
    }
    $("preview-segment").hidden = !sourceUrl;
    $("preview-segment").disabled = state.segmentReviewBusy
      || submissionPending || !sourceUrl || !selectionComplete;
    const boundaryControlsDisabled = state.segmentReviewBusy || submissionPending || !selectionComplete;
    const startMinus = $("segment-start-minus");
    const startPlus = $("segment-start-plus");
    const endMinus = $("segment-end-minus");
    const endPlus = $("segment-end-plus");
    startMinus.textContent = `−${step.toFixed(1)} 秒`;
    startPlus.textContent = `+${step.toFixed(1)} 秒`;
    endMinus.textContent = `−${step.toFixed(1)} 秒`;
    endPlus.textContent = `+${step.toFixed(1)} 秒`;
    startMinus.disabled = boundaryControlsDisabled || state.segmentStart <= 0;
    startPlus.disabled = boundaryControlsDisabled
      || state.segmentStart + step >= state.segmentEnd - 0.0005;
    endMinus.disabled = boundaryControlsDisabled
      || state.segmentEnd - step <= state.segmentStart + 0.0005;
    endPlus.disabled = boundaryControlsDisabled || state.segmentEnd >= duration;
    $("confirm-segment-review").disabled = state.segmentReviewBusy
      || (!submissionPending && (
        !selectionComplete
        || duration <= 0
        || selectedDuration + 0.001 < minDuration
        || !lyrics.length
      ));
    $("confirm-segment-review").textContent = submissionPending
      ? "重试提交这段歌词"
      : "使用这段歌词并继续匹配";
  }

  function selectSegmentLyric(index) {
    if (!state.segmentReview || state.segmentReviewBusy || state.segmentCommitPayload) return;
    const lyric = segmentLyricAt(index);
    if (!lyric) return;
    const selectingStart = state.segmentSelectionStage === "start"
      || hasCompleteSegmentLyricSelection()
      || !Number.isInteger(state.segmentStartLyricIndex);
    if (selectingStart) {
      state.segmentStartLyricIndex = index;
      state.segmentEndLyricIndex = null;
      state.segmentSelectionStage = "end";
      state.segmentStart = Number(lyric.start_time || 0);
      state.segmentEnd = Number(lyric.end_time || state.segmentStart);
    } else if (index < state.segmentStartLyricIndex) {
      state.segmentStartLyricIndex = index;
      state.segmentStart = Number(lyric.start_time || 0);
      state.segmentEnd = Number(lyric.end_time || state.segmentStart);
    } else {
      state.segmentEndLyricIndex = index;
      state.segmentSelectionStage = "start";
      state.segmentEnd = Number(lyric.end_time || state.segmentStart);
    }
    stopSegmentPreview();
    $("segment-review-error").hidden = true;
    renderSegmentReview();
    requestAnimationFrame(() => {
      $("segment-lyrics-preview")
        .querySelector(`[data-index="${index}"]`)
        ?.focus({ preventScroll: true });
    });
    if (navigator.vibrate) navigator.vibrate(12);
  }

  function nudgeSegmentBoundary(boundary, direction) {
    if (!state.segmentReview || state.segmentReviewBusy || state.segmentCommitPayload
      || !hasCompleteSegmentLyricSelection()) return;
    const duration = Math.max(0, Number(state.segmentReview.duration_seconds || 0));
    const step = segmentStepSeconds();
    const delta = Math.sign(Number(direction || 0)) * step;
    if (boundary === "start") {
      state.segmentStart = Math.max(
        0,
        Math.min(state.segmentStart + delta, state.segmentEnd - step)
      );
    } else {
      state.segmentEnd = Math.min(
        duration,
        Math.max(state.segmentEnd + delta, state.segmentStart + step)
      );
    }
    state.segmentStart = Number(state.segmentStart.toFixed(3));
    state.segmentEnd = Number(state.segmentEnd.toFixed(3));
    stopSegmentPreview();
    $("segment-review-error").hidden = true;
    renderSegmentReview();
  }

  function setSegmentReviewBackgroundInert(inert) {
    [$("main-content"), document.querySelector(".topbar"), $("app-tabs")].forEach((node) => {
      if (node) node.inert = inert;
    });
  }

  function openSegmentReview() {
    if (!state.segmentReview) {
      loadSegmentReview(true);
      return;
    }
    const screen = $("segment-review-screen");
    if (!screen.hidden) return;
    state.segmentReviewReturnFocus = document.activeElement instanceof HTMLElement
      ? document.activeElement
      : $("open-segment-review");
    screen.hidden = false;
    document.documentElement.classList.add("modal-open");
    document.body.classList.add("modal-open");
    setSegmentReviewBackgroundInert(true);
    renderSegmentReview();
    requestAnimationFrame(() => {
      $("segment-lyrics-preview").querySelector(".segment-lyric-row.is-start, .segment-lyric-row")
        ?.focus({ preventScroll: true });
    });
  }

  function closeSegmentReview() {
    const screen = $("segment-review-screen");
    if (screen.hidden) return;
    stopSegmentPreview();
    screen.hidden = true;
    document.documentElement.classList.remove("modal-open");
    document.body.classList.remove("modal-open");
    setSegmentReviewBackgroundInert(false);
    const returnFocus = state.segmentReviewReturnFocus;
    state.segmentReviewReturnFocus = null;
    requestAnimationFrame(() => {
      if (returnFocus?.isConnected && !returnFocus.hidden) returnFocus.focus({ preventScroll: true });
    });
  }

  async function loadSegmentReview(open = true) {
    if (!state.taskId) return false;
    try {
      const payload = await api(
        "/api/mobile/workflows/" + encodeURIComponent(state.taskId) + "/segment-review"
      );
      if (String(payload.task_id || state.taskId) !== String(state.taskId)) return false;
      state.segmentReview = {
        ...payload,
        lyrics: Array.isArray(payload.lyrics) ? payload.lyrics.map((line) => ({ ...line })) : [],
      };
      state.segmentStart = 0;
      state.segmentEnd = 0;
      state.segmentStartLyricIndex = null;
      state.segmentEndLyricIndex = null;
      state.segmentSelectionStage = "start";
      renderSegmentReview();
      if (open) openSegmentReview();
      return true;
    } catch (err) {
      state.segmentReviewAutoOpenedFor = null;
      toast("无法读取歌词裁剪范围：" + err.message);
      return false;
    }
  }

  function toggleSegmentPreview() {
    const audio = $("segment-audio");
    if (!audio.dataset.sourceUrl || state.segmentReviewBusy || state.segmentCommitPayload
      || !hasCompleteSegmentLyricSelection()) return;
    if (!audio.paused) {
      stopSegmentPreview();
      return;
    }
    try { audio.currentTime = state.segmentStart; } catch (_) {}
    const playback = audio.play();
    $("preview-segment").textContent = "停止试听";
    $("segment-preview-status").textContent = "正在试听 " + formatTime(state.segmentStart)
      + " — " + formatTime(state.segmentEnd);
    if (playback && typeof playback.catch === "function") {
      playback.catch(() => {
        stopSegmentPreview();
        $("segment-preview-status").textContent = "无法自动播放，请再点一次试听。";
      });
    }
  }

  async function confirmSegmentReview() {
    if (!state.taskId || !state.segmentReview || state.segmentReviewBusy) return;
    const error = $("segment-review-error");
    const taskId = String(state.taskId);
    const pendingPayload = String(state.segmentCommitTaskId || "") === taskId
      ? state.segmentCommitPayload
      : null;
    const duration = Math.max(0, Number(state.segmentReview.duration_seconds || 0));
    const minDuration = segmentMinDuration();
    const lyrics = selectedSegmentLyrics();
    const selectionComplete = hasCompleteSegmentLyricSelection();
    if (!pendingPayload && (!selectionComplete
      || !Number.isFinite(state.segmentStart) || !Number.isFinite(state.segmentEnd)
      || state.segmentStart < 0 || state.segmentEnd > duration
      || state.segmentEnd - state.segmentStart + 0.001 < minDuration || !lyrics.length)) {
      error.textContent = !selectionComplete
        ? "请先点选开头歌词和结尾歌词。"
        : !lyrics.length
          ? "这个范围没有歌词，请重新选择。"
          : state.segmentEnd - state.segmentStart + 0.001 < minDuration
            ? `所选片段至少需要 ${minDuration.toFixed(0)} 秒，请选择更后的结尾或用 0.1 秒微调。`
            : "请选择有效的开始和结束时间。";
      error.hidden = false;
      return;
    }
    if (!pendingPayload) {
      const requestId = typeof window.crypto?.randomUUID === "function"
        ? window.crypto.randomUUID()
        : taskId + "-segment-" + Date.now().toString(36)
          + "-" + Math.random().toString(36).slice(2);
      state.segmentCommitPayload = Object.freeze({
        request_id: requestId,
        start_time: Number(state.segmentStart.toFixed(3)),
        end_time: Number(state.segmentEnd.toFixed(3)),
      });
      state.segmentCommitTaskId = taskId;
    }
    const commitPayload = state.segmentCommitPayload;
    state.segmentReviewBusy = true;
    stopSegmentPreview();
    error.hidden = true;
    renderSegmentReview();
    setBusy($("confirm-segment-review"), true, "正在提交…", "使用这段歌词并继续匹配");
    try {
      const payload = await api(
        "/api/mobile/workflows/" + encodeURIComponent(state.taskId) + "/segment-review/complete",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(commitPayload),
        }
      );
      closeSegmentReview();
      state.segmentReview = null;
      state.segmentStartLyricIndex = null;
      state.segmentEndLyricIndex = null;
      state.segmentSelectionStage = "start";
      state.segmentCommitPayload = null;
      state.segmentCommitTaskId = null;
      renderTask(payload.task);
      startPolling();
      toast("歌词范围已确认，只会匹配这段对应的歌词");
    } catch (err) {
      error.textContent = "提交结果待确认，已锁定本次选择；请点同一按钮原样重试。"
        + (err.message ? " " + err.message : "");
      error.hidden = false;
      error.focus();
    } finally {
      state.segmentReviewBusy = false;
      setBusy($("confirm-segment-review"), false, "正在提交…", "使用这段歌词并继续匹配");
      if (state.segmentReview) renderSegmentReview();
    }
  }


  function isSelectedHere(line, candidate) {
    return Boolean(candidate && (
      candidate.is_selected_here ||
      String(line?.selected_candidate_id || "") === String(candidate.candidate_id || "")
    ));
  }

  function isCandidateUnavailable(line, candidate) {
    if (!candidate || isSelectedHere(line, candidate)) return false;
    const availability = String(candidate.availability || "").toLowerCase();
    return candidate.available === false || ["unavailable", "locked_elsewhere", "locked", "missing", "deleted"].includes(availability);
  }

  function unavailableReason(candidate) {
    if (!candidate) return "";
    const reason = String(candidate.unavailable_reason || "");
    if (reason === "missing_file") return "素材文件已不存在，不能选择。";
    if (candidate.locked_by_line_num !== undefined && candidate.locked_by_line_num !== null) {
      return "已被第 " + candidate.locked_by_line_num + " 句歌词锁定。";
    }
    if (reason === "locked_by_other_line") return "已被其他歌词锁定，不能重复选择。";
    return reason || "这个素材当前不可选择。";
  }

  function navigableCandidateIndexes(line) {
    const candidatesPerLine = normalizeCandidateLimit(
      state.review?.candidate_limit ?? state.candidateLimit
    );
    const candidates = Array.isArray(line?.candidates)
      ? line.candidates.slice(0, candidatesPerLine)
      : [];
    return candidates.reduce((indexes, candidate, index) => {
      if (!isCandidateUnavailable(line, candidate)) indexes.push(index);
      return indexes;
    }, []);
  }

  function unavailableCandidateCount(line) {
    const computed = (line?.candidates || []).filter((candidate) => isCandidateUnavailable(line, candidate)).length;
    const backend = Number(line?.unavailable_count ?? line?.excluded_locked_count ?? 0);
    return Math.max(computed, Number.isFinite(backend) ? backend : 0);
  }

  function candidateIndexForLine(line, preferredId = null) {
    const candidatesPerLine = normalizeCandidateLimit(
      state.review?.candidate_limit ?? state.candidateLimit
    );
    const candidates = Array.isArray(line?.candidates)
      ? line.candidates.slice(0, candidatesPerLine)
      : [];
    if (!candidates.length) return -1;
    const preferred = candidates.findIndex((candidate) => (
      String(candidate.candidate_id) === String(preferredId || "") &&
      !isCandidateUnavailable(line, candidate)
    ));
    if (preferred >= 0) return preferred;
    const selected = candidates.findIndex((candidate) => isSelectedHere(line, candidate));
    if (selected >= 0) return selected;
    const navigable = navigableCandidateIndexes(line);
    return navigable.length ? navigable[0] : 0;
  }

  function applyReviewPayload(payload, options = {}) {
    const oldLines = Array.isArray(state.review?.lines) ? state.review.lines : [];
    const oldLine = oldLines[state.lyricIndex] || null;
    const oldCandidateByLine = new Map(oldLines.map((line) => {
      const index = Number(state.candidateIndexes[line.line_num]);
      return [String(line.line_num), line.candidates?.[index]?.candidate_id || null];
    }));
    const lines = (Array.isArray(payload?.lines) ? payload.lines : []).map((line) => ({
      ...line,
      candidates: Array.isArray(line.candidates) ? line.candidates.map((candidate) => ({ ...candidate })) : [],
    }));
    const pendingDeletions = (Array.isArray(payload?.pending_deletions)
      ? payload.pending_deletions
      : []
    ).map((item) => ({
      line_num: Number(item?.line_num),
      candidate_id: String(item?.candidate_id || ""),
      name: String(item?.name || ""),
    })).filter((item) => Number.isInteger(item.line_num) && item.candidate_id);
    const reviewedCount = Number(payload?.reviewed_count ?? lines.filter((line) => line.selected_candidate_id).length);
    state.review = {
      ...(payload || {}),
      lines,
      local_draft: Boolean(payload?.local_draft),
      pending_deletions: pendingDeletions,
      total_lines: Number(payload?.total_lines ?? lines.length),
      reviewed_count: reviewedCount,
      all_confirmed: typeof payload?.all_confirmed === "boolean"
        ? payload.all_confirmed
        : Boolean(lines.length && reviewedCount === lines.length),
    };
    if (state.taskId && lines.length) {
      void persistReviewPayload(String(state.taskId), state.review);
    }
    state.candidateIndexes = {};
    lines.forEach((line) => {
      const preferred = String(line.line_num) === String(options.preserveLineNum ?? "")
        ? options.preserveCandidateId
        : oldCandidateByLine.get(String(line.line_num));
      state.candidateIndexes[line.line_num] = candidateIndexForLine(line, preferred);
    });

    let targetLineNum = options.preserveLineNum ?? oldLine?.line_num;
    if (options.preferFirstUnlocked && options.preserveLineNum === undefined) {
      targetLineNum = lines.find((line) => !line.selected_candidate_id)?.line_num ?? targetLineNum;
    }
    const targetIndex = lines.findIndex((line) => String(line.line_num) === String(targetLineNum ?? ""));
    state.lyricIndex = lines.length
      ? Math.max(0, Math.min(targetIndex >= 0 ? targetIndex : state.lyricIndex, lines.length - 1))
      : 0;
    if (!options.deferRender) {
      prepareNativeReviewVideoCache();
      renderReview(options.direction || "");
    }
    return state.review;
  }

  function reviewPendingDeletions() {
    return Array.isArray(state.review?.pending_deletions)
      ? state.review.pending_deletions
      : [];
  }

  function updateLocalReviewSummary() {
    if (!state.review) return;
    const lines = Array.isArray(state.review.lines) ? state.review.lines : [];
    const reviewedCount = lines.filter((line) => line.selected_candidate_id).length;
    state.review.reviewed_count = reviewedCount;
    state.review.total_lines = lines.length;
    state.review.all_confirmed = Boolean(lines.length && reviewedCount === lines.length);
  }

  function ensureReviewCommitId() {
    if (!state.review) return "";
    if (!state.review.commit_id) {
      state.review.commit_id = typeof window.crypto?.randomUUID === "function"
        ? window.crypto.randomUUID()
        : String(state.taskId || "review") + "-" + Date.now().toString(36)
          + "-" + Math.random().toString(36).slice(2);
    }
    return String(state.review.commit_id);
  }

  function immutableReviewCommitPayload(payload) {
    if (!payload) return null;
    const selections = Object.freeze((payload.selections || []).map((item) => Object.freeze({
      line_num: Number(item.line_num),
      candidate_id: String(item.candidate_id || ""),
    })));
    const deletions = Object.freeze((payload.deletions || []).map((item) => Object.freeze({
      line_num: Number(item.line_num),
      candidate_id: String(item.candidate_id || ""),
    })));
    return Object.freeze({
      commit_id: String(payload.commit_id || ""),
      selections,
      deletions,
      confirmed_deletions: Boolean(payload.confirmed_deletions),
    });
  }

  function reviewCommitPayload() {
    if (!state.review?.commit_payload) return null;
    if (!Object.isFrozen(state.review.commit_payload)) {
      state.review.commit_payload = immutableReviewCommitPayload(state.review.commit_payload);
    }
    return state.review.commit_payload;
  }

  function reviewCommitPending() {
    return Boolean(reviewCommitPayload());
  }

  function persistLocalReviewDraft() {
    if (!state.review || !state.taskId) return;
    updateLocalReviewSummary();
    ensureReviewCommitId();
    state.review.local_draft = true;
    state.review.pending_deletions = reviewPendingDeletions();
    state.review.local_draft_updated_at = Date.now();
    void persistReviewPayload(String(state.taskId), state.review);
  }

  function setLocalLineSelection(line, candidateId) {
    if (!line) return false;
    const candidate = (line.candidates || []).find(
      (item) => String(item.candidate_id || "") === String(candidateId || "")
    );
    if (!candidate || isCandidateUnavailable(line, candidate)) return false;
    line.selected_candidate_id = candidate.candidate_id;
    line.candidates.forEach((item) => {
      const selectedHere = String(item.candidate_id || "") === String(candidate.candidate_id || "");
      const wasSelectedHere = Boolean(
        item.is_selected_here
        || String(item.availability || "").toLowerCase() === "selected_here"
        || String(item.locked_by_line_num ?? "") === String(line.line_num)
      );
      item.is_selected_here = selectedHere;
      if (selectedHere) {
        item.available = true;
        item.availability = "selected_here";
        item.unavailable_reason = null;
        item.locked_by_line_num = line.line_num;
      } else if (wasSelectedHere && String(item.unavailable_reason || "") !== "missing_file") {
        item.available = true;
        item.availability = "available";
        item.unavailable_reason = null;
        item.locked_by_line_num = null;
      }
    });
    return true;
  }

  function localReviewSelections() {
    return (state.review?.lines || []).map((line) => ({
      line_num: Number(line.line_num),
      candidate_id: String(line.selected_candidate_id || ""),
    })).filter((item) => Number.isInteger(item.line_num) && item.candidate_id);
  }

  async function performReviewLoad(taskId, options = {}) {
    const firstLoad = !state.review;
    let restoredFromDevice = false;
    let localDraftActive = Boolean(state.review?.local_draft);
    let reviewOpened = false;
    if (firstLoad) {
      const persisted = await loadPersistedReviewPayload(taskId);
      if (String(state.taskId || "") !== taskId) return false;
      if (persisted) {
        applyReviewPayload(persisted, {
          preferFirstUnlocked: true,
          ...options,
          deferRender: true,
        });
        localDraftActive = Boolean(state.review?.local_draft);
        prepareNativeReviewVideoCache({
          force: shouldForceNativeCacheRetry(taskId),
        });
        renderReview(options.direction || "");
        restoredFromDevice = true;
        if (reviewLoadShouldOpen) {
          openReview();
          reviewOpened = true;
        }
      }
    }

    try {
      const payload = await api(
        "/api/mobile/workflows/" + encodeURIComponent(taskId) + "/review"
      );
      if (String(state.taskId || "") !== taskId) return false;
      if (!localDraftActive && !state.review?.local_draft) {
        applyReviewPayload(payload, {
          preferFirstUnlocked: firstLoad && !restoredFromDevice,
          ...options,
          deferRender: true,
        });
      }
      await persistReviewPayload(taskId, state.review);
      prepareNativeReviewVideoCache({
        force: shouldForceNativeCacheRetry(taskId),
      });
      renderReview(options.direction || "");
      if (reviewLoadShouldOpen && !reviewOpened) openReview();
      return true;
    } catch (err) {
      if (restoredFromDevice) {
        toast("连接暂时中断，已使用手机本地保存的歌词和候选。");
        return true;
      }
      if (String(state.reviewAutoOpenedFor || "") === taskId) {
        state.reviewAutoOpenedFor = null;
      }
      const message = err instanceof TypeError
        ? "连接已中断，正在自动重连；请稍后再点一次"
        : err.message;
      toast("候选读取失败：" + message);
      return false;
    }
  }

  async function loadReview(open = true, options = {}) {
    if (!state.taskId) return false;
    const taskId = String(state.taskId);
    if (reviewLoadPromise && reviewLoadTaskId === taskId) {
      reviewLoadShouldOpen = reviewLoadShouldOpen || open;
      return reviewLoadPromise;
    }
    reviewLoadTaskId = taskId;
    reviewLoadShouldOpen = open;
    reviewLoadPromise = performReviewLoad(taskId, options);
    syncReviewCacheTaskUi();
    try {
      return await reviewLoadPromise;
    } finally {
      reviewLoadPromise = null;
      reviewLoadTaskId = null;
      reviewLoadShouldOpen = false;
      syncReviewCacheTaskUi();
    }
  }

  function setReviewBackgroundInert(inert) {
    [$("main-content"), document.querySelector(".topbar"), $("app-tabs")].forEach((node) => {
      if (node) node.inert = inert;
    });
  }

  function openReview({ pushHistory = true } = {}) {
    if (!state.review) {
      loadReview(true);
      return;
    }
    const taskId = String(state.taskId || "");
    prepareNativeReviewVideoCache({ force: shouldForceNativeCacheRetry(taskId) });
    const screen = $("review-screen");
    if (!screen.hidden) return;
    state.reviewReturnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : $("open-review");
    screen.hidden = false;
    document.documentElement.classList.add("review-open");
    document.body.classList.add("review-open");
    setReviewBackgroundInert(true);
    if (pushHistory && !history.state?.cutpilotReview) {
      const baseState = history.state && typeof history.state === "object" ? history.state : {};
      history.pushState({ ...baseState, cutpilotReview: true }, "");
    }
    state.reviewHistoryActive = Boolean(history.state?.cutpilotReview);
    renderReview();
    requestAnimationFrame(() => $("review-gesture-surface").focus({ preventScroll: true }));
  }


  function closeReview({ fromPopState = false, skipHistory = false } = {}) {
    const screen = $("review-screen");
    if (screen.hidden) return;
    screen.hidden = true;
    document.documentElement.classList.remove("review-open");
    document.body.classList.remove("review-open");
    if (state.gesture?.holdTimer) clearTimeout(state.gesture.holdTimer);
    state.gesture = null;
    setReviewFastPlayback(false);
    $("candidate-video").pause();
    state.autoplayBlocked = false;
    $("review-autoplay-feedback").hidden = true;
    resetGestureVisual();
    setReviewBackgroundInert(false);
    const shouldStepBack = !fromPopState && !skipHistory && state.reviewHistoryActive && history.state?.cutpilotReview;
    state.reviewHistoryActive = false;
    if (shouldStepBack) history.back();
    const returnFocus = state.reviewReturnFocus;
    state.reviewReturnFocus = null;
    requestAnimationFrame(() => {
      if (returnFocus?.isConnected && !returnFocus.hidden) returnFocus.focus({ preventScroll: true });
    });
  }

  function handleReviewPopState(event) {
    if (event.state?.cutpilotReview) {
      if ($("review-screen").hidden && state.review) openReview({ pushHistory: false });
    } else if (!$("review-screen").hidden) {
      closeReview({ fromPopState: true });
    }
  }

  function currentReviewLine() {
    return state.review && state.review.lines[state.lyricIndex];
  }

  function currentReviewCandidate() {
    const line = currentReviewLine();
    if (!line) return null;
    const candidatesPerLine = normalizeCandidateLimit(
      state.review?.candidate_limit ?? state.candidateLimit
    );
    const candidates = Array.isArray(line.candidates)
      ? line.candidates.slice(0, candidatesPerLine)
      : [];
    let index = Number(state.candidateIndexes[line.line_num]);
    if (!Number.isInteger(index) || index < 0 || index >= candidates.length) {
      index = candidateIndexForLine(line);
      state.candidateIndexes[line.line_num] = index;
    }
    return index >= 0 ? candidates[index] || null : null;
  }

  function reviewCandidateUrl(candidate) {
    return candidate?.video_url ? authorizedUrl(candidate.video_url) : "";
  }

  function hasNativeReviewVideoCacheBridge() {
    const canPrepare = typeof window.CutPilotApp?.prepareReviewVideoCacheV2 === "function"
      || typeof window.CutPilotApp?.prepareReviewVideoCache === "function";
    return canPrepare
      && typeof window.CutPilotApp?.getReviewVideoCacheStatus === "function"
      && typeof window.CutPilotApp?.clearReviewVideoCache === "function";
  }

  function isNativeReviewCacheReady(taskId = state.taskId) {
    return Boolean(taskId) && String(nativeReviewCacheReadyTaskId || "") === String(taskId);
  }

  function hasNativeReviewVideoEntryStatus() {
    return typeof window.CutPilotApp?.isReviewVideoCached === "function";
  }

  function isNativeReviewVideoCached(url, taskId = state.taskId) {
    if (!url || !taskId || !hasNativeReviewVideoCacheBridge()) return false;
    if (isNativeReviewCacheReady(taskId)) return true;
    if (!hasNativeReviewVideoEntryStatus()) return false;
    try {
      return nativeBoolean(window.CutPilotApp.isReviewVideoCached(
        String(taskId),
        absoluteReviewVideoUrl(url)
      ));
    } catch (_) {
      return false;
    }
  }

  function canEnforceNativeReviewVideoWindow() {
    return hasNativeReviewVideoCacheBridge()
      && !hasNativeReviewCachePermanentFailures()
      && (isNativeReviewCacheReady() || hasNativeReviewVideoEntryStatus());
  }

  function hasNativeReviewCachePermanentFailures(taskId = state.taskId) {
    return String(nativeReviewCacheFailureTaskId || "") === String(taskId || "")
      && Number(nativeReviewCacheStatus?.permanentFailedFiles || 0) > 0;
  }

  function shouldForceNativeCacheRetry(taskId = state.taskId) {
    return String(nativeReviewCacheFailureTaskId || "") === String(taskId || "")
      && Number(nativeReviewCacheStatus?.permanentFailedFiles || 0) === 0;
  }

  function absoluteReviewVideoUrl(url) {
    if (!url) return "";
    try {
      return new URL(url, window.location.href).href;
    } catch (_) {
      return "";
    }
  }

  function allReviewVideoSources() {
    const sources = new Map();
    const candidatesPerLine = normalizeCandidateLimit(
      state.review?.candidate_limit ?? state.candidateLimit
    );
    for (const line of state.review?.lines || []) {
      const candidates = Array.isArray(line?.candidates)
        ? line.candidates.slice(0, candidatesPerLine)
        : [];
      for (const candidate of candidates) {
        const url = absoluteReviewVideoUrl(reviewCandidateUrl(candidate));
        if (!url) continue;
        const expectedBytes = Math.max(0, Number(
          candidate?.video_bytes ?? candidate?.videoBytes ?? candidate?.byte_length
            ?? candidate?.byteLength ?? 0
        ) || 0);
        const previous = sources.get(url);
        if (!previous || expectedBytes > previous.expectedBytes) {
          sources.set(url, { url, expectedBytes });
        }
      }
    }
    // Register the active five-lyric window first so the native downloader's
    // FIFO queue fills the videos the user is about to review before the rest
    // of the song continues in the background.
    const prioritized = [];
    for (const windowUrl of reviewVideoWindowUrls()) {
      const absoluteUrl = absoluteReviewVideoUrl(windowUrl);
      const source = sources.get(absoluteUrl);
      if (!source) continue;
      prioritized.push(source);
      sources.delete(absoluteUrl);
    }
    return [...prioritized, ...sources.values()];
  }

  function allReviewVideoUrls() {
    return allReviewVideoSources().map((source) => source.url);
  }

  function nativeBoolean(value) {
    if (typeof value === "number") return value > 0;
    return value === true || String(value).toLowerCase() === "true";
  }

  function parseNativeReviewCacheStatus(rawStatus) {
    let value = rawStatus;
    if (typeof value === "string") value = JSON.parse(value || "{}");
    if (!value || typeof value !== "object") value = {};
    const total = Math.max(0, Number(
      value.total ?? value.totalFiles ?? value.total_files ?? value.totalUrls ?? value.total_urls
        ?? value.totalCount ?? value.total_count ?? 0
    ) || 0);
    const completed = Math.max(0, Number(
      value.completed ?? value.cachedFiles ?? value.cached_files ?? value.cachedUrls ?? value.cached_urls
        ?? value.completedCount ?? value.completed_count ?? value.cached ?? value.cachedCount ?? 0
    ) || 0);
    const failedFiles = value.failedFiles ?? value.failed_files;
    const failed = Math.max(0, Number(
      value.failed ?? value.failedCount ?? value.failed_count
        ?? (Array.isArray(failedFiles) ? failedFiles.length : failedFiles) ?? 0
    ) || 0);
    const waitingNetworkFiles = Math.max(0, Number(
      value.waitingNetworkFiles ?? value.waiting_network_files ?? 0
    ) || 0);
    const permanentFailedFiles = Math.max(0, Number(
      value.permanentFailedFiles ?? value.permanent_failed_files ?? failed
    ) || 0);
    const queueSignal = value.queuedFiles !== undefined || value.queued_files !== undefined
      || value.downloadingFiles !== undefined || value.downloading_files !== undefined
      || value.waitingNetworkFiles !== undefined || value.waiting_network_files !== undefined
      ? Number(value.queuedFiles ?? value.queued_files ?? 0)
        + Number(value.downloadingFiles ?? value.downloading_files ?? 0)
        + waitingNetworkFiles > 0
      : undefined;
    const inProgressValue = value.inProgress ?? value.in_progress ?? value.running ?? queueSignal;
    const inProgress = inProgressValue === undefined
      ? completed + failed < total
      : nativeBoolean(inProgressValue);
    const explicitCacheComplete = value.cacheComplete ?? value.cache_complete;
    const legacyReadyFlag = value.allReady ?? value.all_ready ?? value.ready ?? value.complete;
    const cacheComplete = explicitCacheComplete === undefined
      ? nativeBoolean(legacyReadyFlag) || (total > 0 && completed >= total)
      : nativeBoolean(explicitCacheComplete);
    const allReady = failed === 0 && cacheComplete;
    const downloadedBytes = Math.max(0, Number(
      value.downloadedBytes ?? value.downloaded_bytes ?? value.cachedBytes
        ?? value.cached_bytes ?? 0
    ) || 0);
    const totalBytes = Math.max(0, Number(value.totalBytes ?? value.total_bytes ?? 0) || 0);
    const totalBytesKnown = nativeBoolean(
      value.totalBytesKnown ?? value.total_bytes_known ?? (totalBytes > 0)
    );
    const fallbackPercent = total > 0 ? completed / total * 100 : 0;
    const progressPercent = allReady ? 100 : Math.max(0, Math.min(99.9, Number(
      value.progressPercent ?? value.progress_percent ?? fallbackPercent
    ) || 0));
    return {
      ...value,
      total,
      completed,
      failed,
      waitingNetworkFiles,
      permanentFailedFiles,
      inProgress,
      allReady,
      cacheComplete,
      playbackReady: nativeBoolean(
        value.playbackReady ?? value.playback_ready ?? true
      ),
      downloadedBytes,
      totalBytes,
      totalBytesKnown,
      progressPercent,
      speedBytesPerSecond: Math.max(0, Number(
        value.speedBytesPerSecond ?? value.speed_bytes_per_second ?? 0
      ) || 0),
      etaSeconds: Number(value.etaSeconds ?? value.eta_seconds ?? -1),
      partialFiles: Math.max(0, Number(value.partialFiles ?? value.partial_files ?? 0) || 0),
      resumedFiles: Math.max(0, Number(value.resumedFiles ?? value.resumed_files ?? 0) || 0),
      downloadingFiles: Math.max(0, Number(
        value.downloadingFiles ?? value.downloading_files ?? 0
      ) || 0),
      nextRetrySeconds: Math.max(0, Number(
        value.nextRetrySeconds ?? value.next_retry_seconds ?? 0
      ) || 0),
    };
  }

  function logicalReviewCacheProgress() {
    const logicalTotal = nativeReviewCacheUrls.length;
    if (!logicalTotal) return { completed: 0, total: 0, percent: 0 };
    if (isNativeReviewCacheReady(reviewCacheTaskId)) {
      return { completed: logicalTotal, total: logicalTotal, percent: 100 };
    }
    const physicalTotal = Number(nativeReviewCacheStatus?.total || 0);
    const physicalCompleted = Number(nativeReviewCacheStatus?.completed || 0);
    const fallbackRatio = physicalTotal > 0
      ? Math.max(0, Math.min(1, physicalCompleted / physicalTotal))
      : 0;
    const percent = Math.max(0, Math.min(99.9, Number(
      nativeReviewCacheStatus?.progressPercent ?? fallbackRatio * 100
    ) || 0));
    return {
      completed: Math.floor(logicalTotal * percent / 100),
      total: logicalTotal,
      percent,
    };
  }

  function formatCacheBytes(value) {
    const bytes = Math.max(0, Number(value) || 0);
    if (bytes < 1024) return `${Math.round(bytes)} B`;
    const units = ["KB", "MB", "GB", "TB"];
    let amount = bytes;
    let unit = -1;
    do {
      amount /= 1024;
      unit += 1;
    } while (amount >= 1024 && unit < units.length - 1);
    const digits = amount >= 100 ? 0 : amount >= 10 ? 1 : 2;
    return `${amount.toFixed(digits)} ${units[unit]}`;
  }

  function formatCacheEta(value) {
    const seconds = Math.max(0, Math.round(Number(value) || 0));
    if (!seconds) return "";
    if (seconds < 60) return `约 ${seconds} 秒`;
    if (seconds < 3600) return `约 ${Math.ceil(seconds / 60)} 分钟`;
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.ceil((seconds % 3600) / 60);
    return `约 ${hours} 小时${minutes ? ` ${minutes} 分钟` : ""}`;
  }

  function renderReviewCacheProgress(taskStatus = state.taskStatus) {
    const panel = $("review-cache-progress");
    if (!panel) return;
    const awaitingReview = taskStatus === "awaiting_review";
    panel.hidden = !awaitingReview;
    if (!awaitingReview) return;

    const progress = logicalReviewCacheProgress();
    const status = nativeReviewCacheStatus || {};
    const percent = isNativeReviewCacheReady()
      ? 100
      : Math.max(0, Math.min(100, Number(progress.percent) || 0));
    const roundedPercent = percent >= 100 ? 100 : Math.floor(percent * 10) / 10;
    $("review-cache-percent").textContent = `${roundedPercent.toFixed(1)}%`;
    $("review-cache-bar").style.width = `${percent}%`;
    $("review-cache-track").setAttribute("aria-valuenow", String(Math.round(percent)));

    const taskId = String(state.taskId || "");
    let stateLabel = "下载到手机磁盘";
    if (nativeReviewCacheUnsupportedTaskId === taskId) stateLabel = "需要更新 APP";
    else if (Number(status.waitingNetworkFiles || 0) > 0) stateLabel = "断线等待重连";
    else if (nativeReviewCacheFailureTaskId === taskId) stateLabel = "后台自动重试";
    else if (isNativeReviewCacheReady(taskId)) stateLabel = "缓存完成";
    else if (Number(status.resumedFiles || status.partialFiles || 0) > 0) stateLabel = "断点续传中";
    else if (Number(status.downloadingFiles || 0) > 0) stateLabel = "正在缓存";
    $("review-cache-state").textContent = stateLabel;

    const details = [];
    if (progress.total > 0) details.push(`${progress.completed}/${progress.total} 个候选`);
    if (Number(status.total || 0) > 0 && Number(status.total || 0) !== progress.total) {
      details.push(`去重文件 ${Number(status.completed || 0)}/${Number(status.total || 0)}`);
    }
    if (Number(status.downloadedBytes || 0) > 0 || Number(status.totalBytes || 0) > 0) {
      details.push(status.totalBytesKnown && Number(status.totalBytes || 0) > 0
        ? `${formatCacheBytes(status.downloadedBytes)}/${formatCacheBytes(status.totalBytes)}`
        : `已下载 ${formatCacheBytes(status.downloadedBytes)}`);
    }
    if (Number(status.speedBytesPerSecond || 0) > 0) {
      details.push(`${formatCacheBytes(status.speedBytesPerSecond)}/秒`);
    }
    const eta = formatCacheEta(status.etaSeconds);
    if (eta && status.totalBytesKnown) details.push(eta);
    if (Number(status.partialFiles || 0) > 0) {
      details.push(`已保留 ${Number(status.partialFiles)} 个断点`);
    }
    if (Number(status.waitingNetworkFiles || 0) > 0) {
      const retrySeconds = Math.max(0, Math.ceil(Number(status.nextRetrySeconds || 0)));
      details.push(retrySeconds ? `网络恢复后续传，约 ${retrySeconds} 秒重试` : "检测网络恢复后自动续传");
    }
    if (Number(status.permanentFailedFiles || 0) > 0) {
      details.push(`不可重试 ${Number(status.permanentFailedFiles)}`);
    }
    $("review-cache-detail").textContent = details.join(" · ") || "正在统计全部候选视频…";
  }

  function syncReviewCacheTaskUi(taskStatus = state.taskStatus) {
    const button = $("open-review");
    const updateLink = $("update-review-app");
    const awaitingReview = taskStatus === "awaiting_review";
    renderReviewCacheProgress(taskStatus);
    if (!awaitingReview) {
      button.hidden = true;
      button.disabled = false;
      button.textContent = "继续选片";
      if (updateLink) updateLink.hidden = true;
      return;
    }

    const taskId = String(state.taskId || "");
    button.hidden = false;
    if (reviewLoadPromise && reviewLoadTaskId === taskId && !state.review) {
      button.disabled = true;
      button.textContent = "正在读取歌词…";
      $("task-message").textContent = "正在从手机本地或电脑恢复选片歌词，请稍候。";
      return;
    }
    const unsupported = nativeReviewCacheUnsupportedTaskId === taskId;
    if (updateLink) updateLink.hidden = !unsupported;
    if (unsupported) {
      button.disabled = false;
      button.textContent = "直接开始选片";
      $("task-message").textContent = "当前版本会直接播放电脑素材；更新 APP 后可在后台缓存并断点续传。";
      return;
    }

    if (nativeReviewCacheFailureTaskId === taskId) {
      button.disabled = false;
      const permanentFailures = Number(nativeReviewCacheStatus?.permanentFailedFiles || 0);
      button.textContent = permanentFailures ? "继续选片" : "边重试边选片";
      $("task-message").textContent = permanentFailures
        ? `${permanentFailures} 个候选已失效，其余视频仍可正常选择。`
        : "视频缓存正在后台自动重试，不影响先开始选片。";
      return;
    }
    if (isNativeReviewCacheReady(taskId)) {
      button.disabled = false;
      button.textContent = "开始选片";
      const total = nativeReviewCacheUrls.length;
      $("task-message").textContent = total
        ? "候选视频已全部缓存到手机（" + total + "/" + total + "），可以开始选片。"
        : "候选已就绪，可以开始选片。";
      return;
    }
    if (reviewCacheTaskId === taskId && nativeReviewCacheUrls.length) {
      const progress = logicalReviewCacheProgress();
      button.disabled = false;
      button.textContent = "边缓存边选片";
      const waiting = Number(nativeReviewCacheStatus?.waitingNetworkFiles || 0) > 0;
      $("task-message").textContent = waiting
        ? "网络已断开，缓存断点已保留；恢复连接后会在后台自动续传，当前可继续选片。"
        : "候选视频正在手机后台缓存（" + progress.percent.toFixed(1)
          + "%），现在即可开始选片。";
      return;
    }
    button.disabled = false;
    button.textContent = "开始选片";
  }

  function stopNativeReviewCacheStatusPolling() {
    if (nativeReviewCacheStatusTimer) clearInterval(nativeReviewCacheStatusTimer);
    nativeReviewCacheStatusTimer = null;
  }

  function stopNativeReviewCacheRetry() {
    if (nativeReviewCacheRetryTimer) clearTimeout(nativeReviewCacheRetryTimer);
    nativeReviewCacheRetryTimer = null;
  }

  function prioritizeNativeReviewCacheWindow() {
    if (!hasNativeReviewVideoCacheBridge() || isNativeReviewCacheReady()
      || !state.review || !state.taskId) return;
    if (nativeReviewCachePriorityTimer) clearTimeout(nativeReviewCachePriorityTimer);
    nativeReviewCachePriorityTimer = setTimeout(() => {
      nativeReviewCachePriorityTimer = null;
      if (!state.review || !state.taskId || isNativeReviewCacheReady()) return;
      prepareNativeReviewVideoCache({ force: true });
    }, 180);
  }

  function scheduleNativeReviewCacheRetry(taskId) {
    stopNativeReviewCacheRetry();
    nativeReviewCacheRetryCount += 1;
    const delay = Math.min(30000, 3000 * Math.pow(2, Math.min(3, nativeReviewCacheRetryCount - 1)));
    nativeReviewCacheFailureMessage += " 正在等待第 " + nativeReviewCacheRetryCount + " 次自动重试。";
    syncReviewCacheTaskUi();
    nativeReviewCacheRetryTimer = setTimeout(() => {
      nativeReviewCacheRetryTimer = null;
      if (String(state.taskId || "") !== String(taskId) || !state.review) return;
      nativeReviewCacheFailureMessage = "正在重新缓存失败的视频，请稍候…";
      syncReviewCacheTaskUi();
      prepareNativeReviewVideoCache({ force: true });
    }, delay);
  }

  function prepareNativeReviewVideoCache({ force = false } = {}) {
    const taskId = String(state.taskId || "");
    if (!taskId || !state.review) return false;
    const discoveredSources = allReviewVideoSources();
    const sourceMap = new Map();
    for (const source of discoveredSources) {
      const previous = String(reviewCacheTaskId || "") === taskId
        ? nativeReviewCacheSources.get(source.url)
        : null;
      const expectedBytes = Math.max(
        Number(previous?.expectedBytes || 0),
        Number(source.expectedBytes || 0)
      );
      sourceMap.set(source.url, { url: source.url, expectedBytes });
    }
    nativeReviewCacheSources = sourceMap;
    const sources = [...sourceMap.values()];
    const urls = sources.map((source) => source.url);
    reviewCacheTaskId = taskId;
    nativeReviewCacheUrls = urls;

    if (!urls.length) {
      nativeReviewCacheReadyTaskId = taskId;
      nativeReviewCacheFailureTaskId = null;
      nativeReviewCacheFailureMessage = "";
      nativeReviewCacheUnsupportedTaskId = null;
      syncReviewCacheTaskUi();
      return true;
    }

    if (!hasNativeReviewVideoCacheBridge()) {
      stopNativeReviewCacheStatusPolling();
      nativeReviewCacheFailureTaskId = taskId;
      nativeReviewCacheUnsupportedTaskId = taskId;
      nativeReviewCacheFailureMessage = "当前手机 APP 版本过旧，无法保证选片时完全使用本地视频。请点击“更新手机 APP”安装最新版。";
      syncReviewCacheTaskUi();
      if (!nativeReviewCacheCompatibilityWarned) {
        nativeReviewCacheCompatibilityWarned = true;
        toast("需要更新手机 APP，才能先缓存全部候选视频再选片");
      }
      return false;
    }

    const signature = taskId + "\n" + [...sources]
      .sort((left, right) => left.url.localeCompare(right.url))
      .map((source) => `${source.url}\0${source.expectedBytes}`)
      .join("\n");
    if (force || nativeReviewCacheSignature !== signature) {
      const wasReady = isNativeReviewCacheReady(taskId);
      stopNativeReviewCacheStatusPolling();
      stopNativeReviewCacheRetry();
      nativeReviewCacheReadyTaskId = null;
      cancelReviewVideoPreloads();
      nativeReviewCacheStatus = null;
      nativeReviewCacheFailureTaskId = null;
      nativeReviewCacheFailureMessage = "";
      nativeReviewCacheUnsupportedTaskId = null;
      if (wasReady && !$("review-screen").hidden) {
        pendingReviewOpenTaskId = taskId;
        closeReview({ skipHistory: true });
        clearCandidateVideo();
      }
      try {
        const prepareCache = typeof window.CutPilotApp.prepareReviewVideoCacheV2 === "function"
          ? () => window.CutPilotApp.prepareReviewVideoCacheV2(taskId, JSON.stringify(sources))
          : () => window.CutPilotApp.prepareReviewVideoCache(taskId, JSON.stringify(urls));
        const preparedStatus = parseNativeReviewCacheStatus(
          prepareCache()
        );
        nativeReviewCacheStatus = preparedStatus;
        if (preparedStatus.registered === false) {
          throw new Error(String(preparedStatus.error || "native_cache_not_registered"));
        }
        nativeReviewCacheSignature = signature;
        clearedNativeReviewCacheTasks.delete(taskId);
      } catch (error) {
        nativeReviewCacheSignature = "";
        nativeReviewCacheFailureTaskId = taskId;
        nativeReviewCacheFailureMessage = "无法启动手机视频缓存，请重试或更新 APP。";
        console.debug("native review cache prepare failed", error);
        scheduleNativeReviewCacheRetry(taskId);
        return false;
      }
    }
    syncReviewCacheTaskUi();
    startNativeReviewCacheStatusPolling(taskId);
    return isNativeReviewCacheReady(taskId);
  }

  function pollNativeReviewCacheStatus(taskId) {
    if (String(reviewCacheTaskId || "") !== String(taskId) || !hasNativeReviewVideoCacheBridge()) return;
    try {
      nativeReviewCacheStatus = parseNativeReviewCacheStatus(
        window.CutPilotApp.getReviewVideoCacheStatus(String(taskId))
      );
    } catch (error) {
      console.debug("native review cache status unavailable", error);
      return;
    }
    if (nativeReviewCacheStatus.registered === false) {
      nativeReviewCacheFailureTaskId = String(taskId);
      nativeReviewCacheFailureMessage = "手机本地视频缓存没有成功启动，正在自动重试。";
      nativeReviewCacheSignature = "";
      stopNativeReviewCacheStatusPolling();
      scheduleNativeReviewCacheRetry(taskId);
      syncReviewCacheTaskUi();
      return;
    }
    if (nativeReviewCacheStatus.allReady) {
      nativeReviewCacheReadyTaskId = String(taskId);
      nativeReviewCacheFailureTaskId = null;
      nativeReviewCacheFailureMessage = "";
      nativeReviewCacheRetryCount = 0;
      stopNativeReviewCacheRetry();
      stopNativeReviewCacheStatusPolling();
      syncReviewCacheTaskUi();
      if (String(state.taskId || "") === String(taskId) && state.review) {
        const forceCandidateVideoReload = preparePendingCandidateVideoRetry(taskId);
        renderReview("", { forceCandidateVideoReload });
        if (String(pendingReviewOpenTaskId || "") === String(taskId)) {
          pendingReviewOpenTaskId = null;
          openReview();
        }
      }
      return;
    }
    if (nativeReviewCacheStatus.failed > 0 && !nativeReviewCacheStatus.inProgress) {
      nativeReviewCacheFailureTaskId = String(taskId);
      const permanentFailures = Number(nativeReviewCacheStatus.permanentFailedFiles || 0);
      nativeReviewCacheFailureMessage = permanentFailures
        ? permanentFailures + " 个候选文件已失效，其余候选仍可继续选择。"
        : "有 " + nativeReviewCacheStatus.failed + " 个素材文件缓存失败，正在后台重试。";
      nativeReviewCacheSignature = "";
      stopNativeReviewCacheStatusPolling();
      if (permanentFailures) {
        degradeReviewVideoWindow(
          "native_permanent_failure",
          `${permanentFailures} 个候选视频已失效，已跳过并允许继续选片`
        );
      } else {
        scheduleNativeReviewCacheRetry(taskId);
      }
    }
    if (hasNativeReviewVideoEntryStatus()
      && String(state.taskId || "") === String(taskId) && state.review) {
      preloadReviewVideoWindow();
    }
    syncReviewCacheTaskUi();
  }

  function startNativeReviewCacheStatusPolling(taskId) {
    if (nativeReviewCacheStatusTimer || isNativeReviewCacheReady(taskId)) return;
    pollNativeReviewCacheStatus(taskId);
    if (isNativeReviewCacheReady(taskId) || nativeReviewCacheFailureTaskId === String(taskId)) return;
    nativeReviewCacheStatusTimer = setInterval(() => pollNativeReviewCacheStatus(taskId), 700);
  }

  function reviewVideoWindowUrls() {
    const urls = [];
    const seen = new Set();
    const candidatesPerLine = normalizeCandidateLimit(
      state.review?.candidate_limit ?? state.candidateLimit
    );
    const addCandidate = (candidate) => {
      const url = reviewCandidateUrl(candidate);
      if (!url || seen.has(url) || urls.length >= REVIEW_VIDEO_CACHE_LIMIT) return;
      seen.add(url);
      urls.push(url);
    };

    const windowLines = [];
    for (let lineOffset = 0; lineOffset < REVIEW_VIDEO_CACHE_LINE_COUNT; lineOffset += 1) {
      const reviewLine = state.review?.lines?.[state.lyricIndex + lineOffset];
      if (reviewLine) windowLines.push(reviewLine);
    }
    // Prioritize the currently visible candidate for each lyric so all five
    // vertical positions become playable while the rest of their groups fill.
    for (const reviewLine of windowLines) {
      const lineCandidates = Array.isArray(reviewLine.candidates)
        ? reviewLine.candidates.slice(0, candidatesPerLine)
        : [];
      let index = Number(state.candidateIndexes[reviewLine.line_num]);
      if (!Number.isInteger(index) || index < 0 || index >= lineCandidates.length) {
        index = candidateIndexForLine(reviewLine);
      }
      if (index >= 0) addCandidate(lineCandidates[index]);
    }
    // Then retain every candidate from the current lyric and the next four
    // lyrics: at the default limit this is a 5 × 30 = 150 video window.
    for (const reviewLine of windowLines) {
      const candidates = Array.isArray(reviewLine.candidates)
        ? reviewLine.candidates.slice(0, candidatesPerLine)
        : [];
      candidates.forEach(addCandidate);
    }
    return urls;
  }

  function revokeReviewVideoCacheEntry(url, entry) {
    if (!entry) return;
    if (state.reviewVideoUrl === url && state.reviewVideoPlaybackUrl === entry.objectUrl) {
      state.reviewVideoPlaybackUrl = "";
      switchCurrentCandidateToMemoryObjectUrl(url, url);
    }
    URL.revokeObjectURL(entry.objectUrl);
  }

  function evictReviewVideoCache() {
    for (const [url, entry] of reviewVideoCache) {
      if (desiredReviewVideoUrls.has(url)) continue;
      revokeReviewVideoCacheEntry(url, entry);
      reviewVideoCache.delete(url);
    }
    let totalBytes = [...reviewVideoCache.values()].reduce((sum, entry) => sum + Number(entry.size || 0), 0);
    const maxTotalBytes = hasNativeReviewVideoCacheBridge()
      ? REVIEW_VIDEO_NATIVE_MAX_TOTAL_BYTES
      : REVIEW_VIDEO_MAX_TOTAL_BYTES;
    while (reviewVideoCache.size > REVIEW_VIDEO_CACHE_LIMIT || totalBytes > maxTotalBytes) {
      const entries = [...reviewVideoCache.entries()];
      const oldest = entries.find(([url]) => url !== state.reviewVideoUrl) || entries[0];
      if (!oldest) break;
      const [url, entry] = oldest;
      revokeReviewVideoCacheEntry(url, entry);
      reviewVideoCache.delete(url);
      totalBytes -= Number(entry.size || 0);
    }
  }

  function reviewVideoMemoryBytesInUse() {
    const cachedBytes = [...reviewVideoCache.values()]
      .reduce((sum, entry) => sum + Number(entry.size || 0), 0);
    const reservedBytes = [...activeReviewVideoPreloads]
      .reduce((sum, preload) => sum + Number(preload.reservedBytes || 0), 0);
    return cachedBytes + reservedBytes;
  }

  function stopReviewVideoWindowRetry() {
    if (reviewVideoWindowRetryTimer) clearTimeout(reviewVideoWindowRetryTimer);
    reviewVideoWindowRetryTimer = null;
  }

  function cancelReviewVideoPreload(url, preload) {
    if (!preload) return;
    preload.cancelled = true;
    if (preload.timeoutTimer) clearTimeout(preload.timeoutTimer);
    preload.timeoutTimer = null;
    preload.controller.abort();
    if (reviewVideoPreloads.get(url) === preload) reviewVideoPreloads.delete(url);
  }

  function cancelReviewVideoPreloads() {
    for (const [url, preload] of reviewVideoPreloads) {
      cancelReviewVideoPreload(url, preload);
    }
  }

  function reviewVideoWindowProgress() {
    const urls = [...desiredReviewVideoUrls];
    const ready = urls.filter((url) => reviewVideoCache.has(url)).length;
    const failed = urls.filter((url) => reviewVideoPreloadFailures.has(url)).length;
    return { total: urls.length, ready, failed };
  }

  function reviewLineVideoUrls(line) {
    const candidatesPerLine = normalizeCandidateLimit(
      state.review?.candidate_limit ?? state.candidateLimit
    );
    const seen = new Set();
    for (const candidate of (Array.isArray(line?.candidates)
      ? line.candidates.slice(0, candidatesPerLine)
      : [])) {
      const url = reviewCandidateUrl(candidate);
      if (url) seen.add(url);
    }
    return [...seen];
  }

  function reviewVideoTargetProgress(urls) {
    const uniqueUrls = [...new Set((urls || []).filter(Boolean))];
    return {
      total: uniqueUrls.length,
      ready: uniqueUrls.filter((url) => reviewVideoCache.has(url)).length,
      failed: uniqueUrls.filter((url) => reviewVideoPreloadFailures.has(url)).length,
    };
  }

  function isReviewVideoTargetBlocked(urls) {
    if (!canEnforceNativeReviewVideoWindow() || reviewVideoWindowDegraded) return false;
    const uniqueUrls = [...new Set((urls || []).filter(Boolean))];
    // A lock may jump over several completed lyrics. Let that jump move the
    // window first; otherwise the out-of-window target can never be scheduled.
    if (uniqueUrls.some((url) => !desiredReviewVideoUrls.has(url))) return false;
    const progress = reviewVideoTargetProgress(uniqueUrls);
    return progress.total > 0 && progress.ready < progress.total;
  }

  function isReviewVideoWindowNavigationBlocked() {
    if (!canEnforceNativeReviewVideoWindow()) return false;
    const progress = reviewVideoWindowProgress();
    return !reviewVideoWindowDegraded && progress.total > 0 && progress.ready < progress.total;
  }

  function syncReviewVideoWindowGateUi() {
    const feedback = $("review-preload-feedback");
    if (!feedback) return;
    const progress = reviewVideoWindowProgress();
    const blocked = isReviewVideoWindowNavigationBlocked();
    const incomplete = progress.total > 0 && progress.ready < progress.total;
    const degraded = reviewVideoWindowDegraded && incomplete;
    const failed = incomplete && progress.failed > 0;
    const permanentNativeFailure = degraded
      && reviewVideoWindowDegradedReason === "native_permanent_failure";
    feedback.hidden = !blocked && !degraded;
    feedback.disabled = permanentNativeFailure || (!failed && !degraded);
    feedback.classList.toggle("is-error", failed || degraded);
    feedback.textContent = permanentNativeFailure
      ? "部分候选视频已失效，已跳过并允许继续（" + progress.ready + "/" + progress.total + "）"
      : degraded
      ? "部分视频未能预加载，已允许继续；点此重试（" + progress.ready + "/" + progress.total + "）"
      : failed
        ? "预加载失败，点此重试（" + progress.ready + "/" + progress.total + "）"
        : "正在填充当前及后四句缓存 " + progress.ready + "/" + progress.total
          + "，已就绪的歌词和候选可直接滑动";
    $("review-gesture-surface")?.setAttribute("aria-busy", String(blocked));
    if (!blocked && progress.total > 0 && progress.ready >= progress.total) {
      reviewVideoWindowRetryCount = 0;
      reviewVideoWindowDegraded = false;
      reviewVideoWindowDegradedReason = "";
      stopReviewVideoWindowRetry();
    }
    syncReviewNavigationControls();
  }

  function scheduleReviewVideoWindowRetry() {
    if (reviewVideoWindowRetryTimer || !canEnforceNativeReviewVideoWindow()
      || reviewVideoPreloadFailures.size === 0 || reviewVideoWindowDegraded) return;
    if (reviewVideoWindowRetryCount >= REVIEW_VIDEO_WINDOW_MAX_RETRY_ATTEMPTS) {
      reviewVideoWindowDegraded = true;
      reviewVideoWindowDegradedReason = "retry_exhausted";
      stopReviewVideoWindowRetry();
      syncReviewVideoWindowGateUi();
      toast("部分视频预加载多次失败，已允许继续；也可以点红色提示重试");
      return;
    }
    reviewVideoWindowRetryCount += 1;
    const delay = Math.min(30000, 1500 * Math.pow(2, Math.min(4, reviewVideoWindowRetryCount - 1)));
    reviewVideoWindowRetryTimer = setTimeout(() => {
      reviewVideoWindowRetryTimer = null;
      retryReviewVideoWindowPreload();
    }, delay);
  }

  function retryReviewVideoWindowPreload({ manual = false } = {}) {
    stopReviewVideoWindowRetry();
    if (manual) {
      reviewVideoWindowRetryCount = 0;
      reviewVideoWindowDegraded = false;
      reviewVideoWindowDegradedReason = "";
      if ([...activeReviewVideoPreloads].some((preload) => preload.timedOut)) {
        reviewVideoWindowDegraded = true;
        reviewVideoWindowDegradedReason = "memory_preload_timeout";
        syncReviewVideoWindowGateUi();
        return false;
      }
    }
    if (!canEnforceNativeReviewVideoWindow()) {
      syncReviewVideoWindowGateUi();
      return false;
    }
    const missingUrls = [...desiredReviewVideoUrls]
      .filter((url) => !reviewVideoCache.has(url));
    for (const url of missingUrls) {
      reviewVideoPreloadFailures.delete(url);
      preloadReviewVideo(url);
    }
    syncReviewVideoWindowGateUi();
    drainReviewVideoPreloads();
    return missingUrls.length > 0;
  }

  function degradeReviewVideoWindow(reason, message) {
    const alreadyDegradedForReason = reviewVideoWindowDegraded
      && reviewVideoWindowDegradedReason === reason;
    reviewVideoWindowDegraded = true;
    reviewVideoWindowDegradedReason = reason;
    stopReviewVideoWindowRetry();
    syncReviewVideoWindowGateUi();
    if (message && !alreadyDegradedForReason) toast(message);
  }

  function repairNativeReviewCacheAfterMemoryMiss() {
    const taskId = String(state.taskId || "");
    if (!taskId || !isNativeReviewCacheReady(taskId)) return;
    nativeReviewCacheReadyTaskId = null;
    nativeReviewCacheSignature = "";
    nativeReviewCacheFailureTaskId = taskId;
    nativeReviewCacheFailureMessage = "本地视频缓存校验失败，正在自动修复。";
    stopReviewVideoWindowRetry();
    cancelReviewVideoPreloads();
    prepareNativeReviewVideoCache({ force: true });
    toast("检测到本地缓存缺失，正在自动重新缓存");
  }

  function startReviewVideoPreload(url, preload) {
    preload.started = true;
    activeReviewVideoPreloads.add(preload);
    preload.timeoutTimer = setTimeout(() => {
      preload.timeoutTimer = null;
      if (preload.cancelled || !desiredReviewVideoUrls.has(url)) return;
      preload.timedOut = true;
      reviewVideoPreloadFailures.set(url, "memory_preload_timeout");
      preload.controller.abort();
      degradeReviewVideoWindow(
        "memory_preload_timeout",
        "本地视频读取超时，已允许继续；可以点红色提示重试"
      );
    }, REVIEW_VIDEO_PRELOAD_TIMEOUT_MS);
    const headers = new Headers();
    if (state.token) headers.set("X-Mobile-Token", state.token);
    preload.request = fetch(url, {
      cache: preload.requiresNativeCacheHit ? "no-store" : "force-cache",
      credentials: "same-origin",
      headers,
      signal: preload.controller.signal,
    }).then(async (response) => {
      if (!response.ok) throw new Error("HTTP " + response.status);
      if (preload.requiresNativeCacheHit
        && String(response.headers.get("X-CutPilot-Video-Cache") || "").toLowerCase() !== "hit") {
        await response.body?.cancel();
        throw new Error("native_cache_miss");
      }
      const contentLength = Number(response.headers.get("Content-Length") || 0);
      if (!Number.isFinite(contentLength)
        || (preload.requiresNativeCacheHit && contentLength <= 0)
        || contentLength > preload.maxItemBytes
        || (contentLength > 0
          && reviewVideoMemoryBytesInUse() + contentLength > preload.maxTotalBytes)) {
        await response.body?.cancel();
        throw new Error("memory_preload_limit");
      }
      preload.reservedBytes = contentLength;
      const blob = await response.blob();
      if (blob.size > preload.maxItemBytes) throw new Error("memory_preload_item_too_large");
      return blob;
    }).then((blob) => {
      preload.reservedBytes = 0;
      if (preload.cancelled || !desiredReviewVideoUrls.has(url)
        || (preload.requiresNativeCacheHit && !isNativeReviewVideoCached(url))) return;
      if (reviewVideoMemoryBytesInUse() + blob.size > preload.maxTotalBytes) {
        throw new Error("memory_preload_total_exceeded");
      }
      const objectUrl = URL.createObjectURL(blob);
      const previous = reviewVideoCache.get(url);
      reviewVideoCache.set(url, { objectUrl, size: blob.size });
      reviewVideoPreloadFailures.delete(url);
      switchCurrentCandidateToMemoryObjectUrl(url, objectUrl);
      if (previous) URL.revokeObjectURL(previous.objectUrl);
      evictReviewVideoCache();
      syncReviewVideoWindowGateUi();
    }).catch((error) => {
      if (preload.cancelled) return;
      if (error.name === "AbortError" && !preload.timedOut) return;
      console.debug("local candidate memory preload skipped", error);
      if (preload.requiresNativeCacheHit && desiredReviewVideoUrls.has(url)) {
        const reason = preload.timedOut
          ? "memory_preload_timeout"
          : String(error.message || error);
        reviewVideoPreloadFailures.set(url, reason);
        syncReviewVideoWindowGateUi();
        if (reason === "memory_preload_timeout") {
          degradeReviewVideoWindow(
            reason,
            "本地视频读取超时，已允许继续；可以点红色提示重试"
          );
        } else if (reason === "native_cache_miss") {
          repairNativeReviewCacheAfterMemoryMiss();
        } else if (reason === "memory_preload_limit"
          || reason === "memory_preload_item_too_large"
          || reason === "memory_preload_total_exceeded") {
          degradeReviewVideoWindow(
            reason,
            "候选视频预加载已达到内存预算，后续将按需读取，不影响继续选片"
          );
        } else {
          scheduleReviewVideoWindowRetry();
        }
      }
    }).finally(() => {
      if (preload.timeoutTimer) clearTimeout(preload.timeoutTimer);
      preload.timeoutTimer = null;
      preload.reservedBytes = 0;
      activeReviewVideoPreloads.delete(preload);
      if (reviewVideoPreloads.get(url) === preload) reviewVideoPreloads.delete(url);
      drainReviewVideoPreloads();
      syncReviewVideoWindowGateUi();
    });
  }

  function drainReviewVideoPreloads() {
    for (const [url, preload] of reviewVideoPreloads) {
      if (activeReviewVideoPreloads.size >= REVIEW_VIDEO_MEMORY_PRELOAD_CONCURRENCY) break;
      if (preload.started) continue;
      const sourceReady = preload.requiresNativeCacheHit
        ? isNativeReviewVideoCached(url)
        : !hasNativeReviewVideoCacheBridge() && window.location.port !== "18010";
      if (!desiredReviewVideoUrls.has(url) || !sourceReady) {
        cancelReviewVideoPreload(url, preload);
        continue;
      }
      startReviewVideoPreload(url, preload);
    }
  }

  function preloadReviewVideo(url) {
    const nativeBridge = hasNativeReviewVideoCacheBridge();
    const requiresNativeCacheHit = nativeBridge;
    const sourceReady = requiresNativeCacheHit
      ? isNativeReviewVideoCached(url)
      : window.location.port !== "18010";
    if (!sourceReady || !url || reviewVideoCache.has(url) || reviewVideoPreloads.has(url)
      || reviewVideoPreloadFailures.has(url)) return;
    reviewVideoPreloads.set(url, {
      cancelled: false,
      controller: new AbortController(),
      maxItemBytes: requiresNativeCacheHit
        ? REVIEW_VIDEO_NATIVE_MAX_ITEM_BYTES
        : REVIEW_VIDEO_MAX_ITEM_BYTES,
      maxTotalBytes: requiresNativeCacheHit
        ? REVIEW_VIDEO_NATIVE_MAX_TOTAL_BYTES
        : REVIEW_VIDEO_MAX_TOTAL_BYTES,
      request: null,
      requiresNativeCacheHit,
      reservedBytes: 0,
      started: false,
      timedOut: false,
      timeoutTimer: null,
    });
    drainReviewVideoPreloads();
  }

  function preloadReviewVideoWindow() {
    const urls = reviewVideoWindowUrls();
    const nextDesiredUrls = new Set(urls);
    const nextSignature = [...nextDesiredUrls].sort().join("\n");
    const nativeBridge = hasNativeReviewVideoCacheBridge();
    const nativeReadableUrls = nativeBridge
      ? urls.filter((url) => isNativeReviewVideoCached(url))
      : [];
    const browserNetworkPreloadReady = !nativeBridge && window.location.port !== "18010";

    // Release stale requests and reservations before scheduling the new forward window.
    for (const [url, preload] of reviewVideoPreloads) {
      const sourceReady = preload.requiresNativeCacheHit
        ? isNativeReviewVideoCached(url)
        : browserNetworkPreloadReady;
      if (!nextDesiredUrls.has(url) || !sourceReady) {
        cancelReviewVideoPreload(url, preload);
      }
    }
    // Revoke stale Blobs before assigning the new desired set so old clips cannot
    // consume the new window's count or memory budget.
    for (const [url, entry] of reviewVideoCache) {
      if (nextDesiredUrls.has(url)) continue;
      revokeReviewVideoCacheEntry(url, entry);
      reviewVideoCache.delete(url);
    }
    desiredReviewVideoUrls = nextDesiredUrls;
    if (nextSignature !== reviewVideoWindowSignature) {
      reviewVideoWindowSignature = nextSignature;
      reviewVideoPreloadFailures.clear();
      reviewVideoWindowRetryCount = 0;
      reviewVideoWindowDegraded = false;
      reviewVideoWindowDegradedReason = "";
      stopReviewVideoWindowRetry();
    }
    if (urls.length) reviewCacheTaskId = state.taskId || reviewCacheTaskId;
    evictReviewVideoCache();

    const prioritizedUrls = nativeBridge
      ? nativeReadableUrls
      : browserNetworkPreloadReady ? urls.slice(1) : [];
    prioritizedUrls.forEach(preloadReviewVideo);
    drainReviewVideoPreloads();
    syncReviewVideoWindowGateUi();
  }

  function clearNativeReviewCacheTask(taskId, attempt = 0) {
    const targetTaskId = String(taskId || "");
    if (!targetTaskId || clearedNativeReviewCacheTasks.has(targetTaskId)) return true;
    try {
      let cleared;
      if (typeof window.CutPilotApp?.clearReviewVideoCache === "function") {
        cleared = window.CutPilotApp.clearReviewVideoCache(targetTaskId);
      } else if (typeof window.CutPilotApp?.clearReviewCache === "function") {
        window.CutPilotApp.clearReviewCache();
        cleared = true;
      } else {
        return false;
      }
      if (cleared !== false) {
        clearedNativeReviewCacheTasks.add(targetTaskId);
        const pending = nativeReviewCacheClearRetries.get(targetTaskId);
        if (pending) clearTimeout(pending);
        nativeReviewCacheClearRetries.delete(targetTaskId);
        return true;
      }
    } catch (error) {
      console.debug("native review cache cleanup failed", error);
    }
    if (attempt < 5 && !nativeReviewCacheClearRetries.has(targetTaskId)) {
      const timer = setTimeout(() => {
        nativeReviewCacheClearRetries.delete(targetTaskId);
        clearNativeReviewCacheTask(targetTaskId, attempt + 1);
      }, Math.min(10000, 750 * Math.pow(2, attempt)));
      nativeReviewCacheClearRetries.set(targetTaskId, timer);
    }
    return false;
  }

  function releaseReviewVideoCache({ clearNative = false, taskId = null } = {}) {
    const targetTaskId = String(taskId || reviewCacheTaskId || state.taskId || "");
    desiredReviewVideoUrls = new Set();
    reviewVideoWindowSignature = "";
    reviewVideoPreloadFailures.clear();
    reviewVideoWindowRetryCount = 0;
    reviewVideoWindowDegraded = false;
    reviewVideoWindowDegradedReason = "";
    stopReviewVideoWindowRetry();
    stopNativeReviewCacheStatusPolling();
    stopNativeReviewCacheRetry();
    if (nativeReviewCachePriorityTimer) clearTimeout(nativeReviewCachePriorityTimer);
    nativeReviewCachePriorityTimer = null;
    cancelReviewVideoPreloads();
    clearCandidateVideo();
    for (const entry of reviewVideoCache.values()) URL.revokeObjectURL(entry.objectUrl);
    reviewVideoCache.clear();
    reviewCacheTaskId = null;
    nativeReviewCacheUrls = [];
    nativeReviewCacheSources = new Map();
    nativeReviewCacheStatus = null;
    nativeReviewCacheRetryCount = 0;
    nativeReviewCacheSignature = "";
    nativeReviewCacheReadyTaskId = null;
    nativeReviewCacheFailureTaskId = null;
    nativeReviewCacheFailureMessage = "";
    nativeReviewCacheUnsupportedTaskId = null;
    pendingReviewOpenTaskId = null;
    pendingCandidateVideoRetry = null;
    syncReviewVideoWindowGateUi();
    if (clearNative && targetTaskId && !clearedNativeReviewCacheTasks.has(targetTaskId)) {
      clearNativeReviewCacheTask(targetTaskId);
    }
  }

  function setReviewFastPlayback(active) {
    const video = $("candidate-video");
    const feedback = $("review-speed-feedback");
    video.playbackRate = active ? REVIEW_FAST_PLAYBACK_RATE : 1;
    $("review-gesture-surface").classList.toggle("is-speeding", active);
    feedback.hidden = !active;
    feedback.textContent = active ? REVIEW_FAST_PLAYBACK_RATE + "× 快速预览" : "";
  }

  function setReviewLoading(status) {
    const feedback = $("review-loading-feedback");
    const error = status === "error";
    feedback.hidden = status === "idle";
    feedback.classList.toggle("is-error", error);
    feedback.textContent = error ? "视频加载失败，请切换后重试" : "视频加载中";
  }

  function reviewCandidateNavigationTarget(delta) {
    const line = currentReviewLine();
    const navigable = navigableCandidateIndexes(line);
    if (!line || navigable.length < 2) return null;
    const current = Number(state.candidateIndexes[line.line_num]);
    const position = navigable.indexOf(current);
    const nextPosition = position < 0
      ? (delta > 0 ? 0 : navigable.length - 1)
      : (position + delta + navigable.length) % navigable.length;
    const index = navigable[nextPosition];
    return {
      candidate: line.candidates[index] || null,
      index,
      line,
    };
  }

  function syncReviewNavigationControls() {
    const lines = Array.isArray(state.review?.lines) ? state.review.lines : [];
    const navigable = navigableCandidateIndexes(currentReviewLine());
    const busy = state.lockBusy || state.deleteBusy || state.bulkSelectBusy
      || state.reviewCommitBusy || reviewCommitPending();
    const nextLyric = lines[state.lyricIndex + 1];
    const nextCandidate = reviewCandidateNavigationTarget(1)?.candidate;
    const nextLyricBlocked = isReviewVideoTargetBlocked(reviewLineVideoUrls(nextLyric));
    const nextCandidateBlocked = isReviewVideoTargetBlocked([
      reviewCandidateUrl(nextCandidate),
    ]);
    $("previous-lyric").disabled = busy || state.lyricIndex <= 0;
    $("next-lyric").disabled = busy || nextLyricBlocked || state.lyricIndex >= lines.length - 1;
    $("previous-candidate").disabled = busy || navigable.length <= 1;
    $("next-candidate").disabled = busy || nextCandidateBlocked || navigable.length <= 1;
  }

  function allowReviewWindowNavigation(delta, targetUrls = []) {
    if (delta <= 0 || !isReviewVideoTargetBlocked(targetUrls)) return true;
    const progress = reviewVideoTargetProgress(targetUrls);
    if (progress.failed > 0) {
      retryReviewVideoWindowPreload({ manual: true });
      toast("预加载失败，正在重新读取本地视频");
    } else {
      toast("目标视频组正在预加载（" + progress.ready + "/" + progress.total + "），完成后即可滑动");
    }
    return false;
  }

  function switchCurrentCandidateToMemoryObjectUrl(sourceUrl, objectUrl) {
    if (!sourceUrl || !objectUrl || state.reviewVideoUrl !== sourceUrl
      || state.reviewVideoPlaybackUrl === objectUrl) return;
    const video = $("candidate-video");
    const resumeAt = Number(video.currentTime || 0);
    state.reviewVideoPlaybackUrl = objectUrl;
    setReviewLoading("loading");
    video.src = objectUrl;
    video.load();
    video.addEventListener("loadedmetadata", () => {
      if (state.reviewVideoUrl !== sourceUrl || state.reviewVideoPlaybackUrl !== objectUrl) return;
      if (Number.isFinite(resumeAt) && resumeAt > 0 && Number.isFinite(video.duration)) {
        try { video.currentTime = Math.min(resumeAt, Math.max(0, video.duration - 0.05)); } catch (_) {}
      }
      playCandidateVideo();
    }, { once: true });
  }

  function playCandidateVideo() {
    const video = $("candidate-video");
    if (!state.reviewVideoUrl || video.getAttribute("aria-disabled") === "true") return;
    video.muted = true;
    video.defaultMuted = true;
    video.setAttribute("muted", "");
    const expectedUrl = state.reviewVideoUrl;
    const playback = video.play();
    if (!playback || typeof playback.then !== "function") return;
    playback.then(() => {
      if (state.reviewVideoUrl !== expectedUrl) return;
      state.autoplayBlocked = false;
      $("review-autoplay-feedback").hidden = true;
    }).catch((error) => {
      if (state.reviewVideoUrl !== expectedUrl || error?.name === "AbortError") return;
      state.autoplayBlocked = true;
      $("review-autoplay-feedback").hidden = false;
    });
  }
  function clearCandidateVideo() {
    const video = $("candidate-video");
    pendingCandidateVideoRetry = null;
    setReviewFastPlayback(false);
    video.pause();
    if (video.getAttribute("src")) {
      video.removeAttribute("src");
      video.load();
    }
    state.reviewVideoUrl = "";
    state.reviewVideoPlaybackUrl = "";
    state.autoplayBlocked = false;
    $("review-autoplay-feedback").hidden = true;
    setReviewLoading("idle");
  }

  function preparePendingCandidateVideoRetry(taskId) {
    const pending = pendingCandidateVideoRetry;
    if (!pending || String(pending.taskId) !== String(taskId || "")) return false;
    pendingCandidateVideoRetry = null;
    const candidateUrl = reviewCandidateUrl(currentReviewCandidate());
    if (!candidateUrl || candidateUrl !== pending.url) return false;
    return true;
  }

  function handleCandidateVideoError(event) {
    if (event?.currentTarget !== $("candidate-video") || !state.reviewVideoUrl) return;
    setReviewLoading("error");
    const taskId = String(state.taskId || "");
    if (!taskId || !hasNativeReviewVideoCacheBridge()) return;
    const failedUrl = state.reviewVideoUrl;
    pendingCandidateVideoRetry = { taskId, url: failedUrl };
    if (!isNativeReviewCacheReady(taskId)) return;
    nativeReviewCacheReadyTaskId = null;
    nativeReviewCacheSignature = "";
    nativeReviewCacheFailureTaskId = taskId;
    nativeReviewCacheFailureMessage = "检测到本地文件不可用，正在后台重新缓存。";
    cancelReviewVideoPreloads();
    prepareNativeReviewVideoCache({ force: true });
    toast("这个视频暂时不可用，后台会自动修复；可以先切换其他候选");
  }

  function renderReview(direction = "", { forceCandidateVideoReload = false } = {}) {
    const review = state.review;
    const lines = Array.isArray(review?.lines) ? review.lines : [];
    const line = currentReviewLine();
    const candidate = currentReviewCandidate();
    const total = Number(review?.total_lines ?? lines.length);
    const reviewed = Number(review?.reviewed_count ?? 0);
    const candidateIndex = line ? Number(state.candidateIndexes[line.line_num]) : -1;
    const navigable = line ? navigableCandidateIndexes(line) : [];
    const navigablePosition = navigable.indexOf(candidateIndex);
    const selected = isSelectedHere(line, candidate);
    const unavailable = isCandidateUnavailable(line, candidate);
    const skipped = line ? unavailableCandidateCount(line) : 0;
    const remaining = lines.filter((reviewLine) => !reviewLine.selected_candidate_id).length;
    const pendingDeletionCount = reviewPendingDeletions().length;
    const commitPending = reviewCommitPending();
    const busy = state.lockBusy || state.deleteBusy || state.bulkSelectBusy
      || state.reviewCommitBusy || commitPending;

    $("review-line-progress").textContent = total ? "歌词 " + (state.lyricIndex + 1) + "/" + total : "歌词 0/0";
    $("review-lock-progress").textContent = "已锁定 " + reviewed + "/" + total;
    $("review-progress-bar").style.width = (total ? reviewed / total * 100 : 0) + "%";
    $("review-progress-track").setAttribute("aria-valuemax", String(Math.max(1, total)));
    $("review-progress-track").setAttribute("aria-valuenow", String(reviewed));
    $("complete-review").disabled = state.reviewCommitBusy
      || (!commitPending && (state.lockBusy || state.deleteBusy || state.bulkSelectBusy || !review?.all_confirmed));
    $("complete-review").textContent = commitPending ? "重试提交" : "开始合成";
    syncReviewNavigationControls();
    $("select-first-remaining").disabled = busy || remaining <= 0;
    $("select-first-remaining-label").textContent = state.bulkSelectBusy ? "选择中" : remaining ? "全选剩余 " + remaining : "已全选";

    $("candidate-position").textContent = candidate
      ? (unavailable ? "候选不可选" : "视频 " + (navigablePosition + 1) + "/" + navigable.length)
      : "候选 0/0";
    $("candidate-skipped").hidden = skipped <= 0;
    $("candidate-skipped").textContent = "已跳过 " + skipped + " 个占用素材";
    $("candidate-locked").hidden = !selected;
    $("candidate-empty").hidden = Boolean(candidate);
    $("candidate-unavailable").hidden = !unavailable;
    $("candidate-unavailable-reason").textContent = unavailable ? unavailableReason(candidate) : "";
    const candidateStatus = unavailable
      ? unavailableReason(candidate)
      : skipped > 0 ? "本句已自动跳过 " + skipped + " 个被占用素材" : "";
    const draftStatus = commitPending
      ? "提交结果待确认 · 已锁定本次数据，点击重试提交"
      : review?.local_draft
      ? pendingDeletionCount
        ? "手机本地草稿 · 待提交删除 " + pendingDeletionCount + " 个素材"
        : "手机本地草稿 · 完成时一次提交"
      : "";
    $("review-status").textContent = [candidateStatus, draftStatus].filter(Boolean).join(" · ");

    const stage = $("review-gesture-surface");
    stage.classList.toggle("is-empty", !candidate);
    stage.classList.toggle("is-unavailable", unavailable);
    stage.setAttribute("aria-label", total
      ? "第 " + (state.lyricIndex + 1) + " 句，" + (candidate ? $("candidate-position").textContent : "没有候选视频")
      : "没有待确认歌词");

    $("review-time").textContent = line ? formatTime(line.start_time) + " — " + formatTime(line.end_time) : "00:00.0 — 00:00.0";
    const lineText = String(line?.text || "");
    $("review-segment-type").textContent = line ? "歌词段" : "";
    $("review-lyric").textContent = line ? lineText : "没有待确认歌词";
    $("review-query").textContent = line?.query ? "匹配语义：" + line.query : "";
    $("candidate-name").textContent = candidate?.name || "没有可选视频";
    if (candidate) {
      const score = Number(candidate.score || 0).toFixed(3);
      const mode = candidate.mode === "crop" ? "限速后裁切" : "直接变速适配";
      $("candidate-detail").textContent = "匹配 " + score + " · 源 " + Number(candidate.duration || 0).toFixed(1)
        + "s · 目标 " + Number(candidate.required_duration || 0).toFixed(1) + "s · "
        + Number(candidate.speed || 0).toFixed(2) + "× " + mode;
    } else {
      $("candidate-detail").textContent = "补充素材后重新生成候选";
    }

    $("lock-candidate-label").textContent = state.lockBusy ? "锁定中" : selected ? "已锁定" : "锁定";
    $("delete-candidate-label").textContent = state.deleteBusy ? "处理中" : "待删除";
    $("lock-candidate").disabled = busy || !candidate || unavailable || selected;
    $("delete-candidate").disabled = busy || !candidate || unavailable || selected;
    $("lock-candidate").setAttribute("aria-pressed", String(selected));

    if (candidate?.video_url) {
      const url = reviewCandidateUrl(candidate);
      const cached = reviewVideoCache.get(url);
      const playbackUrl = cached?.objectUrl || url;
      if (forceCandidateVideoReload || state.reviewVideoUrl !== url
        || state.reviewVideoPlaybackUrl !== playbackUrl) {
        setReviewFastPlayback(false);
        state.reviewVideoUrl = url;
        state.reviewVideoPlaybackUrl = playbackUrl;
        state.autoplayBlocked = false;
        $("review-autoplay-feedback").hidden = true;
        setReviewLoading("loading");
        $("candidate-video").src = playbackUrl;
        $("candidate-video").load();
      }
      $("candidate-video").setAttribute("aria-label", "候选视频：" + (candidate.name || "未命名") + "，自动静音循环播放");
      $("candidate-video").setAttribute("aria-disabled", String(unavailable));
      if (unavailable) $("candidate-video").pause();
      else playCandidateVideo();
    } else {
      clearCandidateVideo();
    }
    preloadReviewVideoWindow();
    if (direction) animateCandidateStage(direction);
  }


  function animateCandidateStage(direction) {
    const layer = $("candidate-motion-layer");
    layer.classList.remove("shift-left", "shift-right", "shift-up", "shift-down");
    if (state.reducedMotion) return;
    void layer.offsetWidth;
    layer.classList.add("shift-" + direction);
  }

  function resetGestureVisual() {
    const stage = $("review-gesture-surface");
    const layer = $("candidate-motion-layer");
    stage.classList.remove("is-dragging");
    layer.style.transform = "";
    layer.style.opacity = "";
  }

  function formatTime(value) {
    const total = Math.max(0, Number(value || 0));
    const minutes = Math.floor(total / 60);
    const seconds = total - minutes * 60;
    return String(minutes).padStart(2, "0") + ":" + seconds.toFixed(1).padStart(4, "0");
  }

  function changeLyric(delta) {
    if (!state.review || state.lockBusy || state.deleteBusy || state.bulkSelectBusy
      || state.reviewCommitBusy || reviewCommitPending()) return;
    const next = Math.max(0, Math.min(state.review.lines.length - 1, state.lyricIndex + delta));
    if (next === state.lyricIndex) return;
    if (!allowReviewWindowNavigation(
      delta,
      reviewLineVideoUrls(state.review.lines[next])
    )) return;
    state.lastTap = null;
    resetGestureVisual();
    state.lyricIndex = next;
    renderReview(delta > 0 ? "left" : "right");
    prioritizeNativeReviewCacheWindow();
  }

  function changeCandidate(delta) {
    if (state.lockBusy || state.deleteBusy || state.bulkSelectBusy
      || state.reviewCommitBusy || reviewCommitPending()) return;
    const target = reviewCandidateNavigationTarget(delta);
    if (!target) return;
    if (!allowReviewWindowNavigation(
      delta,
      [reviewCandidateUrl(target.candidate)]
    )) return;
    state.lastTap = null;
    resetGestureVisual();
    state.candidateIndexes[target.line.line_num] = target.index;
    renderReview(delta > 0 ? "up" : "down");
  }

  function lockCurrentCandidate() {
    if (state.lockBusy || state.deleteBusy || state.bulkSelectBusy
      || state.reviewCommitBusy || reviewCommitPending()) return;
    const line = currentReviewLine();
    const candidate = currentReviewCandidate();
    if (!line || !candidate || isCandidateUnavailable(line, candidate)) return;
    if (isSelectedHere(line, candidate)) {
      toast("这个视频已经锁定给当前歌词");
      return;
    }
    const originLineNum = line.line_num;
    const originPosition = state.lyricIndex;
    const wasUnlocked = !line.selected_candidate_id;
    state.lastTap = null;
    if (!setLocalLineSelection(line, candidate.candidate_id)) return;
    persistLocalReviewDraft();
    renderReview();
    toast("第 " + (originPosition + 1) + " 段已在手机本地锁定");
    if (navigator.vibrate) navigator.vibrate(45);
    if (wasUnlocked || !state.review?.all_confirmed) {
      setTimeout(() => advanceAfterLock(originLineNum), 120);
    }
  }

  function advanceAfterLock(originLineNum) {
    if (!state.review || $("review-screen").hidden
      || String(currentReviewLine()?.line_num) !== String(originLineNum)) return;
    const total = state.review.lines.length;
    for (let offset = 1; offset < total; offset += 1) {
      const index = (state.lyricIndex + offset) % total;
      if (!state.review.lines[index].selected_candidate_id) {
        if (index > state.lyricIndex
          && isReviewVideoTargetBlocked(reviewLineVideoUrls(state.review.lines[index]))) {
          setTimeout(() => advanceAfterLock(originLineNum), 120);
          return;
        }
        state.lastTap = null;
        state.lyricIndex = index;
        renderReview("left");
        prioritizeNativeReviewCacheWindow();
        return;
      }
    }
  }

  function selectFirstRemainingCandidates() {
    if (!state.review || state.lockBusy || state.deleteBusy || state.bulkSelectBusy
      || state.reviewCommitBusy || reviewCommitPending() || state.review.all_confirmed) return;
    let selectedCount = 0;
    state.lastTap = null;
    for (const line of state.review.lines) {
      if (line.selected_candidate_id) continue;
      const candidateIndex = navigableCandidateIndexes(line)[0];
      const candidate = Number.isInteger(candidateIndex) ? line.candidates[candidateIndex] : null;
      if (!candidate || !setLocalLineSelection(line, candidate.candidate_id)) continue;
      state.candidateIndexes[line.line_num] = candidateIndex;
      selectedCount += 1;
    }
    if (selectedCount) persistLocalReviewDraft();
    renderReview();
    toast(selectedCount
      ? "已在手机本地为剩余段落选择 " + selectedCount + " 个首项候选"
      : "没有可自动选择的剩余候选");
    if (selectedCount && navigator.vibrate) navigator.vibrate([30, 24, 55]);
  }

  function deleteCurrentCandidate() {
    if (state.lockBusy || state.deleteBusy || state.bulkSelectBusy
      || state.reviewCommitBusy || reviewCommitPending()) return;
    const line = currentReviewLine();
    const candidate = currentReviewCandidate();
    if (!line || !candidate || isCandidateUnavailable(line, candidate)) return;
    const selectedOwner = state.review.lines.find(
      (reviewLine) => String(reviewLine.selected_candidate_id || "") === String(candidate.candidate_id || "")
    );
    if (selectedOwner) {
      toast("这个视频已被第 " + selectedOwner.line_num + " 段锁定，请先改选再删除");
      return;
    }
    const warning = "把“" + (candidate.name || "这个视频") + "”加入待删除清单吗？"
      + "点击开始合成后，电脑源素材会被永久删除；本轮无法撤销。";
    if (!window.confirm(warning)) return;
    state.lastTap = null;
    const pendingDeletions = reviewPendingDeletions();
    if (!pendingDeletions.some(
      (item) => String(item.candidate_id) === String(candidate.candidate_id)
    )) {
      pendingDeletions.push({
        line_num: Number(line.line_num),
        candidate_id: String(candidate.candidate_id),
        name: String(candidate.name || ""),
      });
    }
    for (const reviewLine of state.review.lines) {
      const currentIndex = Number(state.candidateIndexes[reviewLine.line_num]);
      const preferredCandidateId = reviewLine.candidates?.[currentIndex]?.candidate_id;
      reviewLine.candidates = (reviewLine.candidates || []).filter(
        (item) => String(item.candidate_id || "") !== String(candidate.candidate_id || "")
      );
      state.candidateIndexes[reviewLine.line_num] = candidateIndexForLine(
        reviewLine,
        preferredCandidateId
      );
    }
    clearCandidateVideo();
    persistLocalReviewDraft();
    renderReview();
    toast("已加入手机待删除清单，开始合成时统一提交");
  }


  async function completeReview() {
    if (!state.review || state.reviewCommitBusy) return;
    const button = $("complete-review");
    const completedTaskId = String(state.taskId || "");
    let commitPayload = reviewCommitPayload();
    const selections = commitPayload?.selections || localReviewSelections();
    if (!commitPayload && (!state.review.all_confirmed
      || selections.length !== state.review.lines.length)) {
      toast("仍有歌词段没有锁定视频");
      return;
    }
    if (!commitPayload) {
      const deletions = reviewPendingDeletions().map((item) => ({
        line_num: Number(item.line_num),
        candidate_id: String(item.candidate_id),
      }));
      commitPayload = immutableReviewCommitPayload({
        commit_id: ensureReviewCommitId(),
        selections,
        deletions,
        confirmed_deletions: deletions.length > 0,
      });
      state.review.commit_payload = commitPayload;
    }
    let completed = false;
    state.reviewCommitBusy = true;
    state.lastTap = null;
    state.review.local_draft = true;
    await persistReviewPayload(completedTaskId, state.review);
    renderReview();
    setBusy(button, true, "正在提交…", "开始合成");
    try {
      const payload = await api("/api/mobile/workflows/" + encodeURIComponent(state.taskId) + "/review/complete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(commitPayload),
      });
      completed = true;
      void deletePersistedReviewPayload(completedTaskId);
      closeReview();
      releaseReviewVideoCache({ clearNative: true, taskId: completedTaskId });
      renderTask(payload.task);
      startPolling();
      toast(commitPayload.deletions.length
        ? "选择和待删除清单已一次提交，电脑开始合成"
        : "全部选择已一次提交，电脑开始合成");
    } catch (err) {
      toast("提交结果待确认，已锁定本次数据；请点“重试提交”原样重试。"
        + (err.message ? " " + err.message : ""));
    } finally {
      state.reviewCommitBusy = false;
      if (!completed) {
        renderReview();
        setBusy(button, false, "正在提交…", reviewCommitPending() ? "重试提交" : "开始合成");
      }
    }
  }

  function gesturePointerDown(event) {
    if ((event.pointerType === "mouse" && event.button !== 0) || state.lockBusy || state.deleteBusy
      || state.bulkSelectBusy || state.reviewCommitBusy || reviewCommitPending()) return;
    if (event.target.closest?.("button, a, input, select, textarea")) return;
    if (state.autoplayBlocked) playCandidateVideo();
    const surface = $("review-gesture-surface");
    const rect = surface.getBoundingClientRect();
    const gesture = {
      id: event.pointerId,
      pointerType: event.pointerType,
      x: event.clientX,
      y: event.clientY,
      dx: 0,
      dy: 0,
      axis: null,
      time: Date.now(),
      controls: event.clientY > rect.bottom - 56,
      holdTimer: null,
      longPressActive: false,
    };
    state.gesture = gesture;
    if (!gesture.controls) {
      surface.classList.add("is-dragging");
      try { surface.setPointerCapture(event.pointerId); } catch (_) {}
      if (currentReviewCandidate() && !isCandidateUnavailable(currentReviewLine(), currentReviewCandidate())) {
        gesture.holdTimer = setTimeout(() => {
          if (state.gesture !== gesture || gesture.axis || Math.hypot(gesture.dx, gesture.dy) >= 10) return;
          gesture.longPressActive = true;
          gesture.holdTimer = null;
          state.lastTap = null;
          setReviewFastPlayback(true);
          playCandidateVideo();
          if (navigator.vibrate) navigator.vibrate(18);
        }, REVIEW_LONG_PRESS_MS);
      }
    }
  }

  function gesturePointerMove(event) {
    const gesture = state.gesture;
    if (!gesture || gesture.id !== event.pointerId || gesture.controls) return;
    gesture.dx = event.clientX - gesture.x;
    gesture.dy = event.clientY - gesture.y;
    const distance = Math.hypot(gesture.dx, gesture.dy);
    if (gesture.holdTimer && distance >= 10) {
      clearTimeout(gesture.holdTimer);
      gesture.holdTimer = null;
    }
    if (gesture.longPressActive) {
      event.preventDefault();
      return;
    }
    if (!gesture.axis && distance >= 10) {
      gesture.axis = Math.abs(gesture.dx) >= Math.abs(gesture.dy) ? "x" : "y";
    }
    if (!gesture.axis) return;
    event.preventDefault();
    if (state.reducedMotion) return;
    const surface = $("review-gesture-surface");
    const limit = gesture.axis === "x" ? surface.clientWidth * .28 : surface.clientHeight * .22;
    const value = Math.max(-limit, Math.min(limit, gesture.axis === "x" ? gesture.dx : gesture.dy));
    const layer = $("candidate-motion-layer");
    layer.style.transform = gesture.axis === "x"
      ? "translate3d(" + value + "px, 0, 0)"
      : "translate3d(0, " + value + "px, 0)";
    layer.style.opacity = String(1 - Math.min(.18, Math.abs(value) / Math.max(1, limit) * .18));
  }

  function releaseGesturePointer(pointerId) {
    const surface = $("review-gesture-surface");
    try {
      if (surface.hasPointerCapture(pointerId)) surface.releasePointerCapture(pointerId);
    } catch (_) {}
  }

  function gesturePointerUp(event) {
    const gesture = state.gesture;
    if (!gesture || gesture.id !== event.pointerId) return;
    gesture.dx = event.clientX - gesture.x;
    gesture.dy = event.clientY - gesture.y;
    if (gesture.holdTimer) clearTimeout(gesture.holdTimer);
    const wasLongPress = gesture.longPressActive;
    state.gesture = null;
    releaseGesturePointer(event.pointerId);
    resetGestureVisual();
    if (wasLongPress) {
      setReviewFastPlayback(false);
      return;
    }
    if (gesture.controls) return;
    const distance = Math.hypot(gesture.dx, gesture.dy);
    if (distance < 18 && Date.now() - gesture.time < 360) {
      if (gesture.pointerType === "mouse") return;
      const tap = { x: event.clientX, y: event.clientY, time: Date.now() };
      if (state.lastTap && tap.time - state.lastTap.time < 320 && Math.hypot(tap.x - state.lastTap.x, tap.y - state.lastTap.y) < 24) {
        state.lastTap = null;
        state.lastTouchLockAt = Date.now();
        lockCurrentCandidate();
      } else {
        state.lastTap = tap;
      }
      return;
    }
    state.lastTap = null;
    const axis = gesture.axis || (Math.abs(gesture.dx) > Math.abs(gesture.dy) ? "x" : "y");
    if (axis === "x" && Math.abs(gesture.dx) >= 52 && Math.abs(gesture.dx) > Math.abs(gesture.dy) * 1.12) {
      changeLyric(gesture.dx < 0 ? 1 : -1);
    } else if (axis === "y" && Math.abs(gesture.dy) >= 52 && Math.abs(gesture.dy) > Math.abs(gesture.dx) * 1.12) {
      changeCandidate(gesture.dy < 0 ? 1 : -1);
    }
  }

  function gesturePointerCancel(event) {
    const gesture = state.gesture;
    if (gesture?.id === event.pointerId) {
      if (gesture.holdTimer) clearTimeout(gesture.holdTimer);
      if (gesture.longPressActive) setReviewFastPlayback(false);
      state.gesture = null;
      releaseGesturePointer(event.pointerId);
      resetGestureVisual();
    }
  }

  function gestureKeyDown(event) {
    const handled = ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Enter", " "].includes(event.key);
    if (!handled) return;
    event.preventDefault();
    if (event.key === "ArrowLeft") changeLyric(-1);
    if (event.key === "ArrowRight") changeLyric(1);
    if (event.key === "ArrowUp") changeCandidate(-1);
    if (event.key === "ArrowDown") changeCandidate(1);
    if (event.key === "Enter" || event.key === " ") lockCurrentCandidate();
  }

  function trapReviewFocus(event) {
    if (event.key !== "Tab" || $("review-screen").hidden) return;
    const focusable = [...$("review-screen").querySelectorAll(
      'button:not([disabled]), a[href], video[controls], [tabindex]:not([tabindex="-1"])'
    )].filter((node) => !node.hidden);
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function trapLyricsReviewFocus(event) {
    const screen = $("lyrics-review-screen");
    if (event.key !== "Tab" || screen.hidden) return;
    const focusable = [...screen.querySelectorAll('button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])')]
      .filter((node) => !node.hidden);
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function trapSegmentReviewFocus(event) {
    const screen = $("segment-review-screen");
    if (event.key !== "Tab" || screen.hidden) return;
    const focusable = [...screen.querySelectorAll(
      'button:not([disabled]), input:not([disabled]), audio[controls], [tabindex]:not([tabindex="-1"])'
    )].filter((node) => !node.hidden);
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function showResult(task) {
    const url = authorizedUrl(task.final_video_url);
    if (state.videoUrl !== url) {
      state.videoUrl = url;
      $("result-video").src = url;
      $("download-video").href = url;
    }
    const song = task.song || {};
    $("result-meta").textContent = [song.name, song.artist, task.duration_seconds ? `处理 ${task.duration_seconds} 秒` : ""].filter(Boolean).join(" · ") || "可以直接预览，或保存到手机。";
    $("result-panel").hidden = false;
    notifyCompletedWork(task);
  }

  async function cancelWorkflow() {
    if (!state.taskId || !window.confirm("确定停止当前工作流吗？")) return;
    try {
      const payload = await api(`/api/mobile/workflows/${encodeURIComponent(state.taskId)}/cancel`, { method: "POST" });
      renderTask(payload.task);
      toast("任务已停止或停止请求已发送");
    } catch (err) {
      toast(`停止失败：${err.message}`);
    }
  }

  async function restoreLatest() {
    try {
      const payload = await api("/api/mobile/workflows/latest");
      if (payload.task) {
        renderTask(payload.task);
        if (!terminal.has(payload.task.status)) startPolling();
      } else {
        releaseReviewVideoCache();
        state.review = null;
        state.taskId = null;
        state.taskStatus = null;
        // A temporarily empty task list can follow a backend restart. Keep the
        // native disk cache until an explicit task-scoped cleanup is requested.
        $("task-panel").hidden = true;
        $("task-empty").hidden = false;
      }
    } catch (err) {
      toast(`无法读取当前任务：${err.message}`);
    }
  }

  async function loadRecent() {
    const root = $("recent-list");
    try {
      const payload = await api("/api/mobile/outputs?limit=8");
      const items = payload.items || [];
      root.replaceChildren();
      if (!items.length) {
        const empty = document.createElement("p");
        empty.className = "empty-state";
        empty.textContent = "暂无成片";
        root.append(empty);
        return;
      }
      items.forEach((item) => {
        const row = document.createElement("div");
        row.className = "recent-item";
        const copy = document.createElement("span");
        const title = document.createElement("b");
        title.textContent = `${item.song?.name || "未命名"} · ${item.song?.artist || "未知歌手"}`;
        const meta = document.createElement("small");
        meta.textContent = item.finished_at || item.task_id;
        copy.append(title, meta);
        const link = document.createElement("a");
        link.href = authorizedUrl(item.final_video_url);
        link.textContent = "查看";
        link.setAttribute("aria-label", `查看 ${title.textContent}`);
        row.append(copy, link);
        root.append(row);
      });
    } catch (err) {
      root.textContent = `读取失败：${err.message}`;
    }
  }

  function toggleLogs() {
    const logs = $("task-logs");
    logs.hidden = !logs.hidden;
    $("toggle-logs").setAttribute("aria-expanded", String(!logs.hidden));
    $("toggle-logs").textContent = logs.hidden ? "查看日志" : "收起日志";
  }

  function bind() {
    initializeTabs();
    setCandidateLimit(localStorage.getItem(candidateLimitStorageKey) || DEFAULT_CANDIDATE_LIMIT, {
      persist: false,
    });
    document.querySelectorAll("[data-app-tab]").forEach((tab) => {
      tab.addEventListener("click", () => activateTab(tab.dataset.appTab, { scrollToTop: true }));
      tab.addEventListener("keydown", handleTabKeydown);
    });
    $("pair-button").addEventListener("click", pair);
    $("pair-token").addEventListener("keydown", (event) => { if (event.key === "Enter") pair(); });
    $("pair-settings").addEventListener("click", nativeSettings);
    $("server-settings").addEventListener("click", nativeSettings);
    $("profile-server-settings").addEventListener("click", nativeSettings);
    $("toast-close").addEventListener("click", hideToast);
    $("task-empty-create").addEventListener("click", () => activateTab("creation", { scrollToTop: true }));
    $("song-search-form").addEventListener("submit", searchSongs);
    $("candidate-limit").addEventListener("change", (event) => {
      setCandidateLimit(event.currentTarget.value);
    });
    $("candidate-limit").addEventListener("input", (event) => {
      const value = Number.parseInt(event.currentTarget.value, 10);
      if (Number.isInteger(value) && value >= MIN_CANDIDATE_LIMIT && value <= MAX_CANDIDATE_LIMIT) {
        state.candidateLimit = value;
        updateLaunchState();
      }
    });
    $("select-all-sources").addEventListener("click", () => selectLibrarySources(true));
    $("clear-sources").addEventListener("click", () => selectLibrarySources(false));
    $("start-workflow").addEventListener("click", startWorkflow);
    $("cancel-workflow").addEventListener("click", cancelWorkflow);
    $("open-lyrics-review").addEventListener("click", openLyricsReview);
    $("close-lyrics-review").addEventListener("click", closeLyricsReview);
    $("move-first-to-previous").addEventListener("click", () => shiftLyricsReviewCharacter("previous"));
    $("move-last-to-next").addEventListener("click", () => shiftLyricsReviewCharacter("next"));
    $("split-lyrics-segment").addEventListener("click", splitLyricsReviewSegment);
    $("confirm-lyrics-review").addEventListener("click", confirmLyricsReview);
    $("open-segment-review").addEventListener("click", openSegmentReview);
    $("close-segment-review").addEventListener("click", closeSegmentReview);
    $("segment-start-minus").addEventListener("click", () => nudgeSegmentBoundary("start", -1));
    $("segment-start-plus").addEventListener("click", () => nudgeSegmentBoundary("start", 1));
    $("segment-end-minus").addEventListener("click", () => nudgeSegmentBoundary("end", -1));
    $("segment-end-plus").addEventListener("click", () => nudgeSegmentBoundary("end", 1));
    $("preview-segment").addEventListener("click", toggleSegmentPreview);
    $("confirm-segment-review").addEventListener("click", confirmSegmentReview);
    const segmentAudio = $("segment-audio");
    segmentAudio.addEventListener("timeupdate", () => {
      if (!segmentAudio.paused && segmentAudio.currentTime >= state.segmentEnd - 0.03) {
        stopSegmentPreview({ reset: true });
        $("segment-preview-status").textContent = "所选片段试听结束。";
      }
    });
    segmentAudio.addEventListener("ended", () => stopSegmentPreview({ reset: true }));
    segmentAudio.addEventListener("error", () => {
      stopSegmentPreview();
      $("segment-preview-status").textContent = "试听加载失败，但仍可以选择并提交片段。";
    });
    $("open-review").addEventListener("click", openReview);
    $("toggle-logs").addEventListener("click", toggleLogs);
    $("close-review").addEventListener("click", () => closeReview());
    $("previous-lyric").addEventListener("click", () => changeLyric(-1));
    $("next-lyric").addEventListener("click", () => changeLyric(1));
    $("previous-candidate").addEventListener("click", () => changeCandidate(-1));
    $("next-candidate").addEventListener("click", () => changeCandidate(1));
    $("lock-candidate").addEventListener("click", lockCurrentCandidate);
    $("delete-candidate").addEventListener("click", deleteCurrentCandidate);
    $("select-first-remaining").addEventListener("click", selectFirstRemainingCandidates);
    $("complete-review").addEventListener("click", completeReview);
    $("review-preload-feedback").addEventListener("click", () => {
      if (retryReviewVideoWindowPreload({ manual: true })) {
        toast("正在重新读取本地视频");
      }
    });
    const candidateVideo = $("candidate-video");
    candidateVideo.addEventListener("loadstart", () => { if (state.reviewVideoUrl) setReviewLoading("loading"); });
    candidateVideo.addEventListener("waiting", () => { if (state.reviewVideoUrl) setReviewLoading("loading"); });
    candidateVideo.addEventListener("canplay", () => { setReviewLoading("idle"); playCandidateVideo(); });
    candidateVideo.addEventListener("playing", () => setReviewLoading("idle"));
    candidateVideo.addEventListener("error", handleCandidateVideoError);
    $("review-gesture-surface").addEventListener("pointerdown", gesturePointerDown);
    $("review-gesture-surface").addEventListener("pointermove", gesturePointerMove);
    $("review-gesture-surface").addEventListener("pointerup", gesturePointerUp);
    $("review-gesture-surface").addEventListener("pointercancel", gesturePointerCancel);
    $("review-gesture-surface").addEventListener("keydown", gestureKeyDown);
    $("review-gesture-surface").addEventListener("dblclick", (event) => {
      if (event.target.closest?.("button, a, input, select, textarea")) return;
      event.preventDefault();
      if (Date.now() - state.lastTouchLockAt < 600 || event.sourceCapabilities?.firesTouchEvents) return;
      lockCurrentCandidate();
    });
    $("review-gesture-surface").addEventListener("contextmenu", (event) => event.preventDefault());
    window.addEventListener("popstate", handleReviewPopState);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && reviewCacheTaskId) {
        pollNativeReviewCacheStatus(reviewCacheTaskId);
      }
    });
    window.addEventListener("online", () => {
      if (reviewCacheTaskId && state.review) {
        prepareNativeReviewVideoCache({ force: shouldForceNativeCacheRetry(reviewCacheTaskId) });
      }
    });
    document.addEventListener("keydown", (event) => {
      trapReviewFocus(event);
      trapLyricsReviewFocus(event);
      trapSegmentReviewFocus(event);
      if (event.key !== "Escape") return;
      event.preventDefault();
      if (!$("lyrics-review-screen").hidden) closeLyricsReview();
      else if (!$("segment-review-screen").hidden) closeSegmentReview();
      else if (!$("review-screen").hidden) closeReview();
    });
    $("pair-token").value = state.token;
    pair();
  }

  document.addEventListener("DOMContentLoaded", bind);
})();
