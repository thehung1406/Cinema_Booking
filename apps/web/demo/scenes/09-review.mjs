import { WEB, API, hold, clickOn, typeInto, scrollToEl, spot, apiToken } from "../lib.mjs";
export const meta = { title: "Khách viết đánh giá phim", slug: "review", account: "CUSTOMER" };
export const REVIEW_TEXT = "Phim quá xuất sắc! Hình ảnh hoành tráng, âm thanh cực đã, diễn viên đóng rất cuốn. Nhất định sẽ rủ bạn bè đi xem lại.";
const FILM_ID = 1;

export async function run({ page, mark, shared }) {
  // Re-takes: remove this account's earlier review of the film (off camera).
  const token = await apiToken("CUSTOMER");
  const mine = await (await fetch(`${API}/films/${FILM_ID}/reviews/mine`, { headers: { Authorization: `Bearer ${token}` } })).json();
  if (mine?.id) await fetch(`${API}/reviews/${mine.id}`, { method: "DELETE", headers: { Authorization: `Bearer ${token}` } });

  await page.goto(`${WEB}/movie/${FILM_ID}`);
  await page.getByRole("heading", { level: 1 }).waitFor();
  await mark("ready", "trang chi tiết phim (khách đã mua vé phim này)");
  await hold(2500);
  const section = page.locator(".film-reviews");
  await scrollToEl(page, section, "start");
  await mark("reviews_section");
  await hold(2500);
  await typeInto(page, page.locator("#review-content"), REVIEW_TEXT, { delay: 30 });
  await hold(1200);
  const created = page.waitForResponse(r => /\/films\/\d+\/reviews$/.test(new URL(r.url()).pathname) && r.request().method() === "POST");
  await clickOn(page, page.getByRole("button", { name: "Gửi đánh giá" }));
  const res = await created;
  if (!res.ok()) throw new Error(`review failed ${res.status()} ${await res.text()}`);
  shared.reviewId = (await res.json()).id;
  await mark("review_posted", `đánh giá #${shared.reviewId} lưu ở Review service, phát sự kiện ReviewChanged cho worker phân tích`);
  await hold(1500);
  await spot(page, section);
  await hold(4500);
  await spot(page, null);
  await hold(1000);
}
