// Checks the live stack is ready for recording. Usage: node demo/preflight.mjs
import { WEB, API, apiToken, apiGet, vnDate } from "./lib.mjs";
const checks = [];
const check = async (name, fn) => {
  try { const detail = await fn(); checks.push([true, name, detail || ""]); }
  catch (e) { checks.push([false, name, e.message]); }
};
const gateway = API.replace(/\/api$/, "");
await check("Gateway /health/ready", async () => {
  const r = await fetch(`${gateway}/health/ready`); const j = await r.json();
  if (!r.ok || j.status !== "ready") throw new Error(JSON.stringify(j)); return j.status;
});
await check(`Web ${WEB}`, async () => { const r = await fetch(WEB); if (!r.ok) throw new Error(r.status); });
for (const key of ["CUSTOMER", "CUSTOMER2", "ADMIN"]) await check(`Đăng nhập DEMO_${key}`, async () => { await apiToken(key); });
await check("Phim trong Catalog", async () => { const f = await apiGet("/films/"); if (!f.length) throw new Error("0 phim"); return `${f.length} phim`; });
await check(`Suất chiếu Dune @ rạp 1 ngày ${vnDate(1)}`, async () => {
  const s = await apiGet(`/showtimes?film_id=1&theater_id=1&date=${vnDate(1)}`);
  if (!s.some(x => x.start_time >= "17:00")) throw new Error("không có suất tối"); return s.map(x => x.start_time.slice(0, 5)).join(", ");
});
await check("Khách 1 đã mua vé Dune (để viết đánh giá ở cảnh 09)", async () => {
  const orders = await apiGet("/bookings?limit=100", await apiToken("CUSTOMER"));
  if (!orders.some(o => o.paymentStatus === "PAID")) throw new Error("chưa có đơn PAID — chạy cảnh 03–06 trước"); return "có";
});
await check("Trợ lý AI trả lời (LLM + RAG)", async () => {
  const r = await fetch(`${API}/ai/chat`, { method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${await apiToken("CUSTOMER")}` },
    body: JSON.stringify({ message: "Chính sách hủy vé của rạp như thế nào?" }) });
  const j = await r.json(); if (!r.ok) throw new Error(`${r.status} ${JSON.stringify(j).slice(0, 120)}`);
  if (j.retrieval_fallback) throw new Error(`RAG đang hạ cấp về ${j.retrieval_fallback} (ai-embedding bận/lỗi — chờ job ai-vector-index chạy xong)`);
  return `${j.sources?.length || 0} nguồn, retrieval=${j.retrieval_strategy}`;
});
await check("Báo cáo admin", async () => {
  const r = await fetch(`${API}/admin/reports?start_date=${vnDate(-16)}&end_date=${vnDate(4)}`, { headers: { Authorization: `Bearer ${await apiToken("ADMIN")}` } });
  if (!r.ok) throw new Error(`${r.status} ${(await r.text()).slice(0, 120)}`);
});
for (const [ok, name, detail] of checks) console.log(`${ok ? "✔" : "✖"} ${name}${detail ? ` — ${detail}` : ""}`);
process.exitCode = checks.every(c => c[0]) ? 0 : 1;
