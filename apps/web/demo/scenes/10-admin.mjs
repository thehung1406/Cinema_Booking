import { WEB, API, hold, clickOn, pointAt, selectIn, scrollToEl, spot, apiToken, sleep, vnDate } from "../lib.mjs";
export const meta = { title: "Quản trị: cảm xúc đánh giá, báo cáo, lịch chiếu, tri thức", slug: "admin", account: "ADMIN" };

/** Wait (off camera) until the sentiment worker has labelled the review from scene 09. */
async function waitForSentiment(reviewId) {
  if (!reviewId) return null;
  const token = await apiToken("ADMIN");
  for (let i = 0; i < 60; i++) {
    const r = await fetch(`${API}/reviews?film_id=1&limit=50`, { headers: { Authorization: `Bearer ${token}` } });
    const row = r.ok ? (await r.json()).items?.find(x => x.id === reviewId) : null;
    if (row?.analysis_status === "succeeded") return row;
    await sleep(2000);
  }
  console.warn("  ! sentiment not ready after 120s");
  return null;
}

export async function run({ page, mark, shared }) {
  const row = await waitForSentiment(shared.reviewId);
  if (row) console.log(`  review #${row.id}: ${row.sentiment} ${JSON.stringify(row.scores || {})}`);
  await page.goto(`${WEB}/admin/reviews`);
  const table = page.getByRole("region", { name: "Danh sách nhận xét" });
  await table.waitFor();
  await page.locator("table tbody tr").first().waitFor();
  await mark("ready", "trang quản trị nhận xét");
  await hold(2500);
  // Newest review (scene 09) with its sentiment label and model score.
  await page.getByLabel("Mã phim").fill("");
  await clickOn(page, page.getByLabel("Mã phim"));
  await page.getByLabel("Mã phim").pressSequentially("1", { delay: 150 });
  await sleep(1500);
  const mineRow = page.locator("table tbody tr").filter({ hasText: "Phim quá xuất sắc" }).first();
  if (await mineRow.count()) {
    await pointAt(page, mineRow);
    await spot(page, mineRow);
    await mark("sentiment_label", `nhãn cảm xúc của đánh giá vừa viết: ${row?.sentiment || "?"} (LR, ViSoBERT khi độ tin cậy thấp)`);
    await hold(6000);
    await spot(page, null);
  }
  await page.getByLabel("Mã phim").fill("");
  await selectIn(page, page.getByLabel("Cảm xúc"), "negative");
  await sleep(1500);
  await mark("negative_filter", "lọc các đánh giá tiêu cực");
  await hold(4500);

  // Reports.
  await clickOn(page, page.locator('a[href="/admin/reports"]'));
  await page.getByRole("heading", { name: "Báo cáo thống kê" }).waitFor();
  await page.getByLabel("Đến ngày *").fill(vnDate(4));
  await hold(1000);
  await clickOn(page, page.getByRole("button", { name: "Xem báo cáo" }));
  await page.locator(".admin-stats").waitFor({ timeout: 30000 });
  await sleep(800);
  await spot(page, page.locator(".admin-stats"));
  await mark("report", "Gateway tổng hợp đồng bộ từ Booking, Cinema, Catalog, Review (quyền reports.view)");
  await hold(5000);
  await spot(page, null);
  await scrollToEl(page, page.getByRole("heading", { name: "Doanh thu theo phim" }), "start");
  await hold(3500);
  const download = page.waitForEvent("download", { timeout: 30000 }).catch(() => null);
  await scrollToEl(page, page.getByRole("button", { name: "Xuất CSV" }), "center");
  await clickOn(page, page.getByRole("button", { name: "Xuất CSV" }));
  const file = await download;
  await mark("csv_export", file ? `tải ${file.suggestedFilename()}` : "xuất CSV");
  await hold(2500);

  // Showtimes and knowledge documents (RAG sources need admin approval).
  await clickOn(page, page.locator('a[href="/admin/showtimes"]'));
  await page.locator("table tbody tr").first().waitFor({ timeout: 30000 });
  await mark("showtimes", "quản lý lịch chiếu");
  await hold(4000);
  await clickOn(page, page.locator('a[href="/admin/documents"]'));
  await page.locator("table tbody tr").first().waitFor({ timeout: 30000 });
  await mark("documents", "kho tri thức: tài liệu phải được phê duyệt mới dùng cho RAG");
  await hold(5000);
}
