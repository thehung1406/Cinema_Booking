// Shared helpers for demo scenes: env, human-paced cursor actions, timeline marks.
import { readFileSync, existsSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

export const DEMO_DIR = dirname(fileURLToPath(import.meta.url));
export const REPO = resolve(DEMO_DIR, "../../..");
export const WEB = process.env.UI_BASE_URL || "http://localhost:5173";
export const API = process.env.API_BASE_URL || "http://127.0.0.1:8080/api";
// Real 1080p frames; overlay.js applies CSS zoom (DEMO_ZOOM, default 1.25) so text reads larger on camera.
export const VIEWPORT = { width: 1920, height: 1080 };
export const SCALE = 1;
export const VIDEO = VIEWPORT;

export function loadEnv() {
  const file = resolve(DEMO_DIR, ".env.demo");
  const env = { ...process.env };
  if (existsSync(file))
    for (const line of readFileSync(file, "utf8").split(/\r?\n/)) {
      const m = line.match(/^([A-Z0-9_]+)=(.*)$/);
      if (m && !env[m[1]]) env[m[1]] = m[2];
    }
  return env;
}
export const env = loadEnv();
export const ZOOM = Number(env.DEMO_ZOOM || 1.25);
export function account(key) {
  const username = env[`DEMO_${key}_USER`], password = env[`DEMO_${key}_PASS`];
  if (!username || !password) throw new Error(`Missing DEMO_${key}_USER/PASS in demo/.env.demo`);
  return { username, password };
}

export const sleep = ms => new Promise(r => setTimeout(r, ms));
/** Seconds needed to read a line aloud (Vietnamese ≈ one word per syllable). */
export const SPEECH_RATE = Number(env.DEMO_SPEECH_RATE || 2.8);
export const speechSeconds = text => text.trim().split(/\s+/).length / SPEECH_RATE + 0.6;
/** Narration clock shared with the runner: holds last at least until the current line has been read. */
export const narration = { until: 0 };
export const waitNarration = () => sleep(Math.max(0, narration.until - Date.now()));
/** Pause so narration has room: max(ms × DEMO_PACE, rest of the current narration line). */
export const hold = ms => sleep(Math.max(ms * Number(env.DEMO_PACE || 1), narration.until - Date.now()));

/** Smoothly move the visible cursor to the centre of a locator. */
export async function pointAt(page, locator, { steps = 28, offsetX = 0, offsetY = 0 } = {}) {
  await locator.waitFor({ state: "visible", timeout: 30000 });
  await locator.scrollIntoViewIfNeeded();
  const box = await locator.boundingBox();
  if (!box) throw new Error("Element has no box");
  const x = box.x + box.width / 2 + offsetX, y = box.y + box.height / 2 + offsetY;
  await page.mouse.move(x, y, { steps });
  return { x, y };
}
export async function clickOn(page, locator, { pause = 350, ...opts } = {}) {
  await pointAt(page, locator, opts);
  await sleep(pause);
  await locator.click();
}
export async function typeInto(page, locator, text, { delay = 55 } = {}) {
  await clickOn(page, locator, { pause: 200 });
  await locator.fill("");
  await locator.pressSequentially(text, { delay });
}
export async function selectIn(page, locator, value) {
  await pointAt(page, locator);
  await sleep(300);
  await locator.selectOption(value);
}
/** Smooth scroll of the window by dy pixels over ~duration ms. */
export async function smoothScroll(page, dy, duration = 1200) {
  await page.evaluate(([dy, duration]) => new Promise(done => {
    const start = scrollY, t0 = performance.now();
    const step = t => {
      const k = Math.min(1, (t - t0) / duration), e = k < .5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
      scrollTo(0, start + dy * e);
      k < 1 ? requestAnimationFrame(step) : done();
    };
    requestAnimationFrame(step);
  }), [dy, duration]);
}
export async function scrollToEl(page, locator, block = "center") {
  await locator.evaluate((el, block) => el.scrollIntoView({ behavior: "smooth", block }), block);
  await sleep(900);
}
/** Draw a highlight box around a locator; spot(page, null) clears it. */
export async function spot(page, locator) {
  if (!locator) return page.evaluate(() => window.__demoSpot?.(null));
  const box = await locator.boundingBox();
  if (box) await page.evaluate(b => window.__demoSpot?.(b), box);
}

export async function login(page, key, { typed = true } = {}) {
  const { username, password } = account(key);
  if (!page.url().includes("/login")) await page.goto(`${WEB}/login`);
  const user = page.getByLabel("Tên đăng nhập"), pass = page.getByLabel("Mật khẩu", { exact: true });
  if (typed) {
    await typeInto(page, user, username);
    await clickOn(page, pass, { pause: 150 });
    await pass.pressSequentially(password, { delay: 25 });
  } else {
    await user.fill(username);
    await pass.fill(password);
  }
  await clickOn(page, page.getByRole("button", { name: "Đăng nhập", exact: true }));
  await page.waitForURL(url => !url.pathname.startsWith("/login"), { timeout: 30000 });
}

/** API login for preparation steps that should not be on camera. */
const tokenCache = new Map();
export async function apiToken(key) {
  const cached = tokenCache.get(key);
  if (cached && Date.now() - cached.at < 10 * 60 * 1000) return cached.token;
  const { username, password } = account(key);
  const r = await fetch(`${API}/auth/login`, {
    method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ username, password }),
  });
  if (!r.ok) throw new Error(`login ${key} -> ${r.status}`);
  const token = (await r.json()).access_token;
  tokenCache.set(key, { token, at: Date.now() });
  return token;
}
export async function apiGet(path, token) {
  const r = await fetch(`${API}${path}`, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (!r.ok) throw new Error(`GET ${path} -> ${r.status}`);
  return r.json();
}

/** Local YYYY-MM-DD in Asia/Ho_Chi_Minh, offset by days. */
export function vnDate(offsetDays = 0) {
  const d = new Date(Date.now() + offsetDays * 86400000);
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Ho_Chi_Minh" }).format(d);
}

export async function apiPost(path, body, token) {
  const r = await fetch(`${API}${path}`, {
    method: "POST", body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
  });
  const text = await r.text();
  let data; try { data = JSON.parse(text); } catch { data = text; }
  return { status: r.status, ok: r.ok, data };
}

/** Before a re-take: cancel the account's unpaid orders (as admin) and drop its seat holds in a showtime. */
export async function cleanupAccount(key, showtimeId) {
  const token = await apiToken(key), admin = await apiToken("ADMIN");
  const orders = await apiGet("/bookings?limit=100", token);
  for (const o of orders.filter(o => o.bookingStatus === "PENDING" || o.paymentStatus === "PENDING")) {
    const id = o.bookingId ?? o.id;
    const r = await fetch(`${API}/bookings/${id}/payment-status?payment_status=CANCELLED`, { method: "PATCH", headers: { Authorization: `Bearer ${admin}` } });
    console.log(`  cleanup: cancel pending order #${id} -> ${r.status}`);
  }
  if (!showtimeId) return;
  const seats = await apiGet(`/seats/showtime/${showtimeId}`, token);
  const mine = seats.filter(s => s.is_held_by_me && s.status === "HOLD");
  if (mine.length) {
    const q = new URLSearchParams({ hold_token: mine[0].hold_token, ...(mine[0].hold_expired_at ? { hold_expired_at: mine[0].hold_expired_at } : {}) });
    const r = await fetch(`${API}/seats/showtime/${showtimeId}/cancel-hold?${q}`, { method: "DELETE", headers: { Authorization: `Bearer ${token}` } });
    console.log(`  cleanup: release ${mine.map(s => s.seat_name)} -> ${r.status}`);
  }
}

/** Latest ai-service "tool_agent_run" log line since `sinceIso` (real backend trace of the Function Calling loop). */
export async function agentTrace(sinceIso) {
  const { execFileSync } = await import("node:child_process");
  const out = execFileSync("docker", ["compose", "--env-file", ".env.microservices", "-f", "compose.yml", "logs", "--no-log-prefix", "--since", sinceIso, "ai-service"],
    { cwd: REPO, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] });
  const line = out.split(/\r?\n/).filter(l => l.includes("tool_agent_run")).at(-1);
  if (!line) return null;
  const f = Object.fromEntries([...line.matchAll(/(\w+)=([^\s]+)/g)].map(m => [m[1], m[2]]));
  return { reason: f.reason, steps: Number(f.steps), tools: f.tools === "none" ? [] : f.tools.split(","), latencyMs: Number(f.latency_ms),
    costUsd: Number(f.cost_usd), inTokens: Number(f.input_tokens), outTokens: Number(f.output_tokens), toolErrors: Number(f.tool_errors) };
}

/** Small labelled panel (bottom-left) used to show backend traces on camera; pass null to remove. */
export async function tracePanel(page, title, rows) {
  await page.evaluate(([title, rows]) => {
    document.getElementById("demo-trace")?.remove();
    if (!title) return;
    const el = document.createElement("aside");
    el.id = "demo-trace";
    el.style.cssText = "position:fixed;left:18px;bottom:18px;z-index:2147483646;max-width:620px;background:rgba(10,12,20,.94);color:#e8e8ee;" +
      "border:1px solid #ffc400;border-radius:12px;padding:14px 18px;font:15px/1.55 ui-monospace,Consolas,monospace;box-shadow:0 8px 30px rgba(0,0,0,.5);opacity:0;transition:opacity .4s";
    el.innerHTML = `<div style="color:#ffc400;font-weight:700;margin-bottom:6px">${title}</div>` +
      rows.map(([k, v]) => `<div><span style="color:#9aa">${k}</span> ${v}</div>`).join("");
    (window.__demoHost?.() || document.body).appendChild(el);
    requestAnimationFrame(() => { el.style.opacity = "1"; });
  }, [title, rows]);
}
