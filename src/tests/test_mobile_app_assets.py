from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_mobile_lyric_range_split_and_toast_interactions():
    template = (PROJECT_ROOT / "src" / "templates" / "mobile_app.html").read_text(encoding="utf-8")
    script = (PROJECT_ROOT / "src" / "web" / "static" / "mobile" / "mobile.js").read_text(encoding="utf-8")
    review_css = (PROJECT_ROOT / "src" / "web" / "static" / "mobile" / "mobile-review.css").read_text(encoding="utf-8")
    mobile_css = (PROJECT_ROOT / "src" / "web" / "static" / "mobile" / "mobile.css").read_text(encoding="utf-8")

    for element_id in (
        "split-lyrics-segment",
        "segment-review-screen",
        "segment-selection-instruction",
        "segment-lyrics-preview",
        "segment-start-value",
        "segment-end-value",
        "segment-start-minus",
        "segment-start-plus",
        "segment-end-minus",
        "segment-end-plus",
        "preview-segment",
        "confirm-segment-review",
        "toast-message",
        "toast-close",
    ):
        assert f'id="{element_id}"' in template

    assert "选择歌词开头和结尾" in template
    assert "先点第一句，再点最后一句" in template
    assert "−0.1 秒" in template
    assert "+0.1 秒" in template
    assert 'id="segment-start-range"' not in template
    assert 'id="segment-end-range"' not in template
    assert "function splitLyricsReviewSegment()" in script
    assert "selected.line.segments.splice(selected.index + 1, 0, split.right)" in script
    assert "selected.line.segments.length >= 80" in script
    assert "function selectSegmentLyric(index)" in script
    assert "state.segmentStart = Number(lyric.start_time || 0)" in script
    assert "state.segmentEnd = Number(lyric.end_time || state.segmentStart)" in script
    assert "const startIndex = lyrics.findIndex" not in script
    assert "state.segmentStartLyricIndex = null" in script
    assert "state.segmentEndLyricIndex = null" in script
    assert "const step = segmentStepSeconds()" in script
    assert "state.segmentStart + delta" in script
    assert "state.segmentEnd + delta" in script
    assert "setTimeout(hideToast, 3000)" in script
    assert '$("toast-close").addEventListener("click", hideToast)' in script
    assert "alreadyDegradedForReason" in script
    assert "reviewVideoPreloadFailures.has(url)) return" in script
    assert "候选视频预加载已达到内存预算" in script
    assert "前向视频窗口超过 8 GiB" not in script
    assert ".lyrics-split-button" in review_css
    assert ".segment-lyric-row.is-start" in review_css
    assert ".segment-boundary-grid" in review_css
    assert ".toast-close" in mobile_css
    assert "20260727-lyricrange1" in template


def test_mobile_console_assets_include_fixed_library_candidate_limit_and_review_controls():
    template = (PROJECT_ROOT / "src" / "templates" / "mobile_app.html").read_text(encoding="utf-8")
    script = (PROJECT_ROOT / "src" / "web" / "static" / "mobile" / "mobile.js").read_text(encoding="utf-8")
    review_css = (PROJECT_ROOT / "src" / "web" / "static" / "mobile" / "mobile-review.css").read_text(encoding="utf-8")
    mobile_css = (PROJECT_ROOT / "src" / "web" / "static" / "mobile" / "mobile.css").read_text(encoding="utf-8")

    for element_id in (
        "pair-token",
        "song-search-form",
        "video-library",
        "library-auto-status",
        "candidate-limit",
        "source-count",
        "start-workflow",
        "cancel-workflow",
        "phase-rail",
        "review-cache-progress",
        "review-cache-title",
        "review-cache-state",
        "review-cache-percent",
        "review-cache-track",
        "review-cache-bar",
        "review-cache-detail",
        "open-lyrics-review",
        "lyrics-review-screen",
        "lyrics-review-lines",
        "lyrics-review-selected",
        "move-first-to-previous",
        "move-last-to-next",
        "confirm-lyrics-review",
        "open-review",
        "update-review-app",
        "review-screen",
        "review-gesture-surface",
        "candidate-motion-layer",
        "candidate-video",
        "candidate-empty",
        "candidate-unavailable",
        "candidate-unavailable-reason",
        "candidate-skipped",
        "review-speed-feedback",
        "review-autoplay-feedback",
        "review-loading-feedback",
        "select-first-remaining",
        "previous-lyric",
        "next-lyric",
        "previous-candidate",
        "next-candidate",
        "lock-candidate",
        "delete-candidate",
        "complete-review",
        "review-status",
        "result-video",
        "download-video",
        "publish-bilibili",
    ):
        assert f'id="{element_id}"' in template
    assert (
        'id="video-library" readonly value="" '
        'placeholder="由 LIBRARY_ROOT 配置"'
    ) in template
    assert 'id="candidate-limit" type="number"' in template
    assert 'min="1" max="30" step="1" value="30"' in template
    assert 'id="browse-library"' not in template
    assert 'id="library-browser"' not in template
    assert 'data-phase="reviewing"' in template
    assert 'data-phase="lyrics_review"' in template
    assert '/static/mobile/mobile-review.css' in template
    assert 'X-Mobile-Token' in script
    assert '/api/mobile/library/default' in script
    assert '/api/mobile/workflows/start' in script
    assert '/lyrics-review' in script
    assert 'review_lyric_segments: true' in script
    assert 'query: state.candidate.name' in script
    assert 'artist: state.candidate.artist' in script
    assert 'candidate_limit: state.candidateLimit' in script
    assert 'candidate_limit: 30' not in script
    assert 'DEFAULT_CANDIDATE_LIMIT = 30' in script
    assert 'MIN_CANDIDATE_LIMIT = 1' in script
    assert 'MAX_CANDIDATE_LIMIT = 30' in script
    assert 'shiftLyricsReviewCharacter("previous")' in script
    assert 'shiftLyricsReviewCharacter("next")' in script
    assert 'segments[index - 1] += moved' in script
    assert 'segments[index + 1] = `${moved}${segments[index + 1]}`' in script
    assert 'new Intl.Segmenter' in script
    assert 'lyrics-segments-input' not in script
    assert '用“/”分隔短句' not in template
    for removed_id in ("min-gap", "beats-segment", "include-outro"):
        assert f'id="{removed_id}"' not in template
    for removed_field in ("min_gap_seconds", "beats_per_segment", "include_outro"):
        assert removed_field not in script
    assert "纯音乐卡点设置" not in template
    assert "时间轴与卡点" not in template
    assert "前奏/间奏/尾奏" not in template
    assert "歌词时间轴" in template
    assert "只对齐真实歌词短句" in template
    assert "纯音乐段" not in script
    assert "纯音乐卡点" not in script
    assert 'segment_type === "instrumental"' not in script
    assert 'setLocalLineSelection(line, candidate.candidate_id)' in script
    assert 'reviewPendingDeletions()' in script
    assert '/review/lock' not in script
    assert '/review/delete' not in script
    assert '/review/complete' in script
    assert '/review/select-first-remaining' not in script
    assert 'selectedCount' in script
    assert '<video id="candidate-video" autoplay muted loop playsinline webkit-playsinline preload="auto"' in template
    assert '<video id="candidate-video" controls' not in template
    assert '自动播放' in template
    assert '双击锁定 · 长按 2×' in template
    assert 'REVIEW_VIDEO_CACHE_LINE_COUNT = 5' in script
    assert (
        'REVIEW_VIDEO_CACHE_LIMIT = '
        'MAX_CANDIDATE_LIMIT * REVIEW_VIDEO_CACHE_LINE_COUNT'
    ) in script
    assert 'REVIEW_VIDEO_MEMORY_PRELOAD_CONCURRENCY = 12' in script
    assert 'REVIEW_VIDEO_NATIVE_MAX_ITEM_BYTES = 1024 * 1024 * 1024' in script
    assert 'REVIEW_VIDEO_NATIVE_MAX_TOTAL_BYTES = 8 * 1024 * 1024 * 1024' in script
    assert 'REVIEW_VIDEO_MAX_ITEM_BYTES = 48 * 1024 * 1024' in script
    assert 'REVIEW_VIDEO_MAX_TOTAL_BYTES = 96 * 1024 * 1024' in script
    assert 'browserNetworkPreloadReady ? urls.slice(1) : []' in script
    assert 'response.headers.get("Content-Length")' in script
    assert 'URL.createObjectURL(blob)' in script
    assert 'URL.revokeObjectURL' in script
    assert 'CutPilotApp?.clearReviewCache' in script
    assert 'prepareReviewVideoCache(taskId, JSON.stringify(urls))' in script
    assert 'prepareReviewVideoCacheV2(taskId, JSON.stringify(sources))' in script
    assert 'candidate?.video_bytes' in script
    assert 'expectedBytes' in script
    assert 'getReviewVideoCacheStatus(String(taskId))' in script
    assert 'clearReviewVideoCache(targetTaskId)' in script
    assert 'new URL(url, window.location.href).href' in script
    assert 'nativeReviewCacheStatus.allReady' in script
    for cache_progress_field in (
        "downloadedBytes",
        "totalBytes",
        "totalBytesKnown",
        "progressPercent",
        "speedBytesPerSecond",
        "etaSeconds",
        "partialFiles",
        "resumedFiles",
        "downloadingFiles",
        "waitingNetworkFiles",
        "permanentFailedFiles",
        "nextRetrySeconds",
    ):
        assert cache_progress_field in script
    assert 'renderReviewCacheProgress(taskStatus)' in script
    assert 'setAttribute("aria-valuenow"' in script
    assert ".review-cache-progress" in mobile_css
    assert ".review-cache-track" in mobile_css
    assert '/static/mobile/cutpilot-controller-latest.apk' in template
    assert '下载最新版 APP 1.0.8' in template
    assert 'mobile.css?v=20260727-lyricrange1' in template
    assert 'mobile.js?v=20260727-lyricrange1' in template
    assert "cacheComplete" in script
    assert "const explicitCacheComplete = value.cacheComplete ?? value.cache_complete" in script
    assert "const allReady = failed === 0 && cacheComplete" in script
    assert "reconnectTransport" in script
    assert "cutpilot:transport-reconnect" in script
    assert "indexedDB.open" in script
    assert "loadPersistedReviewPayload" in script
    assert "persistReviewPayload" in script
    assert "GET_RETRY_DELAYS_MS" in script
    assert "边缓存边选片" in script
    assert "网络已断开，缓存断点已保留" in script
    assert 'clearNative && hadReviewCache' not in script
    assert 'REVIEW_LONG_PRESS_MS' in script
    assert 'video.playbackRate = active ? REVIEW_FAST_PLAYBACK_RATE : 1' in script
    assert 'longPressActive' in script
    assert 'addEventListener("loadstart"' in script
    assert 'addEventListener("waiting"' in script
    assert 'addEventListener("canplay"' in script
    assert 'addEventListener("playing"' in script
    assert 'setReviewLoading("error")' in script
    assert 'pointerdown' in script
    assert 'pointermove' in script
    assert 'pointerup' in script
    assert 'setPointerCapture' in script
    assert 'releasePointerCapture' in script
    assert 'lockCurrentCandidate' in script
    assert 'deleteCurrentCandidate' in script
    assert 'window.confirm' in script
    assert 'confirmed_deletions: deletions.length > 0' in script
    assert 'pushState' in script
    assert 'popstate' in script
    assert 'node.inert' in script
    assert 'event.preventDefault()' in script
    for availability_field in (
        'available',
        'availability',
        'unavailable_reason',
        'locked_by_line_num',
        'is_selected_here',
    ):
        assert availability_field in script
    assert 'setInterval(refreshTask' in script
    assert '<svg' in template
    assert 'review-action-rail' in template
    assert 'review-axis-controls' in template
    assert 'touch-action: none' in review_css
    assert 'pointer-events: none' in review_css
    assert '.candidate-stage.is-speeding video' in review_css
    assert '.bulk-select-action' in review_css
    assert '.candidate-badges .loading-badge::before' in review_css
    assert '@keyframes review-loading-spin' in review_css
    assert '100dvh' in review_css
    assert 'safe-area-inset' in review_css
    assert '@media (max-width: 390px)' in review_css
    assert '@media (orientation: landscape)' in review_css
    assert '@media (prefers-reduced-motion: reduce)' in review_css
    assert 'href="https://member.bilibili.com/platform/upload/video/frame"' in template
    assert 'aria-label="打开哔哩哔哩官方视频投稿入口"' in template
    assert 'target="_blank"' not in template
    assert "先下载成片" in template
    assert ".bilibili-button" in mobile_css
    assert ".result-actions" in mobile_css


def test_android_project_is_openable_and_points_to_mobile_console():
    android_root = PROJECT_ROOT / "android-app"
    activity = (android_root / "app" / "src" / "main" / "java" / "cn" / "cutpilot" / "controller" / "MainActivity.java").read_text(encoding="utf-8")
    manifest = (android_root / "app" / "src" / "main" / "AndroidManifest.xml").read_text(encoding="utf-8")
    build = (android_root / "app" / "build.gradle").read_text(encoding="utf-8")

    assert (android_root / "settings.gradle").is_file()
    assert (android_root / "gradle" / "wrapper" / "gradle-wrapper.jar").is_file()
    assert 'baseUrl + "/mobile"' in activity
    assert 'setAllowFileAccess(false)' in activity
    assert 'setAllowContentAccess(false)' in activity
    assert 'ServerUrl.sameOrigin' in activity
    assert 'settings.setMediaPlaybackRequiresUserGesture(false)' in activity
    assert 'settings.setCacheMode(WebSettings.LOAD_DEFAULT)' in activity
    assert '@JavascriptInterface\n        public void clearReviewCache()' in activity
    assert 'webView.clearCache(true)' in activity
    assert "request.isForMainFrame()" in activity
    assert '"http".equalsIgnoreCase(scheme)' in activity
    assert '"https".equalsIgnoreCase(scheme)' in activity
    assert 'BILIBILI_UPLOAD_DEEP_LINK = "bilibili://uper/user_center/add_archive/?from=0"' in activity
    assert 'BILIBILI_PACKAGE = "tv.danmaku.bili"' in activity
    assert "appIntent.setPackage(BILIBILI_PACKAGE)" in activity
    assert "openExternal(Uri.parse(BILIBILI_PUBLISH_URL))" in activity
    assert "openExternal(target);" in activity
    assert 'android.permission.INTERNET' in manifest
    assert 'applicationId "cn.cutpilot.controller"' in build


def test_mobile_review_video_errors_are_scoped_and_same_url_reloads_after_cache_repair():
    script = (
        PROJECT_ROOT / "src" / "web" / "static" / "mobile" / "mobile.js"
    ).read_text(encoding="utf-8")

    assert "nativeReviewVideoWarmers" not in script
    assert "REVIEW_NATIVE_WARMER_COUNT" not in script
    assert 'video.addEventListener("error", handleCandidateVideoError);' not in script
    assert 'function handleCandidateVideoError(event)' in script
    assert 'if (event?.currentTarget !== $("candidate-video") || !state.reviewVideoUrl) return;' in script
    assert 'pendingCandidateVideoRetry = { taskId, url: failedUrl };' in script
    assert 'const forceCandidateVideoReload = preparePendingCandidateVideoRetry(taskId);' in script
    assert 'renderReview("", { forceCandidateVideoReload });' in script
    assert 'function renderReview(direction = "", { forceCandidateVideoReload = false } = {})' in script
    assert (
        'if (forceCandidateVideoReload || state.reviewVideoUrl !== url\n'
        '        || state.reviewVideoPlaybackUrl !== playbackUrl)'
    ) in script

    retry_function = script.split(
        "function preparePendingCandidateVideoRetry(taskId)", 1
    )[1].split("function handleCandidateVideoError(event)", 1)[0]
    assert 'candidateUrl !== pending.url' in retry_function
    assert "return true;" in retry_function


def test_native_ready_review_videos_are_preloaded_from_disk_cache_into_bounded_memory():
    script = (
        PROJECT_ROOT / "src" / "web" / "static" / "mobile" / "mobile.js"
    ).read_text(encoding="utf-8")

    assert (
        "for (let lineOffset = 0; "
        "lineOffset < REVIEW_VIDEO_CACHE_LINE_COUNT; lineOffset += 1)"
    ) in script
    assert "state.lyricIndex + lineOffset" in script
    assert "activeReviewVideoPreloads.size >= REVIEW_VIDEO_MEMORY_PRELOAD_CONCURRENCY" in script
    assert 'response.headers.get("X-CutPilot-Video-Cache")' in script
    assert "preload.requiresNativeCacheHit && contentLength <= 0" in script
    assert "reviewVideoMemoryBytesInUse() + contentLength > preload.maxTotalBytes" in script
    assert "activeReviewVideoPreloads.delete(preload)" in script
    assert "for (const [url, preload] of reviewVideoPreloads)" in script
    assert "cancelReviewVideoPreload(url, preload)" in script
    assert "const nativeReadableUrls = nativeBridge" in script
    assert "urls.filter((url) => isNativeReviewVideoCached(url))" in script
    assert 'window.location.port !== "18010"' in script
    assert "browserNetworkPreloadReady ? urls.slice(1) : []" in script
    assert "const playbackUrl = cached?.objectUrl || url" in script
