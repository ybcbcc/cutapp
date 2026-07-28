package cn.cutpilot.controller;

import android.content.Context;
import android.webkit.CookieManager;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URI;
import java.net.URISyntaxException;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Task-scoped, on-disk cache for candidate review videos.
 *
 * <p>Only fully downloaded files are served. Downloads are first written beside the final file
 * with a {@code .part} suffix and atomically renamed after their byte count is verified. The
 * manifest is also replaced atomically, so completed files survive Activity and process restarts.
 */
final class ReviewVideoCache implements AutoCloseable {
    private static final int MANIFEST_VERSION = 2;
    private static final int PART_METADATA_VERSION = 1;
    private static final int MAX_REGISTERED_URLS = 20_000;
    private static final int DOWNLOAD_CONCURRENCY = 3;
    private static final int CONNECT_TIMEOUT_MS = 15_000;
    private static final int READ_TIMEOUT_MS = 90_000;
    private static final int MAX_REDIRECTS = 4;
    private static final long[] RETRY_DELAYS_MS = {
        2_000L,
        5_000L,
        10_000L,
        20_000L,
        30_000L,
        60_000L,
    };
    private static final Pattern SAFE_HASH = Pattern.compile("^[0-9a-f]{64}$");
    private static final Pattern CONTENT_RANGE = Pattern.compile(
        "^bytes\\s+(\\d+)-(\\d+)/(\\d+|\\*)$",
        Pattern.CASE_INSENSITIVE
    );
    private static final Pattern UNSATISFIED_CONTENT_RANGE = Pattern.compile(
        "^(?:bytes\\s+)?\\*/(\\d+)$",
        Pattern.CASE_INSENSITIVE
    );
    private static final Pattern CANDIDATE_PATH = Pattern.compile(
        "^/api/mobile/workflows/([^/]+)/review/[^/]+/candidates/([^/]+)/video/?$"
    );
    private static final Pattern PREVIEW_QUERY = Pattern.compile(
        "(?:^|&)preview=([A-Za-z0-9._-]{1,32})(?:&|$)"
    );

    private final Context context;
    private final File cacheRoot;
    private final Object lock = new Object();
    private final ThreadPoolExecutor downloadExecutor;
    private final ScheduledThreadPoolExecutor retryExecutor;
    private final Map<String, TaskCache> tasksById = new LinkedHashMap<>();
    private final Map<String, LinkedHashSet<CacheEntry>> entriesByUrl = new LinkedHashMap<>();
    private final Map<String, LinkedHashSet<CacheEntry>> entriesByCacheKey = new LinkedHashMap<>();

    private volatile boolean closed;
    private volatile boolean downloadsEnabled = true;
    private volatile String userAgent = "CutPilotAndroid/1.0.8";

    ReviewVideoCache(Context context) {
        this.context = context.getApplicationContext();
        File noBackupRoot = this.context.getNoBackupFilesDir();
        this.cacheRoot = new File(noBackupRoot, "review-video-cache-v3");
        // Version 1.0.6 cached the original High10/HEVC/4K files. They cannot be reused
        // as the mobile-safe preview payloads introduced in 1.0.7, and leaving them behind
        // can consume enough storage to prevent the replacement cache from completing.
        deleteLegacyCacheRoot(noBackupRoot, "review-video-cache");
        deleteLegacyCacheRoot(noBackupRoot, "review-video-cache-v2");
        ensureDirectory(cacheRoot);
        ThreadFactory threadFactory = new ThreadFactory() {
            private int index;

            @Override
            public synchronized Thread newThread(Runnable runnable) {
                Thread thread = new Thread(runnable, "cutpilot-video-cache-" + (++index));
                thread.setDaemon(true);
                return thread;
            }
        };
        downloadExecutor = new ThreadPoolExecutor(
            DOWNLOAD_CONCURRENCY,
            DOWNLOAD_CONCURRENCY,
            30L,
            TimeUnit.SECONDS,
            new LinkedBlockingQueue<>(),
            threadFactory
        );
        downloadExecutor.allowCoreThreadTimeOut(true);
        retryExecutor = new ScheduledThreadPoolExecutor(1, runnable -> {
            Thread thread = new Thread(runnable, "cutpilot-video-cache-retry");
            thread.setDaemon(true);
            return thread;
        });
        retryExecutor.setRemoveOnCancelPolicy(true);
        retryExecutor.setExecuteExistingDelayedTasksAfterShutdownPolicy(false);
        loadManifests();
    }

    void setUserAgent(String value) {
        if (value != null && !value.isBlank()) {
            userAgent = value;
        }
    }

    /**
     * Registers every URL and queues each unique source file in first-seen order.
     */
    String prepare(String taskIdValue, String urlsJson, String baseUrl) {
        String taskId = normalizeTaskId(taskIdValue);
        List<SourceSpec> sources = parseAndValidateSources(taskId, urlsJson, baseUrl);
        LinkedHashMap<String, UrlGroup> groups = groupUrls(sources);

        synchronized (lock) {
            ensureOpen();
            TaskCache task = tasksById.get(taskId);
            if (task != null && !task.baseUrl.isBlank()
                && !ServerUrl.sameOrigin(task.baseUrl, baseUrl)) {
                task.deleted = true;
                removeQueuedJobsLocked(task);
                for (CacheEntry entry : task.entries) {
                    entry.active = false;
                    unindexEntryLocked(entry);
                }
                deleteRecursivelySafe(task.directory);
                tasksById.remove(taskId);
                task = null;
            }
            if (task == null) {
                task = new TaskCache(taskId, taskDirectory(taskId));
                ensureDirectory(task.directory);
                tasksById.put(taskId, task);
            }
            task.deleted = false;
            task.baseUrl = baseUrl;
            task.diskFull = false;
            task.lastError = "";
            removeQueuedJobsLocked(task);

            Map<String, CacheEntry> previous = new LinkedHashMap<>();
            for (CacheEntry entry : task.entries) {
                previous.put(entry.cacheKey, entry);
            }

            List<CacheEntry> nextEntries = new ArrayList<>(groups.size());
            for (UrlGroup group : groups.values()) {
                CacheEntry entry = previous.remove(group.cacheKey);
                if (entry == null) {
                    entry = new CacheEntry(
                        task,
                        group.cacheKey,
                        group.downloadUrl,
                        cacheFile(task.directory, group.cacheKey)
                    );
                } else {
                    unindexEntryLocked(entry);
                    boolean sourceChanged = !entry.downloadUrl.equals(group.downloadUrl);
                    entry.downloadUrl = group.downloadUrl;
                    if (sourceChanged && entry.state == DownloadState.FAILED_PERMANENT) {
                        entry.state = DownloadState.IDLE;
                        entry.lastError = "";
                        entry.consecutiveFailures = 0;
                    }
                }
                entry.aliases.clear();
                entry.aliases.addAll(group.urls);
                entry.active = true;
                if (group.expectedByteLength > 0L) {
                    entry.expectedByteLength = group.expectedByteLength;
                }
                boolean completedFileMatches = entry.file.isFile()
                    && entry.file.length() > 0L
                    && (group.expectedByteLength <= 0L
                        || entry.file.length() == group.expectedByteLength);
                if (completedFileMatches) {
                    entry.state = DownloadState.COMPLETE;
                    entry.byteLength = entry.file.length();
                    entry.downloadedByteLength = entry.byteLength;
                    entry.expectedByteLength = entry.byteLength;
                    deleteIfExists(entry.partFile());
                    deleteIfExists(entry.partMetadataFile());
                } else {
                    if (entry.file.exists()) {
                        deleteIfExists(entry.file);
                    }
                    if (entry.state == DownloadState.COMPLETE) {
                        entry.state = DownloadState.IDLE;
                    }
                    if (entry.partFile().isFile()
                        && entry.expectedByteLength > 0L
                        && entry.partFile().length() > entry.expectedByteLength) {
                        deleteIfExists(entry.partFile());
                        deleteIfExists(entry.partMetadataFile());
                    }
                    entry.byteLength = 0L;
                    entry.downloadedByteLength = entry.partFile().isFile()
                        ? Math.max(0L, entry.partFile().length())
                        : 0L;
                    PartMetadata metadata = readPartMetadataQuietly(entry.partMetadataFile());
                    if (entry.expectedByteLength <= 0L && metadata != null) {
                        entry.expectedByteLength = Math.max(0L, metadata.expectedLength);
                    }
                }
                indexEntryLocked(entry);
                nextEntries.add(entry);
            }

            for (CacheEntry removed : previous.values()) {
                removed.active = false;
                unindexEntryLocked(removed);
                deleteIfExists(removed.partFile());
                deleteIfExists(removed.partMetadataFile());
                deleteIfExists(removed.file);
            }
            task.entries.clear();
            task.entries.addAll(nextEntries);
            try {
                writeManifestLocked(task);
            } catch (IllegalStateException exception) {
                if (!isNoSpaceError(exception)) {
                    throw exception;
                }
                markDiskFull(task);
                return statusLocked(task).toString();
            }

            for (CacheEntry entry : task.entries) {
                if (entry.state == DownloadState.IDLE
                    || entry.state == DownloadState.WAITING_NETWORK) {
                    entry.lastError = "";
                    enqueueNowLocked(entry);
                }
            }
            return statusLocked(task).toString();
        }
    }

    String status(String taskIdValue) {
        String taskId;
        try {
            taskId = normalizeTaskId(taskIdValue);
        } catch (IllegalArgumentException exception) {
            return emptyStatus("invalid_task_id").toString();
        }
        synchronized (lock) {
            TaskCache task = tasksById.get(taskId);
            return task == null ? emptyStatus("not_registered").toString() : statusLocked(task).toString();
        }
    }

    boolean isCached(String taskIdValue, String urlValue) {
        String taskId;
        try {
            taskId = normalizeTaskId(taskIdValue);
        } catch (IllegalArgumentException exception) {
            return false;
        }
        String url = urlValue == null ? "" : urlValue.trim();
        if (url.isEmpty()) {
            return false;
        }
        synchronized (lock) {
            TaskCache task = tasksById.get(taskId);
            if (task == null || task.deleted) {
                return false;
            }
            Set<CacheEntry> matches = entriesByUrl.get(url);
            if (matches == null || matches.isEmpty()) {
                matches = entriesByCacheKey.get(canonicalCacheKey(url));
            }
            if (matches == null || matches.isEmpty()) {
                return false;
            }
            for (CacheEntry entry : matches) {
                if (entry.task == task
                    && entry.active
                    && entry.state == DownloadState.COMPLETE
                    && entry.file.isFile()
                    && entry.file.length() > 0L) {
                    return true;
                }
            }
            return false;
        }
    }

    static String failureStatus(String error) {
        return emptyStatus(error == null || error.isBlank() ? "invalid_request" : error).toString();
    }

    boolean clearTask(String taskIdValue) {
        String taskId;
        try {
            taskId = normalizeTaskId(taskIdValue);
        } catch (IllegalArgumentException exception) {
            return false;
        }
        synchronized (lock) {
            TaskCache task = tasksById.remove(taskId);
            if (task == null) {
                // The deterministic directory may remain after a manifest read failure.
                return deleteRecursivelySafe(taskDirectory(taskId));
            }
            task.deleted = true;
            removeQueuedJobsLocked(task);
            for (CacheEntry entry : task.entries) {
                entry.active = false;
                disconnectEntry(entry);
                unindexEntryLocked(entry);
            }
            return deleteRecursivelySafe(task.directory);
        }
    }

    void clearAll() {
        synchronized (lock) {
            for (TaskCache task : tasksById.values()) {
                task.deleted = true;
                for (CacheEntry entry : task.entries) {
                    entry.active = false;
                    cancelRetryLocked(entry);
                    disconnectEntry(entry);
                }
            }
            tasksById.clear();
            entriesByUrl.clear();
            entriesByCacheKey.clear();
            downloadExecutor.getQueue().clear();
            deleteRecursivelySafe(cacheRoot);
            ensureDirectory(cacheRoot);
        }
    }

    WebResourceResponse intercept(WebResourceRequest request) {
        if (closed || request == null) {
            return null;
        }
        String method = request.getMethod();
        if (!"GET".equalsIgnoreCase(method)) {
            return null;
        }
        String url = request.getUrl().toString();
        String rangeHeader = requestHeader(request.getRequestHeaders(), "Range");

        synchronized (lock) {
            Set<CacheEntry> matches = entriesByUrl.get(url);
            if (matches == null || matches.isEmpty()) {
                matches = entriesByCacheKey.get(canonicalCacheKey(url));
            }
            if (matches == null || matches.isEmpty()) {
                return null;
            }
            for (CacheEntry entry : matches) {
                if (!entry.active || entry.task.deleted || !entry.file.isFile()) {
                    if (entry.active && !entry.task.deleted
                        && entry.state == DownloadState.COMPLETE) {
                        entry.state = DownloadState.IDLE;
                        entry.byteLength = 0L;
                        entry.lastError = "cache_file_missing";
                        enqueueNowLocked(entry);
                    }
                    continue;
                }
                long length = entry.file.length();
                if (length <= 0L) {
                    deleteIfExists(entry.file);
                    entry.state = DownloadState.IDLE;
                    entry.byteLength = 0L;
                    entry.lastError = "cache_file_empty";
                    enqueueNowLocked(entry);
                    continue;
                }
                ByteRange range = ByteRange.parse(rangeHeader, length);
                if (!range.valid) {
                    return rangeNotSatisfiable(entry.mimeType, length);
                }
                try {
                    // Chromium applies the original HTTP Range to intercepted streams itself.
                    // Always expose the complete resource from byte zero so a non-zero range is
                    // not positioned twice before the media decoder receives it.
                    InputStream data = openCachedStream(entry.file);
                    return cachedResponse(entry, range, length, data);
                } catch (IOException ignored) {
                    entry.state = DownloadState.IDLE;
                    entry.byteLength = 0L;
                    entry.lastError = "cache_read_failed";
                    enqueueNowLocked(entry);
                }
            }
            // A cache miss is allowed to use the original request. Downloads continue in the
            // foreground service and later requests are intercepted once the complete file exists.
            return null;
        }
    }

    static InputStream openCachedStream(File file) throws IOException {
        return new BufferedInputStream(new FileInputStream(file), 64 * 1024);
    }

    @Override
    public void close() {
        synchronized (lock) {
            if (closed) {
                return;
            }
            closed = true;
            for (TaskCache task : tasksById.values()) {
                if (task.manifestDirty) {
                    try {
                        writeManifestLocked(task);
                    } catch (IllegalStateException ignored) {
                        // The registration manifest was already written by prepare(). Completed
                        // files remain discoverable after restart even if this MIME refresh fails.
                    }
                }
                for (CacheEntry entry : task.entries) {
                    entry.active = false;
                    cancelRetryLocked(entry);
                    disconnectEntry(entry);
                }
            }
        }
        downloadExecutor.shutdownNow();
        retryExecutor.shutdownNow();
    }

    private void download(CacheEntry entry) {
        synchronized (lock) {
            if (!canDownloadLocked(entry)) {
                return;
            }
            if (entry.file.isFile()) {
                entry.state = DownloadState.COMPLETE;
                entry.byteLength = entry.file.length();
                entry.downloadedByteLength = entry.byteLength;
                entry.expectedByteLength = entry.byteLength;
                entry.consecutiveFailures = 0;
                entry.nextRetryAtMillis = 0L;
                return;
            }
            entry.state = DownloadState.DOWNLOADING;
            entry.attempts++;
            entry.nextRetryAtMillis = 0L;
        }

        try {
            downloadOnce(entry);
        } catch (PermanentDownloadException exception) {
            markPermanentFailure(entry, exception);
        } catch (IOException exception) {
            if (isNoSpaceError(exception)) {
                markDiskFull(entry.task);
                markPermanentFailure(
                    entry,
                    new PermanentDownloadException("insufficient_storage")
                );
                return;
            }
            scheduleNetworkRetry(entry, exception);
        }
    }

    private void markPermanentFailure(
        CacheEntry entry,
        PermanentDownloadException failure
    ) {
        synchronized (lock) {
            if (!entry.active || entry.task.deleted || closed) {
                return;
            }
            cancelRetryLocked(entry);
            entry.state = DownloadState.FAILED_PERMANENT;
            entry.lastError = errorCode(failure);
            entry.nextRetryAtMillis = 0L;
            entry.task.lastError = entry.lastError;
            entry.task.manifestDirty = true;
            try {
                writeManifestLocked(entry.task);
            } catch (IllegalStateException ignored) {
                // A later prepare/close can persist the terminal classification.
            }
        }
    }

    private void scheduleNetworkRetry(CacheEntry entry, IOException failure) {
        synchronized (lock) {
            if (!canDownloadLocked(entry)) {
                return;
            }
            entry.consecutiveFailures++;
            entry.lastError = errorCode(failure);
            entry.task.lastError = entry.lastError;
            long requestedDelay = failure instanceof RetryableDownloadException
                ? ((RetryableDownloadException) failure).retryAfterMillis
                : 0L;
            long delay = retryDelayMillis(
                entry.consecutiveFailures,
                requestedDelay,
                retryJitterMillis(entry.consecutiveFailures)
            );
            scheduleRetryLocked(entry, delay);
        }
    }

    private void downloadOnce(CacheEntry entry) throws IOException {
        File part = entry.partFile();
        ensureDirectory(entry.task.directory);
        Connectivity.ensureConnected(context);

        long resumeOffset = part.isFile() ? Math.max(0L, part.length()) : 0L;
        PartMetadata previousMetadata = resumeOffset > 0L
            ? readPartMetadataQuietly(entry.partMetadataFile())
            : null;
        if (resumeOffset > 0L
            && (previousMetadata == null || previousMetadata.ifRange().isEmpty())) {
            // Legacy partial files did not persist a validator. Resuming them could splice two
            // different versions of a same-length source, so establish a fresh safe checkpoint.
            deleteIfExists(part);
            deleteIfExists(entry.partMetadataFile());
            resumeOffset = 0L;
            previousMetadata = null;
        }
        entry.downloadedByteLength = resumeOffset;
        synchronized (lock) {
            if (entry.expectedByteLength <= 0L && previousMetadata != null) {
                entry.expectedByteLength = Math.max(0L, previousMetadata.expectedLength);
            }
        }
        HttpURLConnection connection = openDownloadConnection(
            entry,
            resumeOffset,
            previousMetadata
        );
        entry.activeConnection = connection;
        try {
            int status = connection.getResponseCode();
            boolean append = status == HttpURLConnection.HTTP_PARTIAL && resumeOffset > 0L;
            if (status == 416 && resumeOffset > 0L) {
                long serverLength = completedPartLength(connection);
                boolean expectedMatches = previousMetadata == null
                    || previousMetadata.expectedLength <= 0L
                    || previousMetadata.expectedLength == serverLength;
                boolean validatorMatches = !validatorChanged(previousMetadata, connection);
                if (serverLength == resumeOffset && expectedMatches && validatorMatches) {
                    finishDownloadedPart(entry, part, resumeOffset, entry.mimeType);
                    return;
                }
                deleteIfExists(part);
                deleteIfExists(entry.partMetadataFile());
                entry.downloadedByteLength = 0L;
                synchronized (lock) {
                    if (serverLength > 0L) {
                        entry.expectedByteLength = serverLength;
                    }
                }
                throw new IOException("range_reset");
            }
            if (status != HttpURLConnection.HTTP_OK && !append) {
                if (isRetryableHttpStatus(status)) {
                    throw new RetryableDownloadException(
                        "http_" + status,
                        retryAfterMillis(connection)
                    );
                }
                throw new PermanentDownloadException("http_" + status);
            }
            if (append && !validContentRange(connection, resumeOffset)) {
                deleteIfExists(part);
                deleteIfExists(entry.partMetadataFile());
                entry.downloadedByteLength = 0L;
                throw new IOException("invalid_content_range");
            }
            if (append && validatorChanged(previousMetadata, connection)) {
                deleteIfExists(part);
                deleteIfExists(entry.partMetadataFile());
                entry.downloadedByteLength = 0L;
                throw new IOException("validator_changed");
            }
            long responseRangeTotal = contentRangeTotal(connection);
            if (append && previousMetadata != null
                && previousMetadata.expectedLength > 0L
                && responseRangeTotal > 0L
                && previousMetadata.expectedLength != responseRangeTotal) {
                deleteIfExists(part);
                deleteIfExists(entry.partMetadataFile());
                entry.downloadedByteLength = 0L;
                throw new IOException("range_total_changed");
            }
            if (!append) {
                resumeOffset = 0L;
                deleteIfExists(part);
            }
            long responseLength = contentLength(connection);
            long expectedLength = responseRangeTotal > 0L
                ? responseRangeTotal
                : (responseLength < 0L ? -1L : resumeOffset + responseLength);
            if (expectedLength <= 0L && previousMetadata != null && append) {
                expectedLength = previousMetadata.expectedLength;
            }
            String mimeType = sanitizeMimeType(connection.getContentType(), entry.downloadUrl);
            PartMetadata responseMetadata = responseMetadata(
                connection,
                expectedLength,
                append ? previousMetadata : null
            );
            writePartMetadata(entry.partMetadataFile(), responseMetadata);
            synchronized (lock) {
                if (expectedLength > 0L) {
                    entry.expectedByteLength = expectedLength;
                }
                entry.resumed = entry.resumed || append;
            }
            long copied = resumeOffset;
            entry.downloadedByteLength = copied;
            try (
                InputStream input = new BufferedInputStream(connection.getInputStream(), 64 * 1024);
                FileOutputStream fileOutput = new FileOutputStream(part, append);
                BufferedOutputStream output = new BufferedOutputStream(fileOutput, 64 * 1024)
            ) {
                byte[] buffer = new byte[64 * 1024];
                int count;
                while ((count = input.read(buffer)) >= 0) {
                    if (count == 0) {
                        continue;
                    }
                    if (!entry.active || entry.task.deleted || entry.task.diskFull
                        || closed || !downloadsEnabled
                        || Thread.currentThread().isInterrupted()) {
                        throw new IOException("cancelled");
                    }
                    output.write(buffer, 0, count);
                    copied += count;
                    entry.downloadedByteLength = copied;
                }
                output.flush();
                fileOutput.getFD().sync();
            }
            if (expectedLength >= 0L && copied != expectedLength) {
                throw new IOException("incomplete_body");
            }
            if (copied <= 0L) {
                throw new IOException("empty_body");
            }

            finishDownloadedPart(entry, part, copied, mimeType);
        } finally {
            if (entry.activeConnection == connection) {
                entry.activeConnection = null;
            }
            if (part.isFile()) {
                entry.downloadedByteLength = Math.max(0L, part.length());
            }
            connection.disconnect();
        }
    }

    private void finishDownloadedPart(
        CacheEntry entry,
        File part,
        long copied,
        String mimeType
    ) throws IOException {
        synchronized (lock) {
            if (!canDownloadLocked(entry)) {
                throw new IOException("cancelled");
            }
        }
        atomicMove(part, entry.file);
        deleteIfExists(entry.partMetadataFile());
        synchronized (lock) {
            if (!canDownloadLocked(entry)) {
                deleteIfExists(entry.file);
                return;
            }
            entry.mimeType = mimeType;
            entry.byteLength = copied;
            entry.downloadedByteLength = copied;
            entry.expectedByteLength = copied;
            entry.state = DownloadState.COMPLETE;
            entry.lastError = "";
            entry.consecutiveFailures = 0;
            entry.nextRetryAtMillis = 0L;
            cancelRetryLocked(entry);
            entry.task.manifestDirty = true;
            if (allFilesCompleteLocked(entry.task)) {
                entry.task.lastError = "";
                try {
                    writeManifestLocked(entry.task);
                } catch (IllegalStateException ignored) {
                    // File existence is authoritative; the initial manifest already maps aliases.
                }
            }
        }
    }

    private HttpURLConnection openDownloadConnection(
        CacheEntry entry,
        long resumeOffset,
        PartMetadata metadata
    )
        throws IOException {
        URL current = new URL(entry.downloadUrl);
        for (int redirect = 0; redirect <= MAX_REDIRECTS; redirect++) {
            HttpURLConnection connection = (HttpURLConnection) current.openConnection();
            entry.activeConnection = connection;
            connection.setRequestMethod("GET");
            connection.setConnectTimeout(CONNECT_TIMEOUT_MS);
            connection.setReadTimeout(READ_TIMEOUT_MS);
            connection.setInstanceFollowRedirects(false);
            connection.setRequestProperty("Accept", "video/*,application/octet-stream;q=0.9,*/*;q=0.1");
            connection.setRequestProperty("Accept-Encoding", "identity");
            connection.setRequestProperty("User-Agent", userAgent);
            if (resumeOffset > 0L) {
                connection.setRequestProperty("Range", "bytes=" + resumeOffset + "-");
                if (metadata != null && !metadata.ifRange().isEmpty()) {
                    connection.setRequestProperty("If-Range", metadata.ifRange());
                }
            }
            String cookie = CookieManager.getInstance().getCookie(current.toString());
            if (cookie != null && !cookie.isBlank()) {
                connection.setRequestProperty("Cookie", cookie);
            }
            int status;
            try {
                status = connection.getResponseCode();
            } catch (IOException | RuntimeException failure) {
                clearActiveConnection(entry, connection);
                connection.disconnect();
                throw failure;
            }
            if (status < 300 || status >= 400) {
                return connection;
            }
            String location = connection.getHeaderField("Location");
            clearActiveConnection(entry, connection);
            connection.disconnect();
            if (location == null || location.isBlank() || redirect == MAX_REDIRECTS) {
                throw new PermanentDownloadException("invalid_redirect");
            }
            try {
                URL redirected = new URL(current, location);
                if (!isAllowedUrl(redirected.toString(), entry.task.baseUrl)) {
                    throw new PermanentDownloadException("cross_origin_redirect");
                }
                current = redirected;
            } catch (PermanentDownloadException failure) {
                throw failure;
            } catch (IOException failure) {
                throw new PermanentDownloadException("invalid_redirect");
            }
        }
        throw new PermanentDownloadException("invalid_redirect");
    }

    private boolean canDownloadLocked(CacheEntry entry) {
        return downloadsEnabled
            && !closed
            && entry.active
            && !entry.task.deleted
            && !entry.task.diskFull;
    }

    private void enqueueNowLocked(CacheEntry entry) {
        if (!canDownloadLocked(entry)
            || entry.state == DownloadState.COMPLETE
            || entry.state == DownloadState.FAILED_PERMANENT
            || entry.state == DownloadState.DOWNLOADING
            || entry.jobSubmitted
            || entry.jobRunning) {
            return;
        }
        cancelRetryLocked(entry);
        entry.state = DownloadState.QUEUED;
        entry.nextRetryAtMillis = 0L;
        entry.jobSubmitted = true;
        try {
            downloadExecutor.execute(new DownloadJob(entry));
        } catch (RejectedExecutionException rejected) {
            entry.jobSubmitted = false;
            if (!closed) {
                entry.state = DownloadState.WAITING_NETWORK;
                entry.lastError = "download_executor_unavailable";
            }
        }
    }

    private void scheduleRetryLocked(CacheEntry entry, long delayMillis) {
        cancelRetryLocked(entry);
        if (!canDownloadLocked(entry)) {
            return;
        }
        long delay = Math.max(0L, delayMillis);
        entry.state = DownloadState.WAITING_NETWORK;
        entry.nextRetryAtMillis = System.currentTimeMillis() + delay;
        long retryGeneration = ++entry.retryGeneration;
        try {
            entry.retryFuture = retryExecutor.schedule(() -> {
                synchronized (lock) {
                    if (retryGeneration != entry.retryGeneration) {
                        return;
                    }
                    entry.retryFuture = null;
                    entry.nextRetryAtMillis = 0L;
                    if (!canDownloadLocked(entry)
                        || entry.state != DownloadState.WAITING_NETWORK) {
                        return;
                    }
                }
                synchronized (lock) {
                    if (retryGeneration == entry.retryGeneration
                        && entry.state == DownloadState.WAITING_NETWORK) {
                        enqueueNowLocked(entry);
                    }
                }
            }, delay, TimeUnit.MILLISECONDS);
        } catch (RejectedExecutionException rejected) {
            entry.retryFuture = null;
            entry.nextRetryAtMillis = 0L;
        }
    }

    private void cancelRetryLocked(CacheEntry entry) {
        entry.retryGeneration++;
        ScheduledFuture<?> future = entry.retryFuture;
        entry.retryFuture = null;
        if (future != null) {
            future.cancel(false);
        }
    }

    void resumeIncompleteTasks() {
        synchronized (lock) {
            if (closed) {
                return;
            }
            downloadsEnabled = true;
            for (TaskCache task : tasksById.values()) {
                if (task.deleted || task.diskFull) {
                    continue;
                }
                for (CacheEntry entry : task.entries) {
                    if (entry.state == DownloadState.IDLE
                        || entry.state == DownloadState.WAITING_NETWORK) {
                        enqueueNowLocked(entry);
                    }
                }
            }
        }
    }

    void pauseDownloads(String reason) {
        String error = reason == null || reason.isBlank() ? "background_timeout" : reason;
        synchronized (lock) {
            downloadsEnabled = false;
            for (TaskCache task : tasksById.values()) {
                removeQueuedJobsLocked(task);
                for (CacheEntry entry : task.entries) {
                    if (entry.state != DownloadState.COMPLETE
                        && entry.state != DownloadState.FAILED_PERMANENT) {
                        cancelRetryLocked(entry);
                        entry.state = DownloadState.WAITING_NETWORK;
                        entry.lastError = error;
                        entry.nextRetryAtMillis = 0L;
                        disconnectEntry(entry);
                    }
                }
            }
        }
    }

    void retryWaitingNow() {
        boolean hasWaiting = false;
        synchronized (lock) {
            if (closed) {
                return;
            }
            for (TaskCache task : tasksById.values()) {
                for (CacheEntry entry : task.entries) {
                    if (entry.state == DownloadState.WAITING_NETWORK) {
                        hasWaiting = true;
                        break;
                    }
                }
                if (hasWaiting) {
                    break;
                }
            }
        }
        if (!hasWaiting) {
            return;
        }
        synchronized (lock) {
            if (closed) {
                return;
            }
            for (TaskCache task : tasksById.values()) {
                for (CacheEntry entry : task.entries) {
                    if (entry.state == DownloadState.WAITING_NETWORK) {
                        enqueueNowLocked(entry);
                    }
                }
            }
        }
    }

    ServiceSnapshot serviceSnapshot() {
        synchronized (lock) {
            int total = 0;
            int complete = 0;
            int pending = 0;
            int waiting = 0;
            int permanentFailed = 0;
            for (TaskCache task : tasksById.values()) {
                if (task.deleted) {
                    continue;
                }
                for (CacheEntry entry : task.entries) {
                    total++;
                    if (entry.state == DownloadState.COMPLETE && entry.file.isFile()) {
                        complete++;
                    } else if (entry.state == DownloadState.FAILED_PERMANENT) {
                        permanentFailed++;
                    } else {
                        pending++;
                        if (entry.state == DownloadState.WAITING_NETWORK) {
                            waiting++;
                        }
                    }
                }
            }
            int percent = total == 0
                ? 100
                : (int) Math.min(100L, (long) complete * 100L / (long) total);
            return new ServiceSnapshot(total, complete, pending, waiting, permanentFailed, percent);
        }
    }

    private boolean allFilesCompleteLocked(TaskCache task) {
        for (CacheEntry candidate : task.entries) {
            if (candidate.state != DownloadState.COMPLETE || !candidate.file.isFile()) {
                return false;
            }
        }
        return true;
    }

    private void markDiskFull(TaskCache task) {
        synchronized (lock) {
            task.diskFull = true;
            task.lastError = "insufficient_storage";
            removeQueuedJobsLocked(task);
            for (CacheEntry candidate : task.entries) {
                if (candidate.state != DownloadState.COMPLETE) {
                    cancelRetryLocked(candidate);
                    candidate.state = DownloadState.FAILED_PERMANENT;
                    candidate.lastError = "insufficient_storage";
                    candidate.nextRetryAtMillis = 0L;
                }
            }
            task.manifestDirty = true;
            try {
                writeManifestLocked(task);
            } catch (IllegalStateException ignored) {
                // The device is out of space, so retaining the in-memory terminal state is enough.
            }
        }
    }

    private void removeQueuedJobsLocked(TaskCache task) {
        downloadExecutor.getQueue().removeIf(
            runnable -> runnable instanceof DownloadJob
                && ((DownloadJob) runnable).entry.task == task
        );
        for (CacheEntry entry : task.entries) {
            cancelRetryLocked(entry);
            entry.jobSubmitted = false;
            if (entry.state == DownloadState.QUEUED) {
                entry.state = DownloadState.IDLE;
            } else if (entry.state == DownloadState.WAITING_NETWORK) {
                entry.state = DownloadState.IDLE;
            }
        }
    }

    private static void disconnectEntry(CacheEntry entry) {
        HttpURLConnection connection = entry.activeConnection;
        entry.activeConnection = null;
        if (connection != null) {
            connection.disconnect();
        }
    }

    private static void clearActiveConnection(
        CacheEntry entry,
        HttpURLConnection connection
    ) {
        if (entry.activeConnection == connection) {
            entry.activeConnection = null;
        }
    }

    private void loadManifests() {
        File[] directories = cacheRoot.listFiles(File::isDirectory);
        if (directories == null) {
            return;
        }
        for (File directory : directories) {
            if (!SAFE_HASH.matcher(directory.getName()).matches()) {
                continue;
            }
            File manifestFile = new File(directory, "manifest.json");
            try {
                JSONObject manifest = new JSONObject(readSmallFile(manifestFile, 16 * 1024 * 1024));
                if (manifest.optInt("version", -1) != MANIFEST_VERSION) {
                    continue;
                }
                String taskId = normalizeTaskId(manifest.getString("taskId"));
                if (!directory.getName().equals(sha256(taskId))) {
                    continue;
                }
                TaskCache task = new TaskCache(taskId, directory);
                task.baseUrl = manifest.optString("baseUrl", "");
                JSONArray entries = manifest.optJSONArray("entries");
                if (entries == null) {
                    continue;
                }
                for (int index = 0; index < entries.length(); index++) {
                    JSONObject item = entries.optJSONObject(index);
                    if (item == null) {
                        continue;
                    }
                    String cacheKey = item.optString("key", "");
                    String downloadUrl = item.optString("downloadUrl", "");
                    String expectedName = sha256(cacheKey) + ".video";
                    if (cacheKey.isEmpty() || downloadUrl.isEmpty()
                        || !expectedName.equals(item.optString("file", ""))) {
                        continue;
                    }
                    CacheEntry entry = new CacheEntry(
                        task,
                        cacheKey,
                        downloadUrl,
                        new File(directory, expectedName)
                    );
                    JSONArray aliases = item.optJSONArray("urls");
                    if (aliases == null) {
                        continue;
                    }
                    for (int aliasIndex = 0; aliasIndex < aliases.length(); aliasIndex++) {
                        String alias = aliases.optString(aliasIndex, "");
                        if (!alias.isEmpty()) {
                            entry.aliases.add(alias);
                        }
                    }
                    if (entry.aliases.isEmpty()) {
                        continue;
                    }
                    entry.mimeType = sanitizeMimeType(item.optString("mimeType", ""), downloadUrl);
                    long expectedLength = Math.max(0L, item.optLong("byteLength", 0L));
                    entry.expectedByteLength = Math.max(
                        expectedLength,
                        Math.max(0L, item.optLong("expectedByteLength", 0L))
                    );
                    long validationLength = expectedLength > 0L
                        ? expectedLength
                        : entry.expectedByteLength;
                    if (entry.file.isFile() && entry.file.length() > 0L
                        && (validationLength == 0L || entry.file.length() == validationLength)) {
                        entry.state = DownloadState.COMPLETE;
                        entry.byteLength = entry.file.length();
                        entry.downloadedByteLength = entry.byteLength;
                        entry.expectedByteLength = entry.byteLength;
                        deleteIfExists(entry.partFile());
                        deleteIfExists(entry.partMetadataFile());
                    } else {
                        if (entry.file.exists()) {
                            deleteIfExists(entry.file);
                        }
                        if (item.optBoolean("permanentFailure", false)) {
                            entry.state = DownloadState.FAILED_PERMANENT;
                            entry.lastError = item.optString("lastError", "http_4xx");
                        }
                        entry.downloadedByteLength = entry.partFile().isFile()
                            ? Math.max(0L, entry.partFile().length())
                            : 0L;
                        PartMetadata metadata = readPartMetadataQuietly(
                            entry.partMetadataFile()
                        );
                        if (entry.expectedByteLength <= 0L && metadata != null) {
                            entry.expectedByteLength = Math.max(0L, metadata.expectedLength);
                        }
                    }
                    task.entries.add(entry);
                    indexEntryLocked(entry);
                }
                tasksById.put(taskId, task);
            } catch (IOException | JSONException | IllegalArgumentException ignored) {
                // A corrupt or half-evicted task is simply not registered. Its deterministic
                // directory can still be removed by clearTask(taskId) on the next workflow.
            }
        }
    }

    private void writeManifestLocked(TaskCache task) {
        JSONObject manifest = new JSONObject();
        JSONArray entries = new JSONArray();
        try {
            manifest.put("version", MANIFEST_VERSION);
            manifest.put("taskId", task.taskId);
            manifest.put("baseUrl", task.baseUrl);
            for (CacheEntry entry : task.entries) {
                JSONObject item = new JSONObject();
                item.put("key", entry.cacheKey);
                item.put("downloadUrl", entry.downloadUrl);
                item.put("file", entry.file.getName());
                item.put("mimeType", entry.mimeType);
                item.put("byteLength", entry.byteLength);
                item.put("expectedByteLength", entry.expectedByteLength);
                item.put("permanentFailure", entry.state == DownloadState.FAILED_PERMANENT);
                item.put("lastError", entry.lastError);
                JSONArray urls = new JSONArray();
                for (String alias : entry.aliases) {
                    urls.put(alias);
                }
                item.put("urls", urls);
                entries.put(item);
            }
            manifest.put("entries", entries);
            atomicWrite(new File(task.directory, "manifest.json"), manifest.toString());
            task.manifestDirty = false;
        } catch (JSONException | IOException exception) {
            throw new IllegalStateException("Unable to persist review video cache manifest", exception);
        }
    }

    private static long currentPartLength(CacheEntry entry) {
        long diskBytes = entry.partFile().isFile()
            ? Math.max(0L, entry.partFile().length())
            : 0L;
        return Math.max(diskBytes, Math.max(0L, entry.downloadedByteLength));
    }

    private static void updateTransferRateLocked(
        TaskCache task,
        long downloadedBytes,
        boolean active
    ) {
        long now = System.nanoTime();
        if (task.lastProgressSampleNanos == 0L) {
            task.lastProgressSampleNanos = now;
            task.lastProgressSampleBytes = downloadedBytes;
            task.speedBytesPerSecond = 0L;
            return;
        }
        long elapsed = now - task.lastProgressSampleNanos;
        if (elapsed < 250_000_000L) {
            return;
        }
        long delta = downloadedBytes - task.lastProgressSampleBytes;
        if (delta > 0L) {
            long instant = Math.max(
                1L,
                Math.round((double) delta * 1_000_000_000.0 / (double) elapsed)
            );
            task.speedBytesPerSecond = task.speedBytesPerSecond <= 0L
                ? instant
                : Math.round(task.speedBytesPerSecond * 0.65 + instant * 0.35);
        } else if (delta < 0L || !active) {
            task.speedBytesPerSecond = 0L;
        } else {
            task.speedBytesPerSecond = Math.round(task.speedBytesPerSecond * 0.80);
            if (task.speedBytesPerSecond < 1024L) {
                task.speedBytesPerSecond = 0L;
            }
        }
        task.lastProgressSampleNanos = now;
        task.lastProgressSampleBytes = downloadedBytes;
    }

    private JSONObject statusLocked(TaskCache task) {
        int totalUrls = 0;
        int cachedUrls = 0;
        int complete = 0;
        int queued = 0;
        int downloading = 0;
        int waitingNetwork = 0;
        int permanentFailed = 0;
        int partialFiles = 0;
        int resumedFiles = 0;
        int knownSizeFiles = 0;
        long cachedBytes = 0L;
        long downloadedBytes = 0L;
        long totalBytes = 0L;
        long nextRetryAtMillis = Long.MAX_VALUE;
        double progressUnits = 0.0;
        for (CacheEntry entry : task.entries) {
            int aliases = entry.aliases.size();
            totalUrls += aliases;
            long currentBytes;
            long expectedBytes = Math.max(0L, entry.expectedByteLength);
            if (entry.state == DownloadState.COMPLETE && entry.file.isFile()) {
                complete++;
                cachedUrls += aliases;
                currentBytes = Math.max(0L, entry.file.length());
                cachedBytes += currentBytes;
                expectedBytes = currentBytes;
            } else if (entry.state == DownloadState.QUEUED || entry.state == DownloadState.IDLE) {
                queued++;
                currentBytes = currentPartLength(entry);
            } else if (entry.state == DownloadState.DOWNLOADING) {
                downloading++;
                currentBytes = currentPartLength(entry);
            } else if (entry.state == DownloadState.WAITING_NETWORK) {
                waitingNetwork++;
                if (entry.nextRetryAtMillis > 0L) {
                    nextRetryAtMillis = Math.min(nextRetryAtMillis, entry.nextRetryAtMillis);
                }
                currentBytes = currentPartLength(entry);
            } else if (entry.state == DownloadState.FAILED_PERMANENT) {
                permanentFailed++;
                currentBytes = currentPartLength(entry);
            } else {
                currentBytes = currentPartLength(entry);
            }
            if (entry.state != DownloadState.COMPLETE && currentBytes > 0L) {
                partialFiles++;
            }
            if (entry.resumed) {
                resumedFiles++;
            }
            if (expectedBytes > 0L) {
                knownSizeFiles++;
                totalBytes += expectedBytes;
                downloadedBytes += Math.min(currentBytes, expectedBytes);
                progressUnits += Math.min(1.0, (double) currentBytes / (double) expectedBytes);
            } else {
                downloadedBytes += currentBytes;
                if (entry.state == DownloadState.COMPLETE) {
                    progressUnits += 1.0;
                }
            }
        }
        int totalFiles = task.entries.size();
        boolean cacheComplete = allCacheFilesReady(complete, totalFiles);
        // Playback may use the origin while caching, but "allReady" must only mean that
        // every registered file is actually present on disk.
        boolean allReady = cacheComplete;
        boolean totalBytesKnown = knownSizeFiles == totalFiles;
        double progressPercent;
        if (totalFiles == 0) {
            progressPercent = 100.0;
        } else if (totalBytesKnown && totalBytes > 0L) {
            progressPercent = Math.floor(
                (double) Math.min(downloadedBytes, totalBytes) * 1000.0 / (double) totalBytes
            ) / 10.0;
        } else {
            progressPercent = Math.floor(progressUnits * 1000.0 / totalFiles) / 10.0;
        }
        progressPercent = cacheComplete
            ? 100.0
            : Math.min(99.9, Math.max(0.0, progressPercent));
        updateTransferRateLocked(task, downloadedBytes, downloading > 0);
        long etaSeconds = totalBytesKnown && task.speedBytesPerSecond > 0L
            ? Math.max(
                0L,
                (totalBytes - Math.min(downloadedBytes, totalBytes)
                    + task.speedBytesPerSecond - 1L) / task.speedBytesPerSecond
            )
            : -1L;
        long nextRetrySeconds = nextRetryAtMillis == Long.MAX_VALUE
            ? -1L
            : Math.max(
                0L,
                (nextRetryAtMillis - System.currentTimeMillis() + 999L) / 1000L
            );
        JSONObject status = new JSONObject();
        try {
            status.put("registered", true);
            status.put("taskId", task.taskId);
            status.put("totalUrls", totalUrls);
            status.put("cachedUrls", cachedUrls);
            status.put("totalFiles", totalFiles);
            status.put("cachedFiles", complete);
            status.put("queuedFiles", queued);
            status.put("downloadingFiles", downloading);
            status.put("waitingNetworkFiles", waitingNetwork);
            status.put("permanentFailedFiles", permanentFailed);
            status.put("failedFiles", permanentFailed);
            status.put("nextRetrySeconds", nextRetrySeconds);
            status.put("cachedBytes", cachedBytes);
            status.put("downloadedBytes", downloadedBytes);
            status.put("totalBytes", totalBytes);
            status.put("totalBytesKnown", totalBytesKnown);
            status.put("knownSizeFiles", knownSizeFiles);
            status.put("unknownSizeFiles", Math.max(0, totalFiles - knownSizeFiles));
            status.put("progressPercent", progressPercent);
            status.put("speedBytesPerSecond", task.speedBytesPerSecond);
            status.put("etaSeconds", etaSeconds);
            status.put("partialFiles", partialFiles);
            status.put("resumedFiles", resumedFiles);
            status.put("resumeSupported", true);
            status.put("error", task.lastError);
            status.put("total", totalFiles);
            status.put("completed", complete);
            status.put("failed", permanentFailed);
            status.put("pendingFiles", queued + downloading + waitingNetwork);
            status.put("inProgress", queued + downloading + waitingNetwork > 0);
            status.put("playbackReady", true);
            status.put("cacheComplete", cacheComplete);
            status.put("allReady", allReady);
            status.put("complete", cacheComplete);
        } catch (JSONException impossible) {
            throw new IllegalStateException(impossible);
        }
        return status;
    }

    private static JSONObject emptyStatus(String error) {
        JSONObject status = new JSONObject();
        try {
            status.put("registered", false);
            status.put("totalUrls", 0);
            status.put("cachedUrls", 0);
            status.put("totalFiles", 0);
            status.put("cachedFiles", 0);
            status.put("queuedFiles", 0);
            status.put("downloadingFiles", 0);
            status.put("waitingNetworkFiles", 0);
            status.put("permanentFailedFiles", 0);
            status.put("failedFiles", 0);
            status.put("nextRetrySeconds", -1);
            status.put("cachedBytes", 0);
            status.put("downloadedBytes", 0);
            status.put("totalBytes", 0);
            status.put("totalBytesKnown", false);
            status.put("knownSizeFiles", 0);
            status.put("unknownSizeFiles", 0);
            status.put("progressPercent", 0);
            status.put("speedBytesPerSecond", 0);
            status.put("etaSeconds", -1);
            status.put("partialFiles", 0);
            status.put("resumedFiles", 0);
            status.put("resumeSupported", true);
            status.put("error", error);
            status.put("total", 0);
            status.put("completed", 0);
            status.put("failed", 0);
            status.put("pendingFiles", 0);
            status.put("inProgress", false);
            status.put("playbackReady", false);
            status.put("cacheComplete", false);
            status.put("allReady", false);
            status.put("complete", false);
        } catch (JSONException impossible) {
            throw new IllegalStateException(impossible);
        }
        return status;
    }

    private void indexEntryLocked(CacheEntry entry) {
        entriesByCacheKey.computeIfAbsent(entry.cacheKey, ignored -> new LinkedHashSet<>()).add(entry);
        for (String alias : entry.aliases) {
            entriesByUrl.computeIfAbsent(alias, ignored -> new LinkedHashSet<>()).add(entry);
        }
    }

    private void unindexEntryLocked(CacheEntry entry) {
        LinkedHashSet<CacheEntry> keyedEntries = entriesByCacheKey.get(entry.cacheKey);
        if (keyedEntries != null) {
            keyedEntries.remove(entry);
            if (keyedEntries.isEmpty()) {
                entriesByCacheKey.remove(entry.cacheKey);
            }
        }
        for (String alias : entry.aliases) {
            LinkedHashSet<CacheEntry> entries = entriesByUrl.get(alias);
            if (entries == null) {
                continue;
            }
            entries.remove(entry);
            if (entries.isEmpty()) {
                entriesByUrl.remove(alias);
            }
        }
    }

    private List<SourceSpec> parseAndValidateSources(
        String taskId,
        String urlsJson,
        String baseUrl
    ) {
        if (baseUrl == null || baseUrl.isBlank()) {
            throw new IllegalArgumentException("No active CutPilot server");
        }
        try {
            JSONArray array = new JSONArray(urlsJson == null ? "[]" : urlsJson);
            if (array.length() > MAX_REGISTERED_URLS) {
                throw new IllegalArgumentException("Too many review video URLs");
            }
            LinkedHashMap<String, SourceSpec> unique = new LinkedHashMap<>();
            for (int index = 0; index < array.length(); index++) {
                Object value = array.get(index);
                String url;
                long expectedByteLength = 0L;
                if (value instanceof String) {
                    url = ((String) value).trim();
                } else if (value instanceof JSONObject) {
                    JSONObject source = (JSONObject) value;
                    url = source.optString("url", "").trim();
                    expectedByteLength = Math.max(
                        0L,
                        source.optLong(
                            "expectedBytes",
                            source.optLong(
                                "videoBytes",
                                source.optLong("byteLength", 0L)
                            )
                        )
                    );
                } else {
                    throw new IllegalArgumentException(
                        "Review video source must be a URL or descriptor"
                    );
                }
                if (!isAllowedUrl(url, baseUrl)) {
                    throw new IllegalArgumentException("Review video URL must use the active server origin");
                }
                CandidateRoute route = candidateRoute(url);
                if (route == null || !taskId.equals(route.taskId)) {
                    throw new IllegalArgumentException(
                        "Review video URL must be a candidate route for the active task"
                    );
                }
                SourceSpec previous = unique.get(url);
                if (previous == null || expectedByteLength > previous.expectedByteLength) {
                    unique.put(url, new SourceSpec(url, expectedByteLength));
                }
            }
            return new ArrayList<>(unique.values());
        } catch (JSONException exception) {
            throw new IllegalArgumentException("Review video URL list is not valid JSON", exception);
        }
    }

    private static boolean isAllowedUrl(String value, String baseUrl) {
        if (!ServerUrl.sameOrigin(baseUrl, value)) {
            return false;
        }
        try {
            URI uri = new URI(value);
            String scheme = uri.getScheme();
            return uri.isAbsolute()
                && ("http".equalsIgnoreCase(scheme) || "https".equalsIgnoreCase(scheme))
                && uri.getHost() != null
                && uri.getRawUserInfo() == null
                && uri.getRawFragment() == null;
        } catch (URISyntaxException exception) {
            return false;
        }
    }

    private static LinkedHashMap<String, UrlGroup> groupUrls(List<SourceSpec> sources) {
        LinkedHashMap<String, UrlGroup> groups = new LinkedHashMap<>();
        for (SourceSpec source : sources) {
            String cacheKey = canonicalCacheKey(source.url);
            UrlGroup group = groups.computeIfAbsent(
                cacheKey,
                ignored -> new UrlGroup(cacheKey, source.url)
            );
            group.urls.add(source.url);
            group.expectedByteLength = Math.max(
                group.expectedByteLength,
                source.expectedByteLength
            );
        }
        return groups;
    }

    /**
     * Candidate IDs are hashes of source paths. The same candidate may appear under many lyric
     * lines, so those route aliases intentionally share one file. Authentication query tokens
     * are ignored, while the server's preview version remains part of the key so a future mobile
     * preview format upgrade cannot reuse stale bytes.
     */
    static String canonicalCacheKey(String url) {
        CandidateRoute route = candidateRoute(url);
        if (route != null) {
            String key = "/workflows/" + route.taskId + "/candidates/" + route.candidateId;
            String previewVersion = previewVersion(url);
            return previewVersion.isEmpty() ? key : key + "/preview/" + previewVersion;
        }
        return url;
    }

    private static String previewVersion(String url) {
        try {
            String query = new URI(url).getRawQuery();
            if (query == null || query.isBlank()) {
                return "";
            }
            Matcher matcher = PREVIEW_QUERY.matcher(query);
            return matcher.find() ? matcher.group(1) : "";
        } catch (URISyntaxException ignored) {
            return "";
        }
    }

    private static CandidateRoute candidateRoute(String url) {
        try {
            URI uri = new URI(url);
            Matcher matcher = CANDIDATE_PATH.matcher(uri.getPath());
            if (matcher.matches()) {
                return new CandidateRoute(matcher.group(1), matcher.group(2));
            }
        } catch (URISyntaxException ignored) {
            // Registration validation reports the malformed URL to JavaScript.
        }
        return null;
    }

    private File taskDirectory(String taskId) {
        String key = sha256(taskId);
        if (!SAFE_HASH.matcher(key).matches()) {
            throw new IllegalStateException("Unsafe task cache key");
        }
        return safeChild(cacheRoot, key);
    }

    private static File cacheFile(File taskDirectory, String cacheKey) {
        String filename = sha256(cacheKey) + ".video";
        return safeChild(taskDirectory, filename);
    }

    private static File safeChild(File parent, String filename) {
        if (filename.contains("/") || filename.contains("\\") || filename.equals(".")
            || filename.equals("..")) {
            throw new IllegalArgumentException("Unsafe cache path");
        }
        try {
            File child = new File(parent, filename);
            String parentPath = parent.getCanonicalPath() + File.separator;
            if (!child.getCanonicalPath().startsWith(parentPath)) {
                throw new IllegalArgumentException("Cache path escaped its task directory");
            }
            return child;
        } catch (IOException exception) {
            throw new IllegalStateException("Unable to resolve cache path", exception);
        }
    }

    private boolean deleteRecursivelySafe(File target) {
        try {
            String rootPath = cacheRoot.getCanonicalPath();
            String targetPath = target.getCanonicalPath();
            if (!targetPath.equals(rootPath)
                && !targetPath.startsWith(rootPath + File.separator)) {
                return false;
            }
        } catch (IOException exception) {
            return false;
        }
        return deleteRecursively(target);
    }

    private static void deleteLegacyCacheRoot(File noBackupRoot, String directoryName) {
        if (!"review-video-cache".equals(directoryName)
            && !"review-video-cache-v2".equals(directoryName)) {
            return;
        }
        try {
            File canonicalRoot = noBackupRoot.getCanonicalFile();
            File legacyRoot = new File(canonicalRoot, directoryName).getCanonicalFile();
            if (!canonicalRoot.equals(legacyRoot.getParentFile())) {
                return;
            }
            deleteRecursively(legacyRoot);
        } catch (IOException ignored) {
            // A stale cache is non-authoritative. If it cannot be resolved safely,
            // leave it untouched and continue with the versioned cache directory.
        }
    }

    private static boolean deleteRecursively(File target) {
        if (!target.exists()) {
            return true;
        }
        File[] children = target.listFiles();
        if (children != null) {
            for (File child : children) {
                if (!deleteRecursively(child)) {
                    return false;
                }
            }
        }
        return target.delete();
    }

    private static void deleteIfExists(File file) {
        if (file != null && file.exists()) {
            file.delete();
        }
    }

    private static void ensureDirectory(File directory) {
        if (!directory.isDirectory() && !directory.mkdirs() && !directory.isDirectory()) {
            throw new IllegalStateException("Unable to create review video cache directory");
        }
    }

    private void ensureOpen() {
        if (closed) {
            throw new IllegalStateException("Review video cache is closed");
        }
    }

    private static String normalizeTaskId(String value) {
        String taskId = value == null ? "" : value.trim();
        if (taskId.isEmpty() || taskId.length() > 512) {
            throw new IllegalArgumentException("Invalid task ID");
        }
        return taskId;
    }

    private static String sha256(String value) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] hash = digest.digest(value.getBytes(StandardCharsets.UTF_8));
            StringBuilder encoded = new StringBuilder(hash.length * 2);
            for (byte item : hash) {
                encoded.append(String.format(Locale.ROOT, "%02x", item & 0xff));
            }
            return encoded.toString();
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException("SHA-256 is unavailable", impossible);
        }
    }

    private static long contentLength(HttpURLConnection connection) {
        String header = connection.getHeaderField("Content-Length");
        if (header == null) {
            return -1L;
        }
        try {
            return Long.parseLong(header.trim());
        } catch (NumberFormatException exception) {
            return -1L;
        }
    }

    private static long contentRangeTotal(HttpURLConnection connection) {
        String value = connection.getHeaderField("Content-Range");
        if (value == null) {
            return -1L;
        }
        Matcher matcher = CONTENT_RANGE.matcher(value.trim());
        if (!matcher.matches() || "*".equals(matcher.group(3))) {
            return -1L;
        }
        try {
            return Long.parseLong(matcher.group(3));
        } catch (NumberFormatException exception) {
            return -1L;
        }
    }

    private static boolean validContentRange(HttpURLConnection connection, long expectedStart) {
        String value = connection.getHeaderField("Content-Range");
        if (value == null) {
            return false;
        }
        Matcher matcher = CONTENT_RANGE.matcher(value.trim());
        if (!matcher.matches()) {
            return false;
        }
        try {
            long start = Long.parseLong(matcher.group(1));
            long end = Long.parseLong(matcher.group(2));
            if (start != expectedStart || end < start || end == Long.MAX_VALUE) {
                return false;
            }
            if (!"*".equals(matcher.group(3))) {
                long total = Long.parseLong(matcher.group(3));
                if (total <= end) {
                    return false;
                }
            }
            long responseLength = contentLength(connection);
            return responseLength < 0L || responseLength == end - start + 1L;
        } catch (NumberFormatException exception) {
            return false;
        }
    }

    private static long completedPartLength(HttpURLConnection connection) {
        return parseCompletedPartLength(connection.getHeaderField("Content-Range"));
    }

    static long parseCompletedPartLength(String value) {
        if (value == null) {
            return -1L;
        }
        Matcher matcher = UNSATISFIED_CONTENT_RANGE.matcher(value.trim());
        if (!matcher.matches()) {
            return -1L;
        }
        try {
            return Long.parseLong(matcher.group(1));
        } catch (NumberFormatException exception) {
            return -1L;
        }
    }

    private static PartMetadata responseMetadata(
        HttpURLConnection connection,
        long expectedLength,
        PartMetadata previous
    ) {
        String etag = sanitizeValidator(connection.getHeaderField("ETag"));
        String lastModified = sanitizeValidator(connection.getHeaderField("Last-Modified"));
        if (previous != null) {
            if (etag.isEmpty()) {
                etag = previous.etag;
            }
            if (lastModified.isEmpty()) {
                lastModified = previous.lastModified;
            }
        }
        return new PartMetadata(Math.max(0L, expectedLength), etag, lastModified);
    }

    private static boolean validatorChanged(
        PartMetadata previous,
        HttpURLConnection connection
    ) {
        if (previous == null) {
            return false;
        }
        String requested = previous.ifRange();
        if (requested.isEmpty()) {
            return false;
        }
        String current;
        if (requested.equals(previous.etag)) {
            current = sanitizeValidator(connection.getHeaderField("ETag"));
        } else {
            current = sanitizeValidator(connection.getHeaderField("Last-Modified"));
        }
        return !current.isEmpty() && !requested.equals(current);
    }

    private static String sanitizeValidator(String raw) {
        String value = raw == null ? "" : raw.trim();
        if (value.length() > 1024 || value.indexOf('\r') >= 0 || value.indexOf('\n') >= 0) {
            return "";
        }
        return value;
    }

    private static void writePartMetadata(File file, PartMetadata metadata) throws IOException {
        JSONObject value = new JSONObject();
        try {
            value.put("version", PART_METADATA_VERSION);
            value.put("expectedLength", Math.max(0L, metadata.expectedLength));
            value.put("etag", metadata.etag);
            value.put("lastModified", metadata.lastModified);
        } catch (JSONException impossible) {
            throw new IOException("part_metadata_failed", impossible);
        }
        atomicWrite(file, value.toString());
    }

    private static PartMetadata readPartMetadataQuietly(File file) {
        try {
            JSONObject value = new JSONObject(readSmallFile(file, 16 * 1024));
            if (value.optInt("version", -1) != PART_METADATA_VERSION) {
                deleteIfExists(file);
                return null;
            }
            return new PartMetadata(
                Math.max(0L, value.optLong("expectedLength", 0L)),
                sanitizeValidator(value.optString("etag", "")),
                sanitizeValidator(value.optString("lastModified", ""))
            );
        } catch (IOException | JSONException ignored) {
            deleteIfExists(file);
            return null;
        }
    }

    private static String sanitizeMimeType(String raw, String url) {
        String value = raw == null ? "" : raw.trim();
        int separator = value.indexOf(';');
        if (separator >= 0) {
            value = value.substring(0, separator).trim();
        }
        if (!value.matches("^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$")) {
            String lower = url == null ? "" : url.toLowerCase(Locale.ROOT);
            if (lower.contains(".webm")) {
                return "video/webm";
            }
            return "video/mp4";
        }
        return value;
    }

    private static String requestHeader(Map<String, String> headers, String wanted) {
        if (headers == null) {
            return null;
        }
        for (Map.Entry<String, String> header : headers.entrySet()) {
            if (wanted.equalsIgnoreCase(header.getKey())) {
                return header.getValue();
            }
        }
        return null;
    }

    private static WebResourceResponse cachedResponse(
        CacheEntry entry,
        ByteRange range,
        long totalLength,
        InputStream data
    ) {
        Map<String, String> headers = new LinkedHashMap<>();
        headers.put("Accept-Ranges", "bytes");
        // The task directory is already the authoritative cache. Prevent Chromium from keeping
        // a second copy that would survive task-scoped deletion.
        headers.put("Cache-Control", "no-store");
        headers.put("Content-Length", Long.toString(range.length()));
        headers.put("Content-Type", entry.mimeType);
        headers.put("ETag", "\"" + sha256(entry.cacheKey) + "\"");
        headers.put("X-CutPilot-Video-Cache", "hit");
        int status = range.partial ? HttpURLConnection.HTTP_PARTIAL : HttpURLConnection.HTTP_OK;
        String reason = range.partial ? "Partial Content" : "OK";
        if (range.partial) {
            headers.put(
                "Content-Range",
                "bytes " + range.start + "-" + range.end + "/" + totalLength
            );
        }
        return new WebResourceResponse(entry.mimeType, null, status, reason, headers, data);
    }

    private static WebResourceResponse rangeNotSatisfiable(String mimeType, long totalLength) {
        Map<String, String> headers = new LinkedHashMap<>();
        headers.put("Accept-Ranges", "bytes");
        headers.put("Content-Range", "bytes */" + totalLength);
        headers.put("Content-Length", "0");
        return new WebResourceResponse(
            mimeType,
            null,
            416,
            "Range Not Satisfiable",
            headers,
            new ByteArrayInputStream(new byte[0])
        );
    }

    private static WebResourceResponse cacheUnavailableResponse() {
        Map<String, String> headers = new LinkedHashMap<>();
        headers.put("Cache-Control", "no-store");
        headers.put("Content-Length", "0");
        headers.put("X-CutPilot-Video-Cache", "miss");
        return new WebResourceResponse(
            "video/mp4",
            null,
            503,
            "Local Review Video Unavailable",
            headers,
            new ByteArrayInputStream(new byte[0])
        );
    }

    private static void atomicWrite(File destination, String content) throws IOException {
        ensureDirectory(destination.getParentFile());
        File part = new File(destination.getParentFile(), destination.getName() + ".part");
        deleteIfExists(part);
        try (FileOutputStream output = new FileOutputStream(part)) {
            output.write(content.getBytes(StandardCharsets.UTF_8));
            output.flush();
            output.getFD().sync();
        }
        atomicMove(part, destination);
    }

    private static void atomicMove(File source, File destination) throws IOException {
        try {
            Files.move(
                source.toPath(),
                destination.toPath(),
                StandardCopyOption.ATOMIC_MOVE,
                StandardCopyOption.REPLACE_EXISTING
            );
        } catch (AtomicMoveNotSupportedException exception) {
            Files.move(source.toPath(), destination.toPath(), StandardCopyOption.REPLACE_EXISTING);
        }
    }

    private static String readSmallFile(File file, int limit) throws IOException {
        if (!file.isFile() || file.length() > limit) {
            throw new IOException("Invalid cache manifest");
        }
        byte[] content = Files.readAllBytes(file.toPath());
        if (content.length > limit) {
            throw new IOException("Cache manifest is too large");
        }
        return new String(content, StandardCharsets.UTF_8);
    }

    private static String errorCode(IOException exception) {
        String message = exception == null ? "" : exception.getMessage();
        if (message != null && message.matches("^[a-z0-9_]{1,64}$")) {
            return message;
        }
        return "download_failed";
    }

    static boolean isRetryableHttpStatus(int status) {
        return status == HttpURLConnection.HTTP_CLIENT_TIMEOUT
            || status == 425
            || status == 429
            || status >= 500 && status <= 599;
    }

    static boolean allCacheFilesReady(int completeFiles, int totalFiles) {
        return totalFiles >= 0 && completeFiles == totalFiles;
    }

    static long retryBaseDelayMillis(int consecutiveFailures) {
        int index = Math.max(0, Math.min(RETRY_DELAYS_MS.length - 1, consecutiveFailures - 1));
        return RETRY_DELAYS_MS[index];
    }

    static long retryDelayMillis(
        int consecutiveFailures,
        long retryAfterMillis,
        long jitterMillis
    ) {
        long requested = Math.max(0L, Math.min(300_000L, retryAfterMillis));
        long base = Math.max(retryBaseDelayMillis(consecutiveFailures), requested);
        long jitter = Math.max(0L, Math.min(300_000L, jitterMillis));
        return base >= 300_000L - jitter ? 300_000L : base + jitter;
    }

    private static long retryJitterMillis(int consecutiveFailures) {
        long upperExclusive = Math.min(
            5_001L,
            Math.max(2L, retryBaseDelayMillis(consecutiveFailures) / 4L + 1L)
        );
        return ThreadLocalRandom.current().nextLong(upperExclusive);
    }

    private static long retryAfterMillis(HttpURLConnection connection) {
        String value = connection.getHeaderField("Retry-After");
        if (value == null || value.isBlank()) {
            return 0L;
        }
        try {
            long seconds = Long.parseLong(value.trim());
            if (seconds <= 0L) {
                return 0L;
            }
            return seconds >= 300L ? 300_000L : seconds * 1_000L;
        } catch (NumberFormatException ignored) {
            long retryAt = connection.getHeaderFieldDate("Retry-After", -1L);
            return retryAt <= 0L
                ? 0L
                : Math.min(300_000L, Math.max(0L, retryAt - System.currentTimeMillis()));
        }
    }

    private static boolean isNoSpaceError(Throwable failure) {
        Throwable current = failure;
        while (current != null) {
            String message = current.getMessage();
            if (message != null) {
                String lower = message.toLowerCase(Locale.ROOT);
                if (lower.contains("enospc") || lower.contains("no space left on device")) {
                    return true;
                }
            }
            current = current.getCause();
        }
        return false;
    }

    private enum DownloadState {
        IDLE,
        QUEUED,
        DOWNLOADING,
        WAITING_NETWORK,
        COMPLETE,
        FAILED_PERMANENT
    }

    private static final class TaskCache {
        final String taskId;
        final File directory;
        final List<CacheEntry> entries = new ArrayList<>();
        volatile boolean deleted;
        volatile boolean diskFull;
        String baseUrl = "";
        String lastError = "";
        boolean manifestDirty;
        long lastProgressSampleNanos;
        long lastProgressSampleBytes;
        long speedBytesPerSecond;

        TaskCache(String taskId, File directory) {
            this.taskId = taskId;
            this.directory = directory;
        }
    }

    private static final class CacheEntry {
        final TaskCache task;
        final String cacheKey;
        final File file;
        final LinkedHashSet<String> aliases = new LinkedHashSet<>();
        volatile boolean active = true;
        String downloadUrl;
        String mimeType = "video/mp4";
        DownloadState state = DownloadState.IDLE;
        long byteLength;
        long expectedByteLength;
        volatile long downloadedByteLength;
        boolean resumed;
        int attempts;
        int consecutiveFailures;
        long nextRetryAtMillis;
        boolean jobSubmitted;
        boolean jobRunning;
        long retryGeneration;
        ScheduledFuture<?> retryFuture;
        volatile HttpURLConnection activeConnection;
        String lastError = "";

        CacheEntry(TaskCache task, String cacheKey, String downloadUrl, File file) {
            this.task = task;
            this.cacheKey = cacheKey;
            this.downloadUrl = downloadUrl;
            this.file = file;
        }

        File partFile() {
            return new File(file.getParentFile(), file.getName() + ".part");
        }

        File partMetadataFile() {
            return new File(file.getParentFile(), file.getName() + ".part.meta");
        }
    }

    private static final class SourceSpec {
        final String url;
        final long expectedByteLength;

        SourceSpec(String url, long expectedByteLength) {
            this.url = url;
            this.expectedByteLength = expectedByteLength;
        }
    }

    private static final class UrlGroup {
        final String cacheKey;
        final String downloadUrl;
        final LinkedHashSet<String> urls = new LinkedHashSet<>();
        long expectedByteLength;

        UrlGroup(String cacheKey, String downloadUrl) {
            this.cacheKey = cacheKey;
            this.downloadUrl = downloadUrl;
        }
    }

    private static final class PartMetadata {
        final long expectedLength;
        final String etag;
        final String lastModified;

        PartMetadata(long expectedLength, String etag, String lastModified) {
            this.expectedLength = expectedLength;
            this.etag = etag;
            this.lastModified = lastModified;
        }

        String ifRange() {
            if (!etag.isEmpty() && !etag.regionMatches(true, 0, "W/", 0, 2)) {
                return etag;
            }
            return lastModified;
        }
    }

    private static final class CandidateRoute {
        final String taskId;
        final String candidateId;

        CandidateRoute(String taskId, String candidateId) {
            this.taskId = taskId;
            this.candidateId = candidateId;
        }
    }

    private final class DownloadJob implements Runnable {
        final CacheEntry entry;

        DownloadJob(CacheEntry entry) {
            this.entry = entry;
        }

        @Override
        public void run() {
            synchronized (lock) {
                entry.jobSubmitted = false;
                if (entry.state != DownloadState.QUEUED || !canDownloadLocked(entry)) {
                    return;
                }
                entry.jobRunning = true;
            }
            try {
                download(entry);
            } catch (RuntimeException failure) {
                markPermanentFailure(
                    entry,
                    new PermanentDownloadException("download_runtime_failure")
                );
            } finally {
                synchronized (lock) {
                    entry.jobRunning = false;
                    if (canDownloadLocked(entry)
                        && entry.state == DownloadState.WAITING_NETWORK
                        && entry.retryFuture == null
                        && !entry.jobSubmitted) {
                        enqueueNowLocked(entry);
                    }
                }
            }
        }
    }

    static final class ServiceSnapshot {
        final int totalFiles;
        final int completeFiles;
        final int pendingFiles;
        final int waitingNetworkFiles;
        final int permanentFailedFiles;
        final int progressPercent;

        ServiceSnapshot(
            int totalFiles,
            int completeFiles,
            int pendingFiles,
            int waitingNetworkFiles,
            int permanentFailedFiles,
            int progressPercent
        ) {
            this.totalFiles = totalFiles;
            this.completeFiles = completeFiles;
            this.pendingFiles = pendingFiles;
            this.waitingNetworkFiles = waitingNetworkFiles;
            this.permanentFailedFiles = permanentFailedFiles;
            this.progressPercent = progressPercent;
        }

        boolean hasPendingWork() {
            return pendingFiles > 0;
        }
    }

    static final class ByteRange {
        final boolean valid;
        final boolean partial;
        final long start;
        final long end;

        private ByteRange(boolean valid, boolean partial, long start, long end) {
            this.valid = valid;
            this.partial = partial;
            this.start = start;
            this.end = end;
        }

        long length() {
            return valid ? end - start + 1L : 0L;
        }

        static ByteRange parse(String header, long totalLength) {
            if (header == null || header.isBlank()) {
                return totalLength > 0L
                    ? new ByteRange(true, false, 0L, totalLength - 1L)
                    : new ByteRange(true, false, 0L, -1L);
            }
            if (totalLength <= 0L) {
                return new ByteRange(false, true, 0L, -1L);
            }
            String value = header.trim();
            if (!value.regionMatches(true, 0, "bytes=", 0, 6)) {
                return new ByteRange(false, true, 0L, -1L);
            }
            String specification = value.substring(6).trim();
            if (specification.isEmpty() || specification.indexOf(',') >= 0) {
                return new ByteRange(false, true, 0L, -1L);
            }
            int dash = specification.indexOf('-');
            if (dash < 0 || dash != specification.lastIndexOf('-')) {
                return new ByteRange(false, true, 0L, -1L);
            }
            String startText = specification.substring(0, dash).trim();
            String endText = specification.substring(dash + 1).trim();
            try {
                long start;
                long end;
                if (startText.isEmpty()) {
                    long suffixLength = Long.parseLong(endText);
                    if (suffixLength <= 0L) {
                        return new ByteRange(false, true, 0L, -1L);
                    }
                    start = Math.max(0L, totalLength - suffixLength);
                    end = totalLength - 1L;
                } else {
                    start = Long.parseLong(startText);
                    if (start < 0L || start >= totalLength) {
                        return new ByteRange(false, true, 0L, -1L);
                    }
                    end = endText.isEmpty() ? totalLength - 1L : Long.parseLong(endText);
                    if (end < start) {
                        return new ByteRange(false, true, 0L, -1L);
                    }
                    end = Math.min(end, totalLength - 1L);
                }
                return new ByteRange(true, true, start, end);
            } catch (NumberFormatException exception) {
                return new ByteRange(false, true, 0L, -1L);
            }
        }
    }

    private static class PermanentDownloadException extends IOException {
        PermanentDownloadException(String message) {
            super(message);
        }
    }

    private static final class RetryableDownloadException extends IOException {
        final long retryAfterMillis;

        RetryableDownloadException(String message, long retryAfterMillis) {
            super(message);
            this.retryAfterMillis = Math.max(0L, retryAfterMillis);
        }
    }

}
