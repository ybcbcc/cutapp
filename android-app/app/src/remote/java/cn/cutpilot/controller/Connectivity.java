package cn.cutpilot.controller;

import android.content.Context;
import android.util.Base64;

import com.jcraft.jsch.JSch;
import com.jcraft.jsch.JSchException;
import com.jcraft.jsch.Session;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.util.Arrays;

final class Connectivity {
    private static final String SERVER_URL =
        "http://127.0.0.1:" + BuildConfig.REMOTE_LOCAL_PORT;
    private static final int SSH_CONNECT_TIMEOUT_MS = 12_000;

    private static Session session;

    private Connectivity() {}

    static String serverUrl(String requestedUrl) {
        return SERVER_URL;
    }

    static synchronized void ensureConnected(Context ignoredContext) throws IOException {
        if (session != null && session.isConnected()) {
            return;
        }
        if (session != null) {
            session.disconnect();
            session = null;
        }

        requireConfiguration();

        byte[] privateKey = Base64.decode(
            BuildConfig.REMOTE_PRIVATE_KEY_BASE64,
            Base64.NO_WRAP
        );
        byte[] knownHosts = Base64.decode(
            BuildConfig.REMOTE_KNOWN_HOSTS_BASE64,
            Base64.NO_WRAP
        );
        Session newSession = null;
        try {
            JSch jsch = new JSch();
            try (ByteArrayInputStream knownHostsStream = new ByteArrayInputStream(knownHosts)) {
                jsch.setKnownHosts(knownHostsStream);
            }
            jsch.addIdentity("cutpilot-remote", privateKey, null, null);

            newSession = jsch.getSession(
                BuildConfig.REMOTE_SSH_USER,
                BuildConfig.REMOTE_SSH_HOST,
                BuildConfig.REMOTE_SSH_PORT
            );
            newSession.setConfig("StrictHostKeyChecking", "yes");
            newSession.setConfig("PreferredAuthentications", "publickey");
            newSession.setServerAliveInterval(30_000);
            newSession.setServerAliveCountMax(3);
            newSession.connect(SSH_CONNECT_TIMEOUT_MS);
            newSession.setPortForwardingL(
                "127.0.0.1",
                BuildConfig.REMOTE_LOCAL_PORT,
                BuildConfig.REMOTE_SERVICE_HOST,
                BuildConfig.REMOTE_SERVICE_PORT
            );
            session = newSession;
        } catch (JSchException exception) {
            if (newSession != null) {
                newSession.disconnect();
            }
            throw new IOException("无法建立个人远程连接。", exception);
        } finally {
            Arrays.fill(privateKey, (byte) 0);
            Arrays.fill(knownHosts, (byte) 0);
        }
    }

    static synchronized void invalidate() {
        if (session != null) {
            session.disconnect();
            session = null;
        }
    }

    static String healthEndpoint(String baseUrl) {
        return SERVER_URL + "/mobile";
    }

    static boolean validHealthBody(String body) {
        // A successful /mobile response is sufficient; authentication happens in the page.
        return true;
    }

    private static void requireConfiguration() throws IOException {
        if (!BuildConfig.REMOTE_CONFIGURED) {
            throw new IOException(
                "公网版尚未配置。请按 android-app/README.md 在本机提供 SSH "
                    + "主机、用户、私钥文件和 known_hosts 文件后重新构建。"
            );
        }
    }
}
