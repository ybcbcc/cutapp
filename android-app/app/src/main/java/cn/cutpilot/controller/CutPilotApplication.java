package cn.cutpilot.controller;

import android.app.Application;
import android.content.Context;

public final class CutPilotApplication extends Application {
    private volatile ReviewVideoCache reviewVideoCache;

    static CutPilotApplication from(Context context) {
        return (CutPilotApplication) context.getApplicationContext();
    }

    ReviewVideoCache reviewVideoCache() {
        ReviewVideoCache current = reviewVideoCache;
        if (current != null) {
            return current;
        }
        synchronized (this) {
            current = reviewVideoCache;
            if (current == null) {
                current = new ReviewVideoCache(this);
                reviewVideoCache = current;
            }
            return current;
        }
    }
}
