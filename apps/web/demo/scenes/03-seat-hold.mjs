import { WEB, hold, clickOn, selectIn, pointAt, scrollToEl, spot, apiToken, apiGet, apiPost, vnDate, cleanupAccount } from "../lib.mjs";
export const meta = { title: "Chọn suất chiếu và giữ ghế", slug: "seat-hold", account: "CUSTOMER" };
const FILM_ID = 1, THEATER_ID = 1;
const PREFERRED = ["C05", "C06", "C04", "C07", "C03", "C08", "C02", "C09"];

/** Pick tomorrow's evening showtime and a free central VIP seat (off camera). */
async function plan(shared) {
  const token = await apiToken("CUSTOMER");
  const date = vnDate(1);
  const times = await apiGet(`/showtimes?film_id=${FILM_ID}&theater_id=${THEATER_ID}&date=${date}`);
  for (const s of times) await cleanupAccount("CUSTOMER", s.id); // unpaid orders / holds from earlier takes
  // Prefer evening shows; skip any where an earlier take still holds seats that cannot be released.
  const candidates = [...times.filter(s => s.start_time >= "17:00"), ...times.filter(s => s.start_time < "17:00")];
  let pick, seats;
  for (const show of candidates) {
    seats = await apiGet(`/seats/showtime/${show.id}`, token);
    const mine = seats.filter(s => s.is_held_by_me && s.status === "HOLD");
    if (mine.length) {
      const r = await apiPost("/seats/release", { showtime_id: show.id, seat_ids: mine.map(s => s.seat_id),
        hold_token: mine[0].hold_token, ...(mine[0].hold_expired_at ? { hold_expired_at: mine[0].hold_expired_at } : {}) }, token);
      console.log(`  release old hold ${mine.map(s => s.seat_name)} in ${show.id}: ${r.status}`);
      if (!r.ok) continue;
      seats = await apiGet(`/seats/showtime/${show.id}`, token);
    }
    pick = show;
    break;
  }
  if (!pick) throw new Error(`No usable showtime for film ${FILM_ID} at theater ${THEATER_ID} on ${date}`);
  const free = seats.filter(s => s.status === "AVAILABLE" && /vip/i.test(s.seat_type || ""));
  const seat = PREFERRED.map(n => free.find(s => s.seat_name === n)).find(Boolean) || free[0];
  if (!seat) throw new Error(`No free VIP seat in showtime ${pick.id}`);
  Object.assign(shared, { filmId: FILM_ID, theaterId: THEATER_ID, date, showtimeId: pick.id,
    startTime: pick.start_time.slice(0, 5), seatName: seat.seat_name, seatId: seat.seat_id });
}

export async function run({ page, mark, shared }) {
  await plan(shared);
  await page.goto(WEB);
  await page.getByRole("region", { name: "Phim nổi bật" }).waitFor();
  await mark("ready");
  await hold(1500);
  await clickOn(page, page.getByRole("region", { name: "Phim nổi bật" }).getByRole("link", { name: /Đặt vé ngay/ }));
  await page.getByRole("heading", { name: "Chọn lịch chiếu" }).waitFor();
  await mark("schedule_page", "chọn phim, rạp, ngày, suất");
  await hold(2000);
  const theater = page.locator("#booking-theater");
  await theater.locator(`option[value="${shared.theaterId}"]`).waitFor({ state: "attached" });
  await selectIn(page, theater, String(shared.theaterId));
  await hold(1200);
  const date = page.locator("#booking-date");
  await clickOn(page, date, { pause: 200 });
  await date.fill(shared.date);
  await page.keyboard.press("Escape");
  const slot = page.getByRole("button", { name: new RegExp(`^${shared.startTime}`) });
  await slot.waitFor();
  await mark("showtimes_listed");
  await hold(1500);
  await clickOn(page, slot);
  await hold(1500);
  await clickOn(page, page.getByRole("button", { name: /Tiếp tục chọn ghế/ }));
  await page.getByRole("heading", { name: "Chọn ghế", exact: true }).waitFor();
  await page.locator(".seat-map").waitFor();
  await mark("seat_map", `sơ đồ ghế suất ${shared.startTime} ${shared.date}`);
  await scrollToEl(page, page.locator(".seat-map"));
  await hold(3500);
  const seat = page.getByRole("button", { name: new RegExp(`^Ghế ${shared.seatName},`) });
  await pointAt(page, seat);
  await hold(1500);
  const held = page.waitForResponse(r => r.url().includes("/seats/hold") && r.request().method() === "POST");
  await seat.click();
  const res = await held;
  if (!res.ok()) throw new Error(`hold failed ${res.status()}`);
  await page.getByText(/Giữ đến/).waitFor();
  await mark("seat_held", `ghế ${shared.seatName} được giữ (Redis Lua, có hạn)`);
  await hold(1500);
  await spot(page, page.locator(".booking-summary"));
  await mark("hold_expiry_shown", "thời hạn giữ ghế trên tóm tắt đơn");
  await hold(5000);
  await spot(page, null);
  await hold(1000);
}
