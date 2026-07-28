package cn.cutpilot.controller;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;

public final class ReviewVideoCacheSelfTest {
    public static void main(String[] args) throws Exception {
        String first = "http://127.0.0.1:18010/api/mobile/workflows/task-1/review/3/"
            + "candidates/candidate-a/video?token=one";
        String alias = "http://127.0.0.1:18010/api/mobile/workflows/task-1/review/99/"
            + "candidates/candidate-a/video?token=two";
        String other = "http://127.0.0.1:18010/api/mobile/workflows/task-1/review/3/"
            + "candidates/candidate-b/video";
        String previewV3 = "http://127.0.0.1:18010/api/mobile/workflows/task-1/review/3/"
            + "candidates/candidate-a/video?preview=v3&token=one";
        String previewV3Alias = "http://127.0.0.1:18010/api/mobile/workflows/task-1/review/99/"
            + "candidates/candidate-a/video?token=two&preview=v3";
        String previewV4 = "http://127.0.0.1:18010/api/mobile/workflows/task-1/review/3/"
            + "candidates/candidate-a/video?preview=v4&token=one";
        expect(
            ReviewVideoCache.canonicalCacheKey(first),
            ReviewVideoCache.canonicalCacheKey(alias)
        );
        expectNot(
            ReviewVideoCache.canonicalCacheKey(first),
            ReviewVideoCache.canonicalCacheKey(other)
        );
        expect(
            ReviewVideoCache.canonicalCacheKey(previewV3),
            ReviewVideoCache.canonicalCacheKey(previewV3Alias)
        );
        expectNot(
            ReviewVideoCache.canonicalCacheKey(previewV3),
            ReviewVideoCache.canonicalCacheKey(previewV4)
        );
        expectNot(
            ReviewVideoCache.canonicalCacheKey(first),
            ReviewVideoCache.canonicalCacheKey(previewV3)
        );

        expectRange(null, 100L, true, false, 0L, 99L);
        expectRange("bytes=10-19", 100L, true, true, 10L, 19L);
        expectRange("bytes=90-", 100L, true, true, 90L, 99L);
        expectRange("bytes=-10", 100L, true, true, 90L, 99L);
        expectRange("bytes=100-", 100L, false, true, 0L, -1L);
        expectRange("bytes=0-1,4-5", 100L, false, true, 0L, -1L);
        expectLong(100L, ReviewVideoCache.parseCompletedPartLength("bytes */100"));
        expectLong(100L, ReviewVideoCache.parseCompletedPartLength("*/100"));
        expectLong(-1L, ReviewVideoCache.parseCompletedPartLength("bytes 0-99/100"));
        expectTrue(ReviewVideoCache.isRetryableHttpStatus(408));
        expectTrue(ReviewVideoCache.isRetryableHttpStatus(425));
        expectTrue(ReviewVideoCache.isRetryableHttpStatus(429));
        expectTrue(ReviewVideoCache.isRetryableHttpStatus(500));
        expectTrue(ReviewVideoCache.isRetryableHttpStatus(599));
        expectFalse(ReviewVideoCache.isRetryableHttpStatus(400));
        expectFalse(ReviewVideoCache.isRetryableHttpStatus(404));
        expectFalse(ReviewVideoCache.isRetryableHttpStatus(416));
        expectFalse(ReviewVideoCache.allCacheFilesReady(0, 2));
        expectFalse(ReviewVideoCache.allCacheFilesReady(1, 2));
        expectTrue(ReviewVideoCache.allCacheFilesReady(2, 2));
        expectLong(2_000L, ReviewVideoCache.retryBaseDelayMillis(1));
        expectLong(5_000L, ReviewVideoCache.retryBaseDelayMillis(2));
        expectLong(60_000L, ReviewVideoCache.retryBaseDelayMillis(99));
        expectLong(12_345L, ReviewVideoCache.retryDelayMillis(1, 10_000L, 2_345L));
        expectLong(300_000L, ReviewVideoCache.retryDelayMillis(1, Long.MAX_VALUE, 1L));
        expectLong(300_000L, ReviewVideoCache.retryDelayMillis(1, 299_999L, Long.MAX_VALUE));
        testChromiumRangeSkip();
        System.out.println("ReviewVideoCacheSelfTest OK");
    }

    private static void testChromiumRangeSkip() throws IOException {
        byte[] content = new byte[4096];
        for (int index = 0; index < content.length; index++) {
            content[index] = (byte) (index % 251);
        }
        File file = Files.createTempFile("cutpilot-range-", ".video").toFile();
        try {
            Files.write(file.toPath(), content);
            try (InputStream input = ReviewVideoCache.openCachedStream(file)) {
                expectLong(content.length, input.available());
                expectLong(content[0] & 0xff, input.read());
            }
            expectChromiumRange(file, content, 997L, 1132L);
            expectChromiumRange(file, content, content.length - 17L, content.length - 1L);
        } finally {
            Files.deleteIfExists(file.toPath());
        }
    }

    private static void expectChromiumRange(
        File file,
        byte[] content,
        long start,
        long end
    ) throws IOException {
        ReviewVideoCache.ByteRange range = ReviewVideoCache.ByteRange.parse(
            "bytes=" + start + "-" + end,
            content.length
        );
        if (!range.valid || !range.partial) {
            throw new AssertionError("test range is invalid");
        }
        try (InputStream input = ReviewVideoCache.openCachedStream(file)) {
            expectLong(start, skipFully(input, start));
            byte[] actual = input.readNBytes((int) range.length());
            expectLong(range.length(), actual.length);
            for (int index = 0; index < actual.length; index++) {
                int expected = content[(int) start + index] & 0xff;
                int observed = actual[index] & 0xff;
                if (expected != observed) {
                    throw new AssertionError(
                        "range byte mismatch at " + (start + index)
                            + ": expected=" + expected + " actual=" + observed
                    );
                }
            }
        }
    }

    private static long skipFully(InputStream input, long amount) throws IOException {
        long skipped = 0L;
        while (skipped < amount) {
            long count = input.skip(amount - skipped);
            if (count > 0L) {
                skipped += count;
                continue;
            }
            if (input.read() < 0) {
                break;
            }
            skipped++;
        }
        return skipped;
    }

    private static void expectRange(
        String header,
        long total,
        boolean valid,
        boolean partial,
        long start,
        long end
    ) {
        ReviewVideoCache.ByteRange range = ReviewVideoCache.ByteRange.parse(header, total);
        if (range.valid != valid || range.partial != partial
            || range.start != start || range.end != end) {
            throw new AssertionError(
                "range=" + header + " actual=" + range.valid + "," + range.partial
                    + "," + range.start + "," + range.end
            );
        }
    }

    private static void expect(String wanted, String actual) {
        if (!wanted.equals(actual)) {
            throw new AssertionError("wanted=" + wanted + " actual=" + actual);
        }
    }

    private static void expectNot(String first, String second) {
        if (first.equals(second)) {
            throw new AssertionError("expected different values: " + first);
        }
    }

    private static void expectLong(long wanted, long actual) {
        if (wanted != actual) {
            throw new AssertionError("wanted=" + wanted + " actual=" + actual);
        }
    }

    private static void expectTrue(boolean actual) {
        if (!actual) {
            throw new AssertionError("expected true");
        }
    }

    private static void expectFalse(boolean actual) {
        if (actual) {
            throw new AssertionError("expected false");
        }
    }
}
