package cn.cutpilot.controller;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.net.ConnectivityManager;
import android.net.Network;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;

import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

public final class ReviewVideoCacheService extends Service {
    private static final String CHANNEL_ID = "review_video_cache";
    private static final int NOTIFICATION_ID = 1042;

    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final ExecutorService initializationExecutor = Executors.newSingleThreadExecutor(
        runnable -> {
            Thread thread = new Thread(runnable, "cutpilot-cache-service-init");
            thread.setDaemon(true);
            return thread;
        }
    );
    private final AtomicBoolean initializationScheduled = new AtomicBoolean();

    private volatile ReviewVideoCache cache;
    private ConnectivityManager connectivityManager;
    private ConnectivityManager.NetworkCallback networkCallback;
    private boolean callbackRegistered;
    private boolean stoppingWithoutPendingWork;

    static void startForPending(Context context) {
        Context applicationContext = context.getApplicationContext();
        ReviewVideoCache cache = CutPilotApplication.from(applicationContext).reviewVideoCache();
        if (!cache.serviceSnapshot().hasPendingWork()) {
            return;
        }
        try {
            applicationContext.startForegroundService(
                new Intent(applicationContext, ReviewVideoCacheService.class)
            );
        } catch (IllegalStateException ignored) {
            // Android can reject a new foreground service if the app became backgrounded
            // between the user's action and this call. The cache remains resumable next time.
        }
    }

    @Override
    public void onCreate() {
        super.onCreate();
        createNotificationChannel();
        connectivityManager = getSystemService(ConnectivityManager.class);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        startForeground(
            NOTIFICATION_ID,
            buildNotification(null),
            ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
        );
        if (initializationScheduled.compareAndSet(false, true)) {
            initializationExecutor.execute(() -> {
                ReviewVideoCache initialized = CutPilotApplication.from(this).reviewVideoCache();
                cache = initialized;
                initialized.resumeIncompleteTasks();
                mainHandler.post(() -> {
                    registerNetworkCallback();
                    refreshNotification();
                });
            });
        } else {
            ReviewVideoCache current = cache;
            if (current != null) {
                current.resumeIncompleteTasks();
                mainHandler.post(this::refreshNotification);
            }
        }
        return START_STICKY;
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onTimeout(int startId, int foregroundServiceType) {
        ReviewVideoCache current = cache;
        if (current != null) {
            current.pauseDownloads("background_timeout");
        }
        stopForeground(STOP_FOREGROUND_REMOVE);
        stopSelf(startId);
    }

    @Override
    public void onDestroy() {
        mainHandler.removeCallbacksAndMessages(null);
        if (callbackRegistered && connectivityManager != null && networkCallback != null) {
            try {
                connectivityManager.unregisterNetworkCallback(networkCallback);
            } catch (IllegalArgumentException ignored) {
                // The framework may already have removed it while the process was stopping.
            }
        }
        ReviewVideoCache current = cache;
        if (!stoppingWithoutPendingWork
            && current != null
            && current.serviceSnapshot().hasPendingWork()) {
            current.pauseDownloads("background_service_stopped");
        }
        initializationExecutor.shutdownNow();
        super.onDestroy();
    }

    private void registerNetworkCallback() {
        if (callbackRegistered || connectivityManager == null) {
            return;
        }
        networkCallback = new ConnectivityManager.NetworkCallback() {
            @Override
            public void onAvailable(Network network) {
                ReviewVideoCache current = cache;
                if (current != null) {
                    current.retryWaitingNow();
                    mainHandler.post(ReviewVideoCacheService.this::refreshNotification);
                }
            }
        };
        connectivityManager.registerDefaultNetworkCallback(networkCallback);
        callbackRegistered = true;
    }

    private void refreshNotification() {
        ReviewVideoCache current = cache;
        if (current == null) {
            return;
        }
        ReviewVideoCache.ServiceSnapshot snapshot = current.serviceSnapshot();
        if (!snapshot.hasPendingWork()) {
            stoppingWithoutPendingWork = true;
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
            return;
        }
        NotificationManager manager = getSystemService(NotificationManager.class);
        manager.notify(NOTIFICATION_ID, buildNotification(snapshot));
        mainHandler.postDelayed(this::refreshNotification, 1_000L);
    }

    private void createNotificationChannel() {
        NotificationChannel channel = new NotificationChannel(
            CHANNEL_ID,
            "审核视频缓存",
            NotificationManager.IMPORTANCE_LOW
        );
        channel.setDescription("在后台缓存审核视频，断网后自动续传");
        getSystemService(NotificationManager.class).createNotificationChannel(channel);
    }

    private Notification buildNotification(ReviewVideoCache.ServiceSnapshot snapshot) {
        Intent launchIntent = new Intent(this, MainActivity.class);
        PendingIntent contentIntent = PendingIntent.getActivity(
            this,
            0,
            launchIntent,
            PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
        );
        String text;
        int progress;
        if (snapshot == null) {
            text = "正在恢复缓存任务…";
            progress = 0;
        } else if (snapshot.waitingNetworkFiles > 0
            && snapshot.waitingNetworkFiles == snapshot.pendingFiles) {
            text = "等待网络，已缓存 " + snapshot.completeFiles + "/" + snapshot.totalFiles;
            progress = snapshot.progressPercent;
        } else {
            text = "后台缓存 " + snapshot.completeFiles + "/" + snapshot.totalFiles;
            progress = snapshot.progressPercent;
        }
        return new Notification.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.stat_sys_download)
            .setContentTitle("CutPilot 视频缓存")
            .setContentText(text)
            .setContentIntent(contentIntent)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setCategory(Notification.CATEGORY_PROGRESS)
            .setProgress(100, progress, snapshot == null)
            .build();
    }
}
