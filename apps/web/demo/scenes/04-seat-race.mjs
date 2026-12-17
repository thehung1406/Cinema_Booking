import { WEB, hold, clickOn, pointAt, scrollToEl, spot, apiToken, apiGet, apiPost, sleep, waitNarration } from "../lib.mjs";
export const meta = { title: "Chống trùng ghế: khách thứ hai", slug: "seat-race", account: "CUSTOMER2" };

export async function run({ page, mark, shared }) {
  if (!shared.showtimeId) throw new Error("Run scene 03 first");
  // A third account plays "another customer" who grabs the next seat a moment before customer 2.
  const rivalToken = await apiToken("ADMIN");
  const seats = await apiGet(`/seats/showtime/${shared.showtimeId}`, rivalToken);
  const row = shared.seatName.replace(/\d+$/, "");
  const target = seats.find(s => s.status === "AVAILABLE" && s.seat_name.startsWith(row) && s.seat_id !== shared.seatId
    && Math.abs(parseInt(s.seat_name.slice(row.length)) - parseInt(shared.seatName.slice(row.length))) === 1);
  if (!target) throw new Error("No neighbouring free seat for the race");
  shared.raceSeat = target.seat_name;
  let rivalHold;
  try {
    await page.goto(`${WEB}/seat-selection/${shared.showtimeId}`);
    await page.locator(".seat-map").waitFor();
    await scrollToEl(page, page.locator(".seat-map"));
    await mark("ready", "khách thứ hai mở cùng suất chiếu");
    await hold(2500);
    const taken = page.getByRole("button", { name: new RegExp(`^Ghế ${shared.seatName},`) });
    await pointAt(page, taken);
    await spot(page, taken);
    await mark("held_by_other", `ghế ${shared.seatName} hiển thị 'Đang giữ' — khách 1 đang giữ`);
    await hold(4500);
    await spot(page, null);
    const seat = page.getByRole("button", { name: new RegExp(`^Ghế ${target.seat_name},`) });
    await pointAt(page, seat);
    await mark("rival_hold", `một khách khác vừa giữ ${target.seat_name}`);
    await waitNarration();
    // Off camera: the rival's hold lands first; customer 2's screen has not refreshed yet (15 s poll).
    await page.getByRole("button", { name: "Cập nhật" }).evaluate(el => el.click()); // resync quietly (no cursor jump)
    await sleep(800);
    const r = await apiPost("/seats/hold", { showtime_id: shared.showtimeId, seat_ids: [target.seat_id] }, rivalToken);
    if (!r.ok) throw new Error(`rival hold failed ${r.status}`);
    rivalHold = r.data[0];
    await sleep(300);
    const res = page.waitForResponse(x => x.url().includes("/seats/hold") && x.request().method() === "POST");
    await seat.click();
    const status = (await res).status();
    const alert = page.getByRole("alert").filter({ hasText: /giữ|bán/ });
    await alert.waitFor();
    await scrollToEl(page, alert, "start");
    await spot(page, alert);
    await mark("rejected", `server từ chối (HTTP ${status}): ghế đã được giữ`);
    await hold(4500);
    await spot(page, null);
    await scrollToEl(page, page.locator(".seat-map"));
    await pointAt(page, seat);
    await spot(page, seat);
    await mark("map_refreshed", `sơ đồ tải lại, ${target.seat_name} chuyển sang 'Đang giữ'`);
    await hold(4000);
    await spot(page, null);
    await hold(800);
  } finally {
    if (rivalHold) await apiPost("/seats/release", { showtime_id: shared.showtimeId, seat_ids: [target.seat_id],
      hold_token: rivalHold.hold_token, hold_expired_at: rivalHold.hold_expired_at }, rivalToken);
  }
}
