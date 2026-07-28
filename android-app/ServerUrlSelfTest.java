package cn.cutpilot.controller;

public final class ServerUrlSelfTest {
    public static void main(String[] args) {
        expect("http://192.168.1.100:8000", ServerUrl.normalize("192.168.1.100:8000"));
        expect("https://studio.example.test", ServerUrl.normalize("https://studio.example.test/"));
        expect("http://192.168.1.100:8000/api/mobile/health", ServerUrl.healthEndpoint("192.168.1.100:8000"));
        expectTrue(ServerUrl.sameOrigin(
            "https://studio.example.test",
            "https://studio.example.test/api/mobile/workflows/latest"
        ));
        expectFalse(ServerUrl.sameOrigin(
            "https://studio.example.test",
            "https://example.com/"
        ));
        expectFailure("ftp://192.168.1.110/file");
        expectFailure("http://192.168.1.100:8000/mobile");
        expectFailure("https://user:pass@example.com");
        System.out.println("ServerUrlSelfTest OK");
    }

    private static void expect(String wanted, String actual) {
        if (!wanted.equals(actual)) {
            throw new AssertionError("wanted=" + wanted + " actual=" + actual);
        }
    }

    private static void expectTrue(boolean value) {
        if (!value) throw new AssertionError("expected true");
    }

    private static void expectFalse(boolean value) {
        if (value) throw new AssertionError("expected false");
    }

    private static void expectFailure(String value) {
        try {
            ServerUrl.normalize(value);
            throw new AssertionError("expected failure for " + value);
        } catch (IllegalArgumentException expected) {
            // Expected.
        }
    }
}
