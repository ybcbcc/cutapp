package cn.cutpilot.controller;

import android.content.Context;

import java.io.IOException;

final class Connectivity {
    private Connectivity() {}

    static String serverUrl(String requestedUrl) {
        return requestedUrl;
    }

    static void ensureConnected(Context context) throws IOException {
        // The LAN flavor connects directly to the address entered by the user.
    }

    static void invalidate() {
        // LAN builds do not own a tunnel session.
    }

    static String healthEndpoint(String baseUrl) {
        return ServerUrl.healthEndpoint(baseUrl);
    }

    static boolean validHealthBody(String body) {
        return body.contains("\"ok\":true");
    }
}
