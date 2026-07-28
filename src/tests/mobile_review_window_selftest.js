"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

global.window = global;
window.location = { href: "http://127.0.0.1:8010/mobile", port: "8010" };
window.matchMedia = () => ({ matches: false });
global.localStorage = { getItem: () => "" };
global.document = {
  addEventListener: () => {},
  getElementById: () => null,
};

const scriptPath = path.resolve(__dirname, "../web/static/mobile/mobile.js");
let source = fs.readFileSync(scriptPath, "utf8");
const bindMarker = '  document.addEventListener("DOMContentLoaded", bind);';
assert.ok(source.includes(bindMarker), "mobile.js test export marker is missing");
source = source.replace(
  bindMarker,
  "  globalThis.__cutpilotWindowTest = {"
    + " state, reviewVideoWindowUrls, allReviewVideoSources, reviewLineVideoUrls,"
    + " reviewVideoCache, isReviewVideoTargetBlocked,"
    + " setDesiredUrls: (urls) => { desiredReviewVideoUrls = new Set(urls); },"
    + " setNativePermanentFailures: (count) => {"
    + " nativeReviewCacheFailureTaskId = String(state.taskId || '');"
    + " nativeReviewCacheStatus = { permanentFailedFiles: count };"
    + " } };"
);
vm.runInThisContext(source, { filename: scriptPath });

const hooks = global.__cutpilotWindowTest;
assert.ok(hooks, "mobile.js window test hooks were not exported");

function candidate(lineNum, candidateNum, url = null) {
  return {
    candidate_id: `${lineNum}-${candidateNum}`,
    video_url: url || `/video/${lineNum}/${candidateNum}`,
    available: true,
  };
}

function line(lineNum, count = 30) {
  return {
    line_num: lineNum,
    candidates: Array.from({ length: count }, (_, index) => candidate(lineNum, index)),
  };
}

function setReview(lines, lyricIndex, candidateLimit = 30) {
  hooks.state.review = { lines, candidate_limit: candidateLimit };
  hooks.state.candidateLimit = candidateLimit;
  hooks.state.lyricIndex = lyricIndex;
  hooks.state.candidateIndexes = Object.fromEntries(
    lines.map((item, index) => [item.line_num, (index + 3) % candidateLimit])
  );
}

const lines17to23 = Array.from({ length: 7 }, (_, index) => line(index + 17));
setReview(lines17to23, 1);
const window18 = hooks.reviewVideoWindowUrls();
assert.equal(window18.length, 150);
for (let lineNum = 18; lineNum <= 22; lineNum += 1) {
  for (let candidateNum = 0; candidateNum < 30; candidateNum += 1) {
    assert.ok(window18.includes(`/video/${lineNum}/${candidateNum}`));
  }
}
assert.ok(!window18.some((url) => url.startsWith("/video/17/")));
assert.ok(!window18.some((url) => url.startsWith("/video/23/")));
const nativeSources = hooks.allReviewVideoSources();
assert.equal(nativeSources.length, 210);
assert.deepEqual(
  nativeSources.slice(0, 150).map((source) => new URL(source.url).pathname),
  window18
);

setReview(lines17to23, 2);
const window19 = hooks.reviewVideoWindowUrls();
assert.equal(window19.length, 150);
assert.ok(!window19.some((url) => url.startsWith("/video/18/")));
assert.ok(window19.some((url) => url.startsWith("/video/23/")));
for (let lineNum = 19; lineNum <= 22; lineNum += 1) {
  assert.equal(
    window19.filter((url) => url.startsWith(`/video/${lineNum}/`)).length,
    30
  );
}

setReview(lines17to23, 4);
assert.equal(hooks.reviewVideoWindowUrls().length, 90);

setReview(lines17to23, 1, 10);
assert.equal(hooks.reviewVideoWindowUrls().length, 50);

const duplicateLines = Array.from({ length: 5 }, (_, index) => line(index + 18));
duplicateLines[1].candidates[0].video_url = duplicateLines[0].candidates[0].video_url;
setReview(duplicateLines, 0);
const deduplicated = hooks.reviewVideoWindowUrls();
assert.equal(deduplicated.length, 149);
assert.equal(
  deduplicated.filter((url) => url === duplicateLines[0].candidates[0].video_url).length,
  1
);

duplicateLines[0].candidates.splice(1, 1);
setReview(duplicateLines, 0);
assert.equal(hooks.reviewVideoWindowUrls().length, 148);

const oversizedLines = Array.from({ length: 5 }, (_, index) => line(index + 18, 31));
setReview(oversizedLines, 0);
for (const oversizedLine of oversizedLines) {
  hooks.state.candidateIndexes[oversizedLine.line_num] = 30;
}
const limitedWindow = hooks.reviewVideoWindowUrls();
assert.equal(limitedWindow.length, 150);
assert.ok(!limitedWindow.some((url) => url.endsWith("/30")));

window.CutPilotApp = {
  prepareReviewVideoCacheV2: () => "{}",
  getReviewVideoCacheStatus: () => "{}",
  clearReviewVideoCache: () => true,
  isReviewVideoCached: () => true,
};
setReview(lines17to23, 2);
hooks.state.taskId = "0123456789ab";
hooks.setDesiredUrls(hooks.reviewVideoWindowUrls());
for (const url of hooks.reviewLineVideoUrls(lines17to23[2])) {
  hooks.reviewVideoCache.set(url, { objectUrl: `blob:${url}`, size: 1 });
}
assert.equal(
  hooks.isReviewVideoTargetBlocked(hooks.reviewLineVideoUrls(lines17to23[2])),
  false
);
assert.equal(
  hooks.isReviewVideoTargetBlocked(hooks.reviewLineVideoUrls(lines17to23[6])),
  true
);
assert.equal(
  hooks.isReviewVideoTargetBlocked(hooks.reviewLineVideoUrls(lines17to23[0])),
  false
);
hooks.setNativePermanentFailures(1);
assert.equal(
  hooks.isReviewVideoTargetBlocked(hooks.reviewLineVideoUrls(lines17to23[6])),
  false
);

process.stdout.write("mobile review window self-test passed\n");
