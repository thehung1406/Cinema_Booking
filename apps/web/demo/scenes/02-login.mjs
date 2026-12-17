import { WEB, hold, clickOn, login } from "../lib.mjs";
export const meta = { title: "Đăng nhập khách hàng", slug: "login", account: "CUSTOMER", fresh: true };
export async function run({ page, mark }) {
  await page.goto(WEB);
  await page.getByRole("region", { name: "Phim nổi bật" }).waitFor();
  await mark("ready");
  await hold(1200);
  await clickOn(page, page.locator(".desktop-nav, header").getByRole("link", { name: "Đăng nhập" }).first());
  await page.getByLabel("Tên đăng nhập").waitFor();
  await mark("login_form");
  await hold(1500);
  await login(page, "CUSTOMER");
  await mark("logged_in", "đăng nhập thành công, access token + refresh cookie HttpOnly");
  await hold(4000);
}
