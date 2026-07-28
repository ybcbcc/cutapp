package cn.cutpilot.controller;

import java.net.URI;
import java.net.URISyntaxException;
import java.util.Locale;

final class ServerUrl {
    private ServerUrl() {}

    static String normalize(String raw) {
        String value = raw == null ? "" : raw.trim();
        if (value.isEmpty()) {
            throw new IllegalArgumentException("请填写视频工作站地址。");
        }
        if (!value.matches("^[A-Za-z][A-Za-z0-9+.-]*://.*$")) {
            value = "http://" + value;
        }
        try {
            URI uri = new URI(value);
            String scheme = uri.getScheme() == null
                ? ""
                : uri.getScheme().toLowerCase(Locale.ROOT);
            if (!scheme.equals("http") && !scheme.equals("https")) {
                throw new IllegalArgumentException("地址必须使用 http:// 或 https://。");
            }
            if (uri.getHost() == null || uri.getHost().isBlank()) {
                throw new IllegalArgumentException("地址里缺少可识别的电脑名称或 IP。");
            }
            if (uri.getRawUserInfo() != null) {
                throw new IllegalArgumentException("地址中不能包含账号或密码。");
            }
            String path = uri.getRawPath();
            if (path != null && !path.isEmpty() && !path.equals("/")) {
                throw new IllegalArgumentException("请只填写服务根地址，不要附加页面路径。");
            }
            if (uri.getRawQuery() != null || uri.getRawFragment() != null) {
                throw new IllegalArgumentException("服务地址不能包含查询参数或片段。");
            }
            int port = uri.getPort();
            if (port == 0 || port > 65535) {
                throw new IllegalArgumentException("端口号无效。");
            }
            return new URI(scheme, null, uri.getHost(), port, null, null, null)
                .toASCIIString();
        } catch (URISyntaxException exception) {
            throw new IllegalArgumentException("地址格式不正确，请检查空格、IP 和端口。", exception);
        }
    }

    static String healthEndpoint(String baseUrl) {
        return normalize(baseUrl) + "/api/mobile/health";
    }

    static boolean sameOrigin(String baseUrl, String candidateUrl) {
        if (baseUrl == null || candidateUrl == null) {
            return false;
        }
        try {
            URI base = new URI(normalize(baseUrl));
            URI candidate = new URI(candidateUrl);
            return base.getScheme().equalsIgnoreCase(candidate.getScheme())
                && base.getHost().equalsIgnoreCase(candidate.getHost())
                && effectivePort(base) == effectivePort(candidate);
        } catch (IllegalArgumentException | URISyntaxException exception) {
            return false;
        }
    }

    private static int effectivePort(URI uri) {
        if (uri.getPort() >= 0) {
            return uri.getPort();
        }
        return "https".equalsIgnoreCase(uri.getScheme()) ? 443 : 80;
    }
}
