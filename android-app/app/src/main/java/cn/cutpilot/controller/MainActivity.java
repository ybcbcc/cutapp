package cn.cutpilot.controller;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.DownloadManager;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ApplicationInfo;
import android.content.res.Configuration;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.SslErrorHandler;
import android.webkit.URLUtil;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.atomic.AtomicBoolean;

public final class MainActivity extends Activity {
    private static final String PREFS = "cutpilot_controller";
    private static final String PREF_SERVER_URL = "server_url";
    private static final String BILIBILI_PACKAGE = "tv.danmaku.bili";
    private static final String BILIBILI_UPLOAD_DEEP_LINK = "bilibili://uper/user_center/add_archive/?from=0";
    private static final String BILIBILI_PUBLISH_URL = "https://member.bilibili.com/platform/upload/video/frame";
    private static final int CONNECTION_TIMEOUT_MS = 4500;

    private final ExecutorService networkExecutor = Executors.newSingleThreadExecutor();
    private final AtomicBoolean transportReconnectInFlight = new AtomicBoolean();
    private ReviewVideoCache reviewVideoCache;
    private SharedPreferences preferences;
    private FrameLayout root;
    private ScrollView connectionScreen;
    private LinearLayout connectionCard;
    private EditText serverAddress;
    private TextView connectionError;
    private Button connectButton;
    private Button restartConnectionButton;
    private Button backButton;
    private ProgressBar connectProgress;
    private WebView webView;
    private volatile String currentBaseUrl;
    private boolean pageLoaded;
    private boolean awaitingPageLoad;
    private View fullscreenView;
    private WebChromeClient.CustomViewCallback fullscreenCallback;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        configureWindow();
        setContentView(R.layout.activity_main);
        bindViews();
        preferences = getSharedPreferences(PREFS, MODE_PRIVATE);
        reviewVideoCache = CutPilotApplication.from(this).reviewVideoCache();
        ReviewVideoCacheService.startForPending(this);
        configureWebView();
        configureActions();
        updateConnectionCardWidth();

        String savedUrl = preferences.getString(PREF_SERVER_URL, "");
        String initialUrl = Connectivity.serverUrl(savedUrl == null || savedUrl.isBlank()
            ? getString(R.string.default_server_url)
            : savedUrl);
        serverAddress.setText(initialUrl);
        connectToServer(true);

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                android.window.OnBackInvokedDispatcher.PRIORITY_DEFAULT,
                this::handleBack
            );
        }
    }

    private void configureWindow() {
        getWindow().setStatusBarColor(getColor(R.color.ink));
        getWindow().setNavigationBarColor(getColor(R.color.ink_deep));
        getWindow().setStatusBarContrastEnforced(false);
        getWindow().setNavigationBarContrastEnforced(false);
    }

    private void bindViews() {
        root = findViewById(R.id.root);
        connectionScreen = findViewById(R.id.connection_screen);
        connectionCard = findViewById(R.id.connection_card);
        serverAddress = findViewById(R.id.server_address);
        connectionError = findViewById(R.id.connection_error);
        connectButton = findViewById(R.id.connect_button);
        restartConnectionButton = findViewById(R.id.restart_connection_button);
        backButton = findViewById(R.id.back_button);
        connectProgress = findViewById(R.id.connect_progress);
        webView = findViewById(R.id.web_view);
    }

    private void configureActions() {
        connectButton.setOnClickListener(view -> connectToServer(false, true));
        restartConnectionButton.setOnClickListener(view -> restartConnection());
        backButton.setOnClickListener(view -> returnToConsole());
        serverAddress.setOnEditorActionListener((view, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_GO) {
                connectToServer(false);
                return true;
            }
            return false;
        });
    }

    private void restartConnection() {
        if (fullscreenView != null) {
            ((ControllerChromeClient) webView.getWebChromeClient()).onHideCustomView();
        }
        restartConnectionButton.setEnabled(false);
        restartConnectionButton.setVisibility(View.GONE);
        Toast.makeText(this, R.string.restarting_connection, Toast.LENGTH_SHORT).show();
        pageLoaded = false;
        awaitingPageLoad = false;
        webView.stopLoading();
        backButton.setVisibility(View.GONE);
        connectionScreen.setVisibility(View.VISIBLE);
        webView.setVisibility(View.GONE);
        connectToServer(false, true);
    }

    private void updateConnectionCardWidth() {
        root.post(() -> {
            int available = Math.max(0, root.getWidth() - dp(48));
            int desired = Math.min(available, dp(560));
            ViewGroup.LayoutParams params = connectionCard.getLayoutParams();
            if (params.width != desired && desired > 0) {
                params.width = desired;
                connectionCard.setLayoutParams(params);
            }
        });
    }

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    private void configureWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setSupportMultipleWindows(false);
        String userAgent = settings.getUserAgentString() + " CutPilotAndroid/1.0.8";
        settings.setUserAgentString(userAgent);
        reviewVideoCache.setUserAgent(userAgent);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(webView, false);
        boolean debuggable = (getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0;
        WebView.setWebContentsDebuggingEnabled(debuggable);
        WebView.startSafeBrowsing(this, null);
        webView.addJavascriptInterface(new NativeShell(), "CutPilotApp");
        webView.setWebViewClient(new ControllerWebViewClient());
        webView.setWebChromeClient(new ControllerChromeClient());
        webView.setDownloadListener(this::downloadFile);
    }

    private void connectToServer(boolean automatic) {
        connectToServer(automatic, false);
    }

    private void connectToServer(boolean automatic, boolean forceReconnect) {
        String normalized;
        try {
            normalized = ServerUrl.normalize(
                Connectivity.serverUrl(serverAddress.getText().toString())
            );
        } catch (IllegalArgumentException exception) {
            showConnectionError(exception.getMessage());
            serverAddress.requestFocus();
            return;
        }
        serverAddress.setText(normalized);
        setConnecting(true, automatic ? "正在寻找上次的电脑…" : "正在检查工作站…");
        networkExecutor.execute(() -> {
            try {
                if (forceReconnect) {
                    Connectivity.invalidate();
                }
                Connectivity.ensureConnected(getApplicationContext());
                verifyHealth(normalized);
                runOnUiThread(() -> openConsole(normalized));
            } catch (IOException exception) {
                runOnUiThread(() -> {
                    setConnecting(false, null);
                    showConnectionError(connectionMessage(exception));
                });
            }
        });
    }

    private void verifyHealth(String baseUrl) throws IOException {
        HttpURLConnection connection = (HttpURLConnection) new URL(
            Connectivity.healthEndpoint(baseUrl)
        ).openConnection();
        connection.setRequestMethod("GET");
        connection.setConnectTimeout(CONNECTION_TIMEOUT_MS);
        connection.setReadTimeout(CONNECTION_TIMEOUT_MS);
        connection.setInstanceFollowRedirects(false);
        connection.setRequestProperty("Accept", "application/json");
        connection.setRequestProperty("User-Agent", "CutPilotAndroid/1.0.8");
        try {
            int status = connection.getResponseCode();
            if (status >= 300 && status < 400) {
                throw new IOException("服务器要求跳转，请直接填写最终的 HTTPS 地址。");
            }
            if (status != HttpURLConnection.HTTP_OK) {
                throw new IOException("工作站返回 HTTP " + status + "。");
            }
            String body = readLimited(connection.getInputStream(), 4096);
            if (!Connectivity.validHealthBody(body)) {
                throw new IOException("这个地址不是CutPilot 视频工作站。");
            }
        } finally {
            connection.disconnect();
        }
    }

    private String readLimited(InputStream stream, int limit) throws IOException {
        StringBuilder result = new StringBuilder();
        try (BufferedReader reader = new BufferedReader(
            new InputStreamReader(stream, StandardCharsets.UTF_8)
        )) {
            char[] buffer = new char[512];
            int read;
            while ((read = reader.read(buffer)) >= 0 && result.length() < limit) {
                result.append(buffer, 0, Math.min(read, limit - result.length()));
            }
        }
        return result.toString();
    }

    private String connectionMessage(IOException exception) {
        String detail = exception.getMessage();
        if (detail != null && (detail.contains("HTTPS") || detail.contains("HTTP ")
            || detail.contains("不是 CutPilot"))) {
            return detail + " 请检查地址后重试。";
        }
        return "找不到这台电脑。请确认服务仍在运行，手机与电脑位于同一 WiFi，"
            + "或手机已连接 Tailscale，然后重试。";
    }

    private void openConsole(String baseUrl) {
        currentBaseUrl = baseUrl;
        preferences.edit().putString(PREF_SERVER_URL, baseUrl).apply();
        webView.setVisibility(View.VISIBLE);
        connectButton.setText("正在打开控制台…");
        String currentUrl = webView.getUrl();
        if (pageLoaded && ServerUrl.sameOrigin(baseUrl, currentUrl)) {
            connectionScreen.setVisibility(View.GONE);
            restartConnectionButton.setVisibility(View.VISIBLE);
            restartConnectionButton.setEnabled(true);
            setConnecting(false, null);
            return;
        }
        pageLoaded = false;
        awaitingPageLoad = true;
        webView.loadUrl(baseUrl + "/mobile");
    }

    private void returnToConsole() {
        if (!pageLoaded) {
            return;
        }
        connectionScreen.setVisibility(View.GONE);
        webView.setVisibility(View.VISIBLE);
        restartConnectionButton.setVisibility(View.VISIBLE);
        restartConnectionButton.setEnabled(true);
    }

    private void showConnectionSettings(String message) {
        awaitingPageLoad = false;
        setConnecting(false, null);
        if (currentBaseUrl != null) {
            serverAddress.setText(currentBaseUrl);
        }
        connectionError.setVisibility(View.GONE);
        if (message != null && !message.isBlank()) {
            showConnectionError(message);
        }
        backButton.setVisibility(pageLoaded ? View.VISIBLE : View.GONE);
        restartConnectionButton.setVisibility(View.GONE);
        connectionScreen.setVisibility(View.VISIBLE);
        webView.setVisibility(View.GONE);
        updateConnectionCardWidth();
    }

    private void showConnectionError(String message) {
        connectionError.setText(message == null ? "连接失败，请重试。" : message);
        connectionError.setVisibility(View.VISIBLE);
        connectionError.announceForAccessibility(connectionError.getText());
    }

    private void setConnecting(boolean connecting, String label) {
        connectButton.setEnabled(!connecting);
        restartConnectionButton.setEnabled(!connecting);
        serverAddress.setEnabled(!connecting);
        connectProgress.setVisibility(connecting ? View.VISIBLE : View.GONE);
        connectButton.setText(connecting
            ? (label == null ? "正在连接…" : label)
            : getString(R.string.connect_action));
        if (connecting) {
            connectionError.setVisibility(View.GONE);
        }
    }

    private void downloadFile(
        String url,
        String userAgent,
        String contentDisposition,
        String mimeType,
        long contentLength
    ) {
        if (!ServerUrl.sameOrigin(currentBaseUrl, url)) {
            openExternal(Uri.parse(url));
            return;
        }
        try {
            String filename = URLUtil.guessFileName(url, contentDisposition, mimeType);
            DownloadManager.Request request = new DownloadManager.Request(Uri.parse(url));
            request.setTitle(filename);
            request.setDescription("CutPilot 视频成片");
            request.setMimeType(mimeType);
            request.setNotificationVisibility(
                DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED
            );
            request.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, filename);
            String cookie = CookieManager.getInstance().getCookie(url);
            if (cookie != null) {
                request.addRequestHeader("Cookie", cookie);
            }
            request.addRequestHeader("User-Agent", userAgent);
            DownloadManager manager = (DownloadManager) getSystemService(DOWNLOAD_SERVICE);
            manager.enqueue(request);
            Toast.makeText(this, "视频已加入系统下载队列", Toast.LENGTH_LONG).show();
        } catch (RuntimeException exception) {
            Toast.makeText(this, "无法开始下载，请在浏览器中打开成品链接", Toast.LENGTH_LONG).show();
        }
    }

    private void openExternal(Uri uri) {
        String scheme = uri == null ? null : uri.getScheme();
        String host = uri == null ? null : uri.getHost();
        boolean safeHttpLink = ("http".equalsIgnoreCase(scheme) || "https".equalsIgnoreCase(scheme))
            && host != null
            && !host.trim().isEmpty();
        if (!safeHttpLink) {
            Toast.makeText(this, "已阻止不安全的外部链接", Toast.LENGTH_LONG).show();
            return;
        }
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, uri));
        } catch (RuntimeException exception) {
            Toast.makeText(this, "手机上没有可打开此链接的应用", Toast.LENGTH_LONG).show();
        }
    }

    private void openBilibiliPublisher() {
        Intent appIntent = new Intent(
            Intent.ACTION_VIEW,
            Uri.parse(BILIBILI_UPLOAD_DEEP_LINK)
        );
        appIntent.setPackage(BILIBILI_PACKAGE);
        try {
            startActivity(appIntent);
        } catch (ActivityNotFoundException | SecurityException exception) {
            openExternal(Uri.parse(BILIBILI_PUBLISH_URL));
        }
    }

    private void handleBack() {
        if (fullscreenView != null) {
            ((ControllerChromeClient) webView.getWebChromeClient()).onHideCustomView();
            return;
        }
        if (connectionScreen.getVisibility() == View.VISIBLE && pageLoaded) {
            returnToConsole();
            return;
        }
        if (webView.getVisibility() == View.VISIBLE && webView.canGoBack()) {
            webView.goBack();
            return;
        }
        finish();
    }

    @Override
    @SuppressLint("GestureBackNavigation")
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) {
            handleBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    public void onConfigurationChanged(Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        updateConnectionCardWidth();
    }
    @Override
    protected void onDestroy() {
        networkExecutor.shutdownNow();
        webView.removeJavascriptInterface("CutPilotApp");
        webView.stopLoading();
        webView.destroy();
        super.onDestroy();
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus && fullscreenView != null) {
            fullscreenSystemUi(true);
        }
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private void fullscreenSystemUi(boolean enabled) {
        if (enabled) {
            getWindow().getDecorView().setSystemUiVisibility(
                View.SYSTEM_UI_FLAG_FULLSCREEN
                    | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                    | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
            );
        } else {
            getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_VISIBLE);
        }
    }

    public final class NativeShell {
        @JavascriptInterface
        public void openSettings() {
            runOnUiThread(() -> showConnectionSettings(null));
        }

        @JavascriptInterface
        public boolean reconnectTransport() {
            if (!transportReconnectInFlight.compareAndSet(false, true)) {
                return true;
            }
            try {
                networkExecutor.execute(() -> {
                    boolean connected = false;
                    try {
                        Connectivity.invalidate();
                        Connectivity.ensureConnected(getApplicationContext());
                        String baseUrl = currentBaseUrl;
                        if (baseUrl == null || baseUrl.isBlank()) {
                            baseUrl = Connectivity.serverUrl("");
                        }
                        verifyHealth(baseUrl);
                        connected = true;
                    } catch (IOException ignored) {
                        // JavaScript receives the result and can keep its local review fallback.
                    } finally {
                        transportReconnectInFlight.set(false);
                        boolean result = connected;
                        runOnUiThread(() -> dispatchTransportReconnectResult(result));
                    }
                });
                return true;
            } catch (RejectedExecutionException rejected) {
                transportReconnectInFlight.set(false);
                return false;
            }
        }

        @JavascriptInterface
        public void clearReviewCache() {
            reviewVideoCache.clearAll();
            runOnUiThread(() -> webView.clearCache(true));
        }

        @JavascriptInterface
        public String prepareReviewVideoCache(String taskId, String urlsJson) {
            try {
                String status = reviewVideoCache.prepare(taskId, urlsJson, currentBaseUrl);
                ReviewVideoCacheService.startForPending(MainActivity.this);
                return status;
            } catch (IllegalArgumentException | IllegalStateException exception) {
                return ReviewVideoCache.failureStatus("invalid_request");
            }
        }

        @JavascriptInterface
        public String prepareReviewVideoCacheV2(String taskId, String sourcesJson) {
            try {
                String status = reviewVideoCache.prepare(taskId, sourcesJson, currentBaseUrl);
                ReviewVideoCacheService.startForPending(MainActivity.this);
                return status;
            } catch (IllegalArgumentException | IllegalStateException exception) {
                return ReviewVideoCache.failureStatus("invalid_request");
            }
        }

        @JavascriptInterface
        public String getReviewVideoCacheStatus(String taskId) {
            return reviewVideoCache.status(taskId);
        }

        @JavascriptInterface
        public boolean isReviewVideoCached(String taskId, String url) {
            return reviewVideoCache.isCached(taskId, url);
        }

        @JavascriptInterface
        public boolean clearReviewVideoCache(String taskId) {
            return reviewVideoCache.clearTask(taskId);
        }
    }

    private void dispatchTransportReconnectResult(boolean connected) {
        if (isFinishing() || isDestroyed()) {
            return;
        }
        webView.evaluateJavascript(
            "window.dispatchEvent(new CustomEvent('cutpilot:transport-reconnect',"
                + "{detail:{ok:" + connected + "}}));",
            null
        );
    }

    private final class ControllerWebViewClient extends WebViewClient {
        @Override
        public WebResourceResponse shouldInterceptRequest(
            WebView view,
            WebResourceRequest request
        ) {
            WebResourceResponse cached = reviewVideoCache.intercept(request);
            return cached == null ? super.shouldInterceptRequest(view, request) : cached;
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri target = request.getUrl();
            if (!request.isForMainFrame()) {
                return !ServerUrl.sameOrigin(currentBaseUrl, target.toString());
            }
            if (ServerUrl.sameOrigin(currentBaseUrl, target.toString())) {
                return false;
            }
            if (BILIBILI_PUBLISH_URL.equals(target.toString())) {
                openBilibiliPublisher();
                return true;
            }
            openExternal(target);
            return true;
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            super.onPageFinished(view, url);
            if (!awaitingPageLoad || !ServerUrl.sameOrigin(currentBaseUrl, url)) {
                return;
            }
            awaitingPageLoad = false;
            pageLoaded = true;
            connectionScreen.setVisibility(View.GONE);
            webView.setVisibility(View.VISIBLE);
            restartConnectionButton.setVisibility(View.VISIBLE);
            restartConnectionButton.setEnabled(true);
            backButton.setVisibility(View.VISIBLE);
            setConnecting(false, null);
        }

        @Override
        public void onReceivedError(
            WebView view,
            WebResourceRequest request,
            WebResourceError error
        ) {
            super.onReceivedError(view, request, error);
            if (request.isForMainFrame()) {
                awaitingPageLoad = false;
                Connectivity.invalidate();
                showConnectionSettings(
                    "控制台连接已经中断。检查电脑服务和网络后，点“连接控制台”重试。"
                );
            }
        }

        @Override
        public void onReceivedHttpError(
            WebView view,
            WebResourceRequest request,
            WebResourceResponse errorResponse
        ) {
            super.onReceivedHttpError(view, request, errorResponse);
            if (request.isForMainFrame() && errorResponse.getStatusCode() >= 500) {
                awaitingPageLoad = false;
                showConnectionSettings(
                    "电脑服务暂时不可用（HTTP " + errorResponse.getStatusCode() + "）。请稍后重试。"
                );
            }
        }

        @Override
        public void onReceivedSslError(
            WebView view,
            SslErrorHandler handler,
            android.net.http.SslError error
        ) {
            super.onReceivedSslError(view, handler, error);
            awaitingPageLoad = false;
            showConnectionSettings("HTTPS 证书校验失败。请使用 Tailscale Serve 显示的完整地址。");
        }
    }

    private final class ControllerChromeClient extends WebChromeClient {
        @Override
        public void onShowCustomView(View view, CustomViewCallback callback) {
            if (fullscreenView != null) {
                callback.onCustomViewHidden();
                return;
            }
            fullscreenView = view;
            fullscreenCallback = callback;
            restartConnectionButton.setVisibility(View.GONE);
            FrameLayout decor = findViewById(android.R.id.content);
            decor.addView(
                view,
                new FrameLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.MATCH_PARENT
                )
            );
            webView.setVisibility(View.GONE);
            fullscreenSystemUi(true);
        }

        @Override
        public void onHideCustomView() {
            if (fullscreenView == null) {
                return;
            }
            FrameLayout decor = findViewById(android.R.id.content);
            decor.removeView(fullscreenView);
            fullscreenView = null;
            webView.setVisibility(View.VISIBLE);
            restartConnectionButton.setVisibility(pageLoaded ? View.VISIBLE : View.GONE);
            fullscreenSystemUi(false);
            if (fullscreenCallback != null) {
                fullscreenCallback.onCustomViewHidden();
                fullscreenCallback = null;
            }
        }
    }
}
