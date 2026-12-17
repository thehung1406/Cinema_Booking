import { WEB, hold, smoothScroll, pointAt, scrollToEl } from "../lib.mjs";
export const meta = { title: "Mở đầu: trang chủ", slug: "intro", fresh: true };
export async function run({ page, mark }) {
  await page.goto(WEB);
  await page.getByRole("region", { name: "Phim nổi bật" }).waitFor();
  await page.waitForLoadState("networkidle");
  await mark("ready", "trang chủ đã tải");
  await hold(4500);
  await scrollToEl(page, page.getByRole("heading", { name: "Phim đang chiếu" }), "start");
  await mark("now_showing", "danh sách phim đang chiếu");
  await pointAt(page, page.locator(".home-programme").first().locator("a, article").first());
  await hold(4000);
  const positive = page.getByRole("heading", { name: "Phim được đánh giá tích cực" });
  await scrollToEl(page, positive, "start");
  await mark("positive_films", "mục phim được đánh giá tích cực (từ phân tích cảm xúc)");
  await hold(6000);
  await smoothScroll(page, -10000, 1500);
  await hold(1500);
}
