// Builds narration.md for the dubbing step: each line with its timestamp inside the scene clip.
// Usage: node demo/narration.mjs [clipsDir]
import { readFile, writeFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import { join, resolve } from "node:path";
import { DEMO_DIR, REPO } from "./lib.mjs";
const clips = resolve(process.argv[2] || join(REPO, "tmp/demo-video/clips"));
const script = JSON.parse(await readFile(join(DEMO_DIR, "narration.json"), "utf8"));
const timeline = existsSync(join(clips, "timeline.json")) ? JSON.parse(await readFile(join(clips, "timeline.json"), "utf8")) : { scenes: {} };
const fmt = t => t == null ? "  ?  " : `${String(Math.floor(t / 60)).padStart(2, "0")}:${(t % 60).toFixed(1).padStart(4, "0")}`;
let md = "# Lời thoại video demo Cinema Booking\n\nMỗi cảnh là một file clip riêng. Thời điểm tính từ đầu clip của cảnh đó; nên cắt bỏ phần trước mốc `ready`.\n";
let total = 0, words = 0;
const out = { scenes: {} };
for (const [id, scene] of Object.entries(script.scenes)) {
  const tl = timeline.scenes[id];
  const dur = tl?.duration ?? null;
  if (dur) total += dur;
  md += `\n## ${id}. ${scene.title}\n\n${tl ? `Clip: \`${tl.file}\` · dài ${fmt(dur)}` : "_Chưa có clip (cảnh tự quay hoặc chưa ghi)._"}\n\n| Thời điểm | Mốc | Lời thoại |\n|---|---|---|\n`;
  out.scenes[id] = { file: tl?.file || null, duration: dur, lines: [] };
  const lines = scene.lines.map(l => ({ ...l, t: tl?.marks.find(m => m.name === l.at)?.t ?? null }));
  lines.forEach((l, i) => {
    const next = lines[i + 1]?.t ?? dur;
    const room = l.t != null && next != null ? next - l.t : null;
    const need = l.text.split(/\s+/).length / 2.6; // ~2.6 Vietnamese syllables/s, conversational pace
    words += l.text.split(/\s+/).length;
    const warn = room != null && need > room + 0.5 ? ` ⚠️ cần ~${need.toFixed(0)}s, hình có ${room.toFixed(0)}s` : "";
    md += `| ${fmt(l.t)} | \`${l.at}\` | ${l.text}${warn} |\n`;
    out.scenes[id].lines.push({ at: l.at, t: l.t, text: l.text, room_seconds: room && +room.toFixed(2), est_speech_seconds: +need.toFixed(1) });
  });
}
md += `\n---\nTổng thời lượng hình: ${fmt(total)} · ${words} âm tiết lời thoại (~${(words / 2.6 / 60).toFixed(1)} phút đọc).\n`;
await writeFile(join(clips, "narration.md"), md);
await writeFile(join(clips, "narration.timed.json"), JSON.stringify(out, null, 2));
console.log(join(clips, "narration.md"));
