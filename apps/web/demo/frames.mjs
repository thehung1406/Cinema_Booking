// Contact sheet of frames from a recorded clip, for reviewing takes.
// Usage: node demo/frames.mjs <clip.webm> [count=8] [out.png]
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const [clip, count = "8", out] = process.argv.slice(2);
if (!clip) throw new Error("Usage: node demo/frames.mjs <clip.webm> [count] [out.png]");
const data = (await readFile(resolve(clip))).toString("base64");
const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
await page.setContent(`<body style="margin:0;background:#222;color:#fff;font:14px sans-serif">
  <div id="grid" style="display:grid;grid-template-columns:repeat(2,1fr);gap:6px;padding:6px"></div>
  <video id="v" muted style="display:none" src="data:video/webm;base64,${data}"></video></body>`);
const n = Number(count);
const shotPath = out || resolve(clip).replace(/\.webm$/, "-frames.png");
await page.evaluate(async n => {
  const v = document.getElementById("v");
  await new Promise(r => v.readyState >= 1 ? r() : v.addEventListener("loadedmetadata", r, { once: true }));
  // Chrome reports Infinity for MediaRecorder-style webm until seeking far.
  if (!isFinite(v.duration)) { v.currentTime = 1e9; await new Promise(r => v.addEventListener("seeked", r, { once: true })); }
  const d = v.duration, grid = document.getElementById("grid");
  for (let i = 0; i < n; i++) {
    const t = Math.min(d - 0.05, (d * (i + 0.5)) / n);
    v.currentTime = t;
    await new Promise(r => v.addEventListener("seeked", r, { once: true }));
    const c = document.createElement("canvas");
    c.width = 940; c.height = 529;
    c.getContext("2d").drawImage(v, 0, 0, c.width, c.height);
    const cell = document.createElement("div");
    cell.innerHTML = `<div>${t.toFixed(1)}s / ${d.toFixed(1)}s</div>`;
    cell.prepend(c);
    grid.appendChild(cell);
  }
}, n);
await page.screenshot({ path: shotPath, fullPage: true });
await browser.close();
console.log(shotPath);
