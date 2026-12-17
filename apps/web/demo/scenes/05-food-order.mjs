import { WEB, hold, clickOn, pointAt, scrollToEl, spot, apiToken, apiGet, apiPost } from "../lib.mjs";
export const meta = { title: "Chọn đồ ăn và tạo đơn", slug: "food-order", account: "CUSTOMER" };

/** If the scene-03 hold has expired (re-take later), hold the seat again off camera. */
async function ensureHold(shared) {
  const token = await apiToken("CUSTOMER");
  const seats = await apiGet(`/seats/showtime/${shared.showtimeId}`, token);
  if (seats.some(s => s.is_held_by_me && s.status === "HOLD")) return;
  const r = await apiPost("/seats/hold", { showtime_id: shared.showtimeId, seat_ids: [shared.seatId] }, token);
  if (!r.ok) throw new Error(`Could not re-hold ${shared.seatName}: ${r.status} ${JSON.stringify(r.data)}`);
  console.log(`  re-held ${shared.seatName} off camera`);
}

export async function run({ page, mark, shared }) {
  if (!shared.showtimeId) throw new Error("Run scene 03 first");
  await ensureHold(shared);
  await page.goto(`${WEB}/seat-selection/${shared.showtimeId}`);
  await page.getByText(/Giữ đến/).waitFor();
  await mark("ready", `ghế ${shared.seatName} vẫn đang được giữ cho khách 1`);
  await hold(2000);
  await clickOn(page, page.getByRole("button", { name: /Tiếp tục chọn bỏng, nước/ }));
  await page.getByRole("heading", { name: "Bỏng, nước & combo" }).waitFor();
  await page.getByRole("button", { name: "Thêm Combo hai người" }).waitFor();
  await mark("food_page");
  await hold(3000);
  await clickOn(page, page.getByRole("button", { name: "Thêm Combo hai người" }));
  await hold(1500);
  await mark("combo_added", "thêm Combo hai người, tổng tiền cập nhật");
  await spot(page, page.getByRole("heading", { name: "Đơn của bạn" }).locator("xpath=.."));
  await hold(4000);
  await spot(page, null);
  const created = page.waitForResponse(r => /\/api\/bookings$/.test(new URL(r.url()).pathname) && r.request().method() === "POST");
  await clickOn(page, page.getByRole("button", { name: /Tiếp tục thanh toán/ }));
  const res = await created;
  if (!res.ok()) throw new Error(`create booking failed ${res.status()}`);
  await page.waitForURL(/\/payment\/\d+/);
  shared.bookingId = Number(page.url().match(/\/payment\/(\d+)/)[1]);
  await page.getByRole("heading", { name: "Hoàn tất đơn vé" }).waitFor();
  await mark("booking_created", `đơn #${shared.bookingId} ở trạng thái chờ thanh toán, giá đã chốt`);
  await hold(3000);
  await smoothSummary(page);
  await hold(3500);
}
async function smoothSummary(page) {
  const pay = page.getByRole("button", { name: /^Thanh toán/ });
  await scrollToEl(page, pay);
  await pointAt(page, pay);
}
