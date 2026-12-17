// Records the Cinema Booking demo scene by scene against the live stack.
// Usage: node demo/record-demo.mjs [--scene 03 | --scene 01-05 | --scene 03,06] [--headed] [--out DIR]
import { createRequire } from "node:module";
import { mkdir, readFile, writeFile, readdir, rename, rm } from "node:fs/promises";
import { existsSync } from "node:fs";
import { resolve, join } from "node:path";
import { pathToFileURL } from "node:url";
import { DEMO_DIR, REPO, VIEWPORT, SCALE, VIDEO, ZOOM, sleep, login, narration, waitNarration, speechSeconds } from "./lib.mjs";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const args = process.argv.slice(2);
const opt = name => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : undefined; };
const headed = args.includes("--headed");
const outDir = resolve(opt("--out") || join(REPO, "tmp/demo-video/clips"));
const stateDir = join(REPO, "tmp/demo-video/_state");
await mkdir(outDir, { recursive: true });
await mkdir(stateDir, { recursive: true });

const sceneFiles = (await readdir(join(DEMO_DIR, "scenes"))).filter(f => /^\d\d-.*\.mjs$/.test(f)).sort();
const wanted = (() => {
  const spec = opt("--scene");
  if (!spec) return sceneFiles;
  const ids = new Set();
  for (const part of spec.split(",")) {
    const [a, b = a] = part.split("-").map(Number);
    for (let i = a; i <= b; i++) ids.add(String(i).padStart(2, "0"));
  }
  return sceneFiles.filter(f => ids.has(f.slice(0, 2)));
})();
if (!wanted.length) throw new Error("No matching scenes");

const shared = existsSync(join(stateDir, "shared.json")) ? JSON.parse(await readFile(join(stateDir, "shared.json"), "utf8")) : {};
const saveShared = () => writeFile(join(stateDir, "shared.json"), JSON.stringify(shared, null, 2));
const timelineFile = join(outDir, "timeline.json");
const timeline = existsSync(timelineFile) ? JSON.parse(await readFile(timelineFile, "utf8")) : { scenes: {} };
const script = JSON.parse(await readFile(join(DEMO_DIR, "narration.json"), "utf8"));
const overlay = `window.__demoZoom=${ZOOM};\n` + await readFile(join(DEMO_DIR, "overlay.js"), "utf8");

const browser = await chromium.launch({
  headless: !headed,
  args: ["--hide-scrollbars", "--force-color-profile=srgb", "--lang=vi-VN"],
  ...(process.env.BROWSER_EXECUTABLE ? { executablePath: process.env.BROWSER_EXECUTABLE } : {}),
});
let failed = 0;
for (const file of wanted) {
  const id = file.slice(0, 2);
  const scene = await import(pathToFileURL(join(DEMO_DIR, "scenes", file)).href);
  const meta = scene.meta || {};
  const tmpVideo = join(outDir, `.tmp-${id}`);
  await rm(tmpVideo, { recursive: true, force: true });
  const contexts = [];
  /** Open a recorded page; `account` reuses that account's saved session. */
  const openPage = async ({ account, fresh = false, record = true } = {}) => {
    const statePath = account && join(stateDir, `${account}.json`);
    const context = await browser.newContext({
      viewport: VIEWPORT, deviceScaleFactor: SCALE, locale: "vi-VN", timezoneId: "Asia/Ho_Chi_Minh",
      colorScheme: "dark", acceptDownloads: true,
      ...(record ? { recordVideo: { dir: tmpVideo, size: VIDEO } } : {}),
      ...(!fresh && statePath && existsSync(statePath) ? { storageState: statePath } : {}),
    });
    await context.addInitScript(overlay);
    contexts.push({ context, account, statePath });
    const page = await context.newPage();
    await page.setContent('<body style="margin:0;background:#101117"></body>'); // no white flash before first load
    page.on("pageerror", e => console.warn(`  [${id}] pageerror: ${e.message}`));
    page.on("requestfailed", r => { if (r.url().includes("/api/")) console.warn(`  [${id}] request failed: ${r.method()} ${r.url()} ${r.failure()?.errorText}`); });
    page.on("response", r => { if (r.url().includes("/api/") && r.status() >= 400) console.warn(`  [${id}] HTTP ${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`); });
    return page;
  };
  const marks = [];
  let t0 = Date.now();
  const lines = Object.fromEntries((script.scenes[id]?.lines || []).map(l => [l.at, l.text]));
  narration.until = 0;
  // A mark with a narration line first lets the previous line finish, then starts its own clock.
  const mark = async (name, note) => {
    if (lines[name]) await waitNarration();
    if (lines[name]) narration.until = Date.now() + speechSeconds(lines[name]) * 1000;
    const t = +((Date.now() - t0) / 1000).toFixed(2);
    marks.push({ name, t, ...(note ? { note } : {}) });
    console.log(`  [${id}] ${t.toFixed(1)}s ${name}${note ? ` — ${note}` : ""}`);
  };
  console.log(`▶ ${file} ${meta.title || ""}`);
  let page;
  try {
    // Accounts a scene needs are logged in off camera before recording starts.
    for (const acct of [meta.account, ...(meta.alsoAccounts || [])].filter(Boolean)) {
      if (meta.fresh && acct === meta.account) continue;
      // Always start from a fresh session: stored refresh cookies rotate and a stale one revokes the session.
      const statePath = join(stateDir, `${acct}.json`);
      const context = await browser.newContext({ viewport: VIEWPORT, locale: "vi-VN" });
      const p = await context.newPage();
      await login(p, acct, { typed: false });
      await context.storageState({ path: statePath });
      await context.close();
      console.log(`  [${id}] logged in ${acct} off camera`);
    }
    page = await openPage({ account: meta.account, fresh: meta.fresh });
    t0 = Date.now();
    await scene.run({ page, openPage, mark, shared, saveShared, browser });
    await waitNarration();
    await mark("end");
    await sleep(600);
  } catch (error) {
    failed++;
    console.error(`  ✖ ${file}: ${error.message}`);
    if (page) await page.screenshot({ path: join(outDir, `${id}-error.png`) }).catch(() => {});
  }
  // Save sessions, then close so videos are flushed.
  for (const { context, account, statePath } of contexts)
    if (account) await context.storageState({ path: statePath }).catch(() => {});
  const videos = [];
  for (const { context } of contexts) {
    const pages = context.pages();
    await context.close();
    for (const p of pages) { const v = p.video(); if (v) videos.push(await v.path()); }
  }
  // First recorded page is the scene clip; extras get a suffix.
  for (const [i, src] of videos.entries()) {
    const name = `${id}-${(meta.slug || file.slice(3, -4))}${i ? `-extra${i}` : ""}.webm`;
    await rm(join(outDir, name), { force: true });
    await rename(src, join(outDir, name));
    if (!i) timeline.scenes[id] = { title: meta.title, file: name, duration: marks.at(-1)?.t ?? null, marks, recordedAt: new Date().toISOString() };
  }
  await rm(tmpVideo, { recursive: true, force: true });
  await saveShared();
  await writeFile(timelineFile, JSON.stringify(timeline, null, 2));
}
await browser.close();
const total = Object.values(timeline.scenes).reduce((s, x) => s + (x.duration || 0), 0);
console.log(`\nClips: ${outDir}\nTotal recorded: ${(total / 60).toFixed(1)} min across ${Object.keys(timeline.scenes).length} scenes${failed ? ` — ${failed} FAILED` : ""}`);
process.exitCode = failed ? 1 : 0;
