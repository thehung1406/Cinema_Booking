// Isolated browser fixtures only: every fetch/XHR request is intercepted,
// including an absolute VITE_API_BASE_URL configured by the developer.
// No request from this test reaches a backend or a payment gateway.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { localDateInput } from "../src/utils/formatters.js";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const baseURL = process.env.UI_BASE_URL || "http://127.0.0.1:5173";
const screenshotDir = process.env.UI_SCREENSHOT_DIR;
if (screenshotDir) await mkdir(screenshotDir, { recursive: true });
const browser = await chromium.launch({
  headless: true,
  ...(process.env.BROWSER_EXECUTABLE
    ? { executablePath: process.env.BROWSER_EXECUTABLE }
    : {}),
});
const context = await browser.newContext();
const user = {
  id: 7,
  username: "ui-test",
  full_name: "Người kiểm thử giao diện với tên rất dài",
  email: "ui-test@gmail.com",
  phone: "0900000000",
  access_token: "test-only-token",
  role: "CUSTOMER",
};
await context.addInitScript(
  (value) => localStorage.setItem("userInfo", JSON.stringify(value)),
  user,
);
const date = localDateInput(new Date(Date.now() + 86400000));
const mediaOrigin = "https://media.example.test";
const trailerEmbed = "https://www.youtube.com/embed/abcdefghijk";
const films = [
  {
    id: 1,
    title:
      "Hành trình điện ảnh — Tên phim dài để kiểm tra bố cục trên thiết bị di động",
    image: "/missing-poster.jpg",
    duration: "120 phút",
    genre: "Phiêu lưu, tâm lý",
    rating: "T16",
    release_date: "2025-01-01",
    end_date: "2030-01-01",
    language: "Tiếng Việt",
    subtitle: "Tiếng Việt",
    description:
      "Nội dung kiểm thử bố cục. Đây là dữ liệu riêng trong bài kiểm tra trình duyệt.",
    formats: ["2D"],
    trailer: "https://www.youtube.com/watch?v=abcdefghijk",
  },
  {
    id: 2,
    title: "Phim kiểm thử thứ hai",
    image: `${mediaOrigin}/poster.svg`,
    trailer: `${mediaOrigin}/trailer`,
    duration: "100 phút",
    genre: "Hài",
    release_date: "2025-01-01",
    end_date: "2030-01-01",
  },
  {
    id: 3,
    title: "Phim sắp chiếu kiểm thử",
    image: "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7",
    release_date: "2099-01-01",
  },
];
const theater = {
  id: 1,
  name: "Rạp kiểm thử giao diện",
  city: "TP. Hồ Chí Minh",
};
const showtime = {
  id: 11,
  film_title: films[0].title,
  theater_name: theater.name,
  room_id: 2,
  room_name: "Phòng 2",
  show_date: date,
  start_time: "18:30:00",
  duration: "120 phút",
  image: "/poster-placeholder.svg",
  format: "2D",
};
let seats = ["A", "B", "C", "D"].flatMap((row, index) =>
  Array.from({ length: 14 }, (_, n) => ({
    seat_id: index * 14 + n + 1,
    seat_name: row + (n + 1),
    seat_type: n === 2 ? "VIP" : row === "D" ? "Couple" : "Standard",
    price: n === 2 ? 120000 : 90000,
    status:
      index === 0 && n === 0
        ? "BOOKED"
        : index === 0 && n === 1
          ? "HOLD"
          : "AVAILABLE",
    is_held_by_me: false,
    hold_expired_at: null, hold_token: '00000000-0000-0000-0000-000000000001',
  })),
);
let booking = {
  id: 77,
  bookingId: 77,
  userId: 7,
  showtimeId: 11,
  filmTitle: films[0].title,
  filmImage: "/missing-poster.jpg",
  theaterName: theater.name,
  roomName: "Phòng 2",
  showDate: date,
  startTime: "18:30:00",
  bookingDate: new Date().toISOString(),
  paymentStatus: "PENDING",
  bookingStatus: "PENDING",
  totalAmount: 120000,
  seats: [{ seat_id: 3, seat_name: "A3", seat_type: "VIP", price: 120000 }],
};
let filmsFail = false,
  filmsEmpty = false,
  bookingFail = false,
  returnState = "success";
const calls = [];
const savedChatId = "11111111-1111-4111-8111-111111111111";
const newChatId = "22222222-2222-4222-8222-222222222222";
let chats = [{
  id: savedChatId, title: "Hội thoại đã lưu", context: {},
  created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
  messages: Array.from({ length: 102 }, (_, index) => ({
    id: index + 1, role: index % 2 ? "assistant" : "user",
    content: index === 0 ? "Câu hỏi đầu tiên" : index === 101 ? "Hướng dẫn đã lưu" : `Tin nhắn cũ ${index + 1}`,
    metadata: {}, created_at: new Date().toISOString(),
  })),
}];
await context.route("**/*", async (route) => {
  const request = route.request();
  if (!["fetch", "xhr"].includes(request.resourceType()))
    return route.continue();
  const url = new URL(request.url());
  const path = url.pathname.replace(/^\/api/, "");
  calls.push({ path, method: request.method(), body: request.postData() });
  let body;
  let status = 200;
  if (path === "/films/") {
    body = filmsEmpty ? [] : films;
    if (filmsFail) {
      status = 503;
      body = { detail: "Test unavailable" };
    }
  } else if (path === "/ai/conversations") {
    body = chats.slice(Number(url.searchParams.get("offset") || 0))
      .slice(0, Number(url.searchParams.get("limit") || 50))
      .map(({ id, title, created_at, updated_at }) => ({ id, title, created_at, updated_at }));
  } else if (path.startsWith("/ai/conversations/")) {
    const id = path.split("/").pop();
    const chat = chats.find(c => c.id === id);
    if (!chat) { status = 404; body = { detail: "Không tìm thấy hội thoại." }; }
    else if (request.method() === "DELETE") {
      chats = chats.filter(c => c.id !== id); status = 204;
    } else {
      const before = Number(url.searchParams.get("before_id") || Infinity);
      const limit = Number(url.searchParams.get("limit") || 100);
      const matching = chat.messages.filter(m => m.id < before);
      const messages = matching.slice(-limit);
      body = { ...chat, messages, next_before_id: matching.length > limit ? messages[0].id : null };
    }
  } else if (path === "/ai/chat") {
    const payload = request.postDataJSON();
    let chat = chats.find(c => c.id === payload.conversation_id);
    if (!chat) {
      assert.equal(payload.conversation_id, null);
      chat = { id: newChatId, title: payload.message, context: {}, messages: [],
        created_at: new Date().toISOString(), updated_at: new Date().toISOString() };
      chats.unshift(chat);
    }
    body = { conversation_id: chat.id, answer: "Câu trả lời vừa lưu", context: {},
      sources: [], links: [], status: "ok", mode: "retrieval_only", as_of: new Date().toISOString() };
    const lastId = chat.messages.at(-1)?.id || 0;
    chat.messages.push(
      { id: lastId + 1, role: "user", content: payload.message, metadata: {}, created_at: body.as_of },
      { id: lastId + 2, role: "assistant", content: body.answer, metadata: body, created_at: body.as_of },
    );
    chat.updated_at = body.as_of;
  } else if (path === "/films/positive-trending") body = [];
  else if (/^\/films\/\d+$/.test(path))
    body = films.find((f) => f.id === Number(path.split("/").pop()));
  else if (path.endsWith("/sentiment-summary"))
    body = {
      total: 0,
      positive: 0,
      neutral: 0,
      negative: 0,
      pending: 0,
      needs_review: 0,
      eligible: false,
      min_reviews: 3,
      window_days: 30,
    };
  else if (path.endsWith("/reviews/mine")) body = null;
  else if (path.endsWith("/reviews/eligibility")) body = { eligible: true };
  else if (path.endsWith("/reviews")) body = [];
  else if (path.startsWith("/theaters")) body = [theater];
  else if (path === "/showtimes") {
    assert.equal(url.searchParams.get("film_id"), "1");
    assert.equal(url.searchParams.get("theater_id"), "1");
    body = [showtime];
  } else if (path === "/showtimes/11") body = showtime;
  else if (path === "/seats/showtime/11") body = seats;
  else if (["/seats/hold", "/seats/release"].includes(path)) {
    const payload = request.postDataJSON();
    const holding = path.endsWith("hold");
    assert.deepEqual(
      payload,
      holding
        ? { showtime_id: 11, seat_ids: [3] }
        : { showtime_id: 11, seat_ids: [3], hold_expired_at: seats[2].hold_expired_at , hold_token: '00000000-0000-0000-0000-000000000001'},
    );
    seats = seats.map((s) =>
      s.seat_id === 3
        ? {
            ...s,
            status: holding ? "HOLD" : "AVAILABLE",
            is_held_by_me: holding,
            hold_expired_at: holding
              ? new Date(Date.now() + 300000).toISOString()
              : null,
          }
        : s,
    );
    body = holding ? [seats[2]] : { success: true };
  } else if (path === "/bookings" && request.method() === "POST") {
    assert.deepEqual(request.postDataJSON(), {
      userId: 7,
      showtimeId: 11,
      totalAmount: 120000,
      paymentMethod: "Online",
      seats: [{ seat_id: 3, price: 120000 }],
      foodItems: [],
    });
    body = { bookingId: 77 };
  } else if (path === "/food-items") body = [];
  else if (path === "/bookings") body = [booking];
  else if (path === "/bookings/77") {
    body = booking;
    if (bookingFail) {
      status = 503;
      body = { detail: "Test connection failure" };
    }
  } else if (path === "/payment/status/77") {
    if (bookingFail) status = 503;
    body = { booking_id: 77, provider_status: booking.paymentStatus,
      fulfillment_status: booking.bookingStatus === "CONFIRMED" ? "ISSUED" : booking.paymentStatus === "FAILED" ? "FAILED" : "AWAITING_PAYMENT",
      can_retry: booking.bookingStatus === "PENDING" };
  } else if (path === "/tickets/booking/77") {
    body = [{ ticket_code: "fixture-ticket-77", status: "ISSUED" }];
  } else if (path === "/payment/vnpay-url") {
    assert.deepEqual(request.postDataJSON(), { bookingId: 77 });
    status = 503;
    body = { detail: "VNPay kiểm thử đang bận" };
  } else if (path === "/payment/vnpay-return") {
    status = returnState === "error" ? 400 : 200;
    body =
      status === 400
        ? { detail: "Chữ ký kiểm thử không hợp lệ" }
        : {
            status: returnState, booking_id: 77, provider_status: "PAID", fulfillment_status: returnState === "success" ? "ISSUED" : "FAILED",
            booking:
              returnState === "success"
                ? { ...booking, paymentStatus: "PAID" }
                : null,
            message: "",
          };
  } else if (path === "/user/profile") {
    assert.equal(request.method(), "PUT");
    const payload = request.postDataJSON();
    assert.deepEqual(Object.keys(payload).sort(), ["email", "full_name", "phone"]);
    body = { ...user, ...payload };
  } else if (path === "/auth/login")
    body = { access_token: "test-only-token", token_type: "bearer" };
  else if (path === "/auth/me") body = user;
  else {
    status = 404;
    body = { detail: "Unexpected test endpoint: " + path };
  }
  await route.fulfill({
    status,
    contentType: "application/json",
    body: status === 204 ? "" : JSON.stringify(body),
  });
});
await context.route("https://www.youtube.com/**", route => route.fulfill({
  contentType: "text/html",
  body: "<!doctype html><h1>Trailer fixture</h1>",
}));
await context.route(`${mediaOrigin}/poster.svg`, route => route.fulfill({
  contentType: "image/svg+xml",
  body: '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10" fill="red"/></svg>',
}));
const page = await context.newPage();
const errors = [];
page.on("pageerror", (error) => errors.push(error.message));
const results = [];
async function open(path, heading) {
  await page.goto(baseURL + path);
  await page
    .getByRole("heading", { name: heading, exact: true })
    .first()
    .waitFor();
}
async function layout(label, capture = false) {
  assert.equal(
    await page.locator("#root > div").evaluate(el => getComputedStyle(el).backgroundColor),
    "rgb(16, 17, 23)",
    label + ": customer cinema theme covers the whole page",
  );
  assert.equal(
    await page.evaluate(
      () => document.documentElement.scrollWidth > innerWidth,
    ),
    false,
    label + ": page overflow",
  );
  const smallButtons = await page
    .locator("button:visible")
    .evaluateAll((buttons) =>
      buttons
        .filter((b) => b.getBoundingClientRect().height < 43.9)
        .map((b) => b.textContent),
    );
  assert.deepEqual(smallButtons, [], label + ": touch targets");
  const unlabeled = await page
    .locator("button:visible")
    .evaluateAll(
      (buttons) =>
        buttons.filter(
          (b) => !b.textContent.trim() && !b.getAttribute("aria-label"),
        ).length,
    );
  assert.equal(unlabeled, 0, label + ": icon labels");
  if (capture && screenshotDir) {
    await page.evaluate(async () => { await document.fonts.ready; await Promise.all(document.getAnimations().filter(a => a.effect?.getTiming().iterations !== Infinity).map(a => a.finished.catch(() => {}))); });
    await page.screenshot({
      path: resolve(screenshotDir, label + ".png"),
      fullPage: true,
    });
  }
  results.push(label);
}
try {
  let releaseFilms;
  const filmResponse = new Promise(resolve => { releaseFilms = resolve; });
  const holdFilms = async route => { await filmResponse; await route.fallback(); };
  await page.route("**/films/", holdFilms);
  await page.goto(baseURL + "/");
  await page.getByRole("heading", { name: "Đang tìm những bộ phim dành cho bạn…", exact: true }).waitFor();
  try {
    assert.equal(await page.locator("#main-content").evaluate(el => el.getBoundingClientRect().height >= innerHeight - document.querySelector(".site-header").getBoundingClientRect().height - 1), true, "Home reserves its first screen while films load");
  } finally { releaseFilms(); }
  await page.getByRole("heading", { name: films[0].title, exact: true, level: 1 }).waitFor();
  await page.unroute("**/films/", holdFilms);
  await open("/", films[0].title);
  await page.setViewportSize({ width: 768, height: 1024 });
  await page.locator(".site-footer").scrollIntoViewIfNeeded();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.equal(await page.locator(".assistant").evaluate(el => getComputedStyle(el).position), "static", "Assistant stays below the footer when footer actions are visible");
  await page.setViewportSize({ width: 1280, height: 720 });
  await open("/", films[0].title);
  assert.equal(await page.getByRole("link", { name: "Đặt vé ngay", exact: true }).getAttribute("href"), "/ticket-booking?filmId=1");
  assert.equal(await page.getByRole("link", { name: "Chi tiết phim", exact: true }).getAttribute("href"), "/movie/1");
  assert.equal(await page.getByRole("link", { name: user.full_name, exact: true }).getAttribute("href"), "/user-info");
  for (const name of ["Lọc theo rạp", "Ngày xem"]) {
    assert.equal(await page.getByLabel(name, { exact: true }).evaluate(el => Array.from(el.labels || []).some(label => label.getBoundingClientRect().height > 0)), true, name + ": filter has a visible label");
  }
  const themeFailures = [];
  for (const path of ["/admin/films", "/review-moderation", "/Review-Moderation/", "/review-moderation//", "/%72eview-moderation", "/%61dmin/films"]) {
    await page.goto(baseURL + path);
    if (await page.locator(".customer-theme").count()) themeFailures.push(path + ": customer theme leaked into staff page");
    assert.equal(await page.locator("html").evaluate(el => getComputedStyle(el).backgroundColor), "rgb(247, 246, 243)");
  }
  await open("/ticket-booking", "Chọn lịch chiếu");
  for (const label of ["2. Chọn rạp", "3. Chọn ngày"]) {
    const control = page.getByLabel(label);
    assert.equal(await control.isDisabled(), true);
    if (await control.evaluate(el => getComputedStyle(el).backgroundColor) !== "rgb(36, 39, 52)") themeFailures.push(label + ": disabled field looks enabled");
  }
  assert.deepEqual(themeFailures, [], "Theme isolation and disabled fields");
  for (const [alias, canonical, tail, heading] of [
    ["/LoginPage", "/login", "?from=guest#form", "Chào mừng trở lại"],
    ["/loginPage", "/login", "?from=guest#form", "Chào mừng trở lại"],
    ["/loginpage", "/login", "?from=guest#form", "Chào mừng trở lại"],
    ["/userInfo", "/user-info", "?view=bookings#orders", "Thông tin & đơn vé"],
    ["/movies", "/movie", "?status=showing#films", "Phim tại rạp"],
    ["/MovieDetail/%31", "/movie/%31", "?ref=home#trailer", films[0].title],
    ["/%4DovieDetail/1", "/movie/1", "?ref=home#trailer", films[0].title],
    ["/TicketBooking", "/ticket-booking", "?filmId=1&theaterId=1#showtimes", "Chọn lịch chiếu"],
    ["/booking", "/ticket-booking", "?movieId=1&cinemaId=1#showtimes", "Chọn lịch chiếu"],
  ]) {
    await open(alias + tail, heading);
    await page.waitForURL(baseURL + canonical + tail);
    if (canonical === "/ticket-booking") {
      await page.waitForFunction(() => document.querySelector("#booking-theater").value === "1");
      assert.equal(await page.getByLabel("1. Chọn phim").inputValue(), "1");
    }
  }
  await open("/movie", "Phim tại rạp");
  await page.locator(`img[src="${films[1].image}"]`).scrollIntoViewIfNeeded();
  await page.waitForFunction(src => Array.from(document.images).some(image => image.src === src && image.naturalWidth > 0), films[1].image);
  for (const width of [320, 375, 390, 768, 820, 1024, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await open("/", films[0].title);
    await layout("home-" + width, true);
    assert.equal(await page.locator("#main-content").evaluate(el => getComputedStyle(el).animationName), "user-page-enter", "User pages enter on navigation");
    assert.equal(await page.locator('[aria-roledescription="carousel"]').count(), 0, "Editorial hero has no carousel");
    await page.getByRole("link", { name: "Xem tất cả", exact: true }).first().click();
    assert.equal(new URL(page.url()).searchParams.get("status"), "showing");
    await page.getByRole("button", { name: "Sắp chiếu", exact: true }).click();
    assert.equal(new URL(page.url()).searchParams.get("status"), "upcoming");
    await page.reload();
    await page.getByRole("heading", { name: "Phim tại rạp", exact: true }).waitFor();
    assert.equal(await page.locator(".movie-card").count(), 1);
    await page.goBack();
    await page.getByRole("button", { name: "Đang chiếu", exact: true }).waitFor();
    await open("/", films[0].title);
    if (width < 1024) {
      await page.getByRole("button", { name: "Mở menu" }).click();
      await page.keyboard.press("Escape");
      assert.equal(await page.getByRole("button", { name: "Mở menu" }).evaluate(el => el === document.activeElement), true, "Menu restores focus");
      await page.getByRole("button", { name: "Mở menu" }).click();
      await page
        .locator("#mobile-navigation")
        .getByRole("link", { name: "Phim", exact: true })
        .click();
      assert.equal(
        await page.locator("#mobile-navigation").count(),
        0,
        "Menu closes after navigation",
      );
    }
    await open("/movie", "Phim tại rạp");
    await page.getByLabel("Tìm phim theo tên").fill("Hành trình");
    assert.equal(await page.locator(".movie-card").count(), 1);
    await layout("movies-" + width, true);
    await open("/movie/1", films[0].title);
    await layout("detail-" + width, true);
    await page.getByRole("button", { name: "Xem trailer" }).click();
    await page.getByRole("dialog").waitFor();
    const trailer = page.locator("iframe");
    assert.equal(await trailer.getAttribute("src"), trailerEmbed);
    assert.equal(await trailer.getAttribute("sandbox"), "allow-scripts allow-same-origin");
    assert.equal(await trailer.getAttribute("referrerpolicy"), "strict-origin-when-cross-origin");
    assert.equal(await trailer.getAttribute("allowfullscreen"), "");
    await page.frameLocator("iframe").getByRole("heading", { name: "Trailer fixture" }).waitFor();
    await page.keyboard.press("Escape");
    assert.equal(
      await page.locator("dialog[open]").count(),
      0,
      "Trailer closes by keyboard",
    );
    await open("/movie/2", films[1].title);
    assert.equal(await page.getByRole("button", { name: "Xem trailer" }).count(), 0);
    assert.equal(await page.locator("iframe").count(), 0);
    if (width === 375) {
      await open("/movie/3", films[2].title);
      assert.equal(await page.getByRole("img", { name: films[2].title }).getAttribute("src"),
        "/poster-placeholder.svg");
    }
    await open("/ticket-booking?filmId=1", "Chọn lịch chiếu");
    await page.getByLabel("2. Chọn rạp").selectOption("1");
    assert.equal(await page.getByLabel("3. Chọn ngày").evaluate(el => getComputedStyle(el).backgroundColor), "rgb(16, 17, 23)", "Enabled date uses its normal surface");
    await page.getByLabel("3. Chọn ngày").fill(date);
    await page.getByRole("button", { name: /18:30/ }).waitFor();
    await layout("showtimes-" + width, true);
    await open("/seat-selection/11", "Chọn ghế");
    await layout("seats-" + width, true);
    const scroll = await page
      .locator(".seat-scroll")
      .evaluate((el) => ({ width: el.clientWidth, content: el.scrollWidth }));
    if (width === 375)
      assert.ok(
        scroll.content > scroll.width,
        "Seat map scrolls in its own region",
      );
    assert.equal(
      await page.getByRole("button", { name: /^Ghế A1,/ }).isDisabled(),
      true,
    );
    assert.equal(
      await page.getByRole("button", { name: /^Ghế A2,/ }).isDisabled(),
      true,
    );
    await open("/payment/77", "Hoàn tất đơn vé");
    await layout("payment-" + width, true);
    assert.equal(
      await page.getByText(/10 phút|10:00/).count(),
      0,
      "No invented payment deadline",
    );
    await open("/payment-result?bookingId=77", "Đang chờ xác nhận");
    assert.equal(await page.locator('svg[role="img"]').count(), 0);
    await layout("return-pending-" + width);
    await open("/user-info", "Thông tin & đơn vé");
    await page
      .getByRole("link", { name: "Tiếp tục thanh toán", exact: true })
      .waitFor();
    assert.ok(
      (await page.locator("body").innerText()).includes(films[0].title),
    );
    await layout("account-" + width, true);
    await open("/cinema", "Chọn rạp cho buổi xem");
    await page.getByRole("link", { name: "Chọn lịch tại rạp" }).waitFor();
    await layout("cinema-" + width, true);
    await page.getByRole("link", { name: "Chọn lịch tại rạp" }).click();
    assert.equal(new URL(page.url()).pathname, "/ticket-booking");
    assert.equal(new URL(page.url()).searchParams.get("theaterId"), "1");
    await page.getByLabel("1. Chọn phim").selectOption("1");
    await page.waitForFunction(() => !document.querySelector("#booking-theater").disabled);
    assert.equal(await page.getByLabel("2. Chọn rạp").inputValue(), "1", "Film selection keeps the originating theater when available");
    await open("/contact", "Thông tin cho buổi xem phim");
    assert.equal(await page.locator("form").count(), 0, "No simulated contact submission");
    assert.equal(await page.getByRole("link", { name: "Mở email hỗ trợ" }).getAttribute("href"), "mailto:hoidap@cgv.vn");
    await layout("support-" + width, true);
    await open("/about", "Phim, rạp và buổi xem của bạn");
    await page.locator('[data-moment-mounted="1"]').waitFor();
    await layout("about-" + width, true);
    await open("/missing-editorial-page", "Không tìm thấy trang");
    await layout("404-" + width, true);
    await open("/login", "Chào mừng trở lại");
    await layout("login-" + width, true);
    await page.getByRole("button", { name: "Đăng ký tài khoản" }).click();
    await page
      .getByRole("heading", { name: "Tạo tài khoản", exact: true })
      .waitFor();
    await layout("signup-" + width);
  }
  await page.setViewportSize({ width: 375, height: 812 });
  await open("/ticket-booking?filmId=1", "Chọn lịch chiếu");
  await page.getByLabel("2. Chọn rạp").selectOption("1");
  await page.getByLabel("3. Chọn ngày").fill(date);
  await page.getByRole("button", { name: /18:30/ }).click();
  await page.getByRole("button", { name: "Tiếp tục chọn ghế" }).click();
  await page.getByRole("heading", { name: "Chọn ghế", exact: true }).waitFor();
  await page.getByRole("button", { name: /^Ghế A3,/ }).click();
  await page.getByText(/Giữ đến/).waitFor();
  assert.equal(
    await page
      .getByRole("button", { name: /^Ghế A3,/ })
      .getAttribute("aria-pressed"),
    "true",
  );
  await page.getByRole("button", { name: /^Ghế A3,/ }).click();
  assert.equal(
    await page
      .getByRole("button", { name: "Tiếp tục chọn bỏng, nước", exact: true })
      .isDisabled(),
    true,
  );
  await page.getByRole("button", { name: /^Ghế A3,/ }).click();
  await page
    .getByRole("button", { name: "Tiếp tục chọn bỏng, nước", exact: true })
    .click();
  await page.getByRole("heading", { name: "Bỏng, nước & combo", exact: true }).waitFor();
  await page.getByRole("button", { name: "Bỏ qua, chỉ mua vé", exact: true }).click();
  await page
    .getByRole("heading", { name: "Hoàn tất đơn vé", exact: true })
    .waitFor();
  await page.getByRole("button", { name: /^Thanh toán 120/ }).click();
  await page.getByText("VNPay kiểm thử đang bận", { exact: true }).waitFor();
  assert.equal(
    await page.locator("h2").filter({ hasText: films[0].title }).count(),
    1,
    "Payment error preserves order",
  );
  assert.equal(
    calls.some(
      (c) => c.method === "PATCH" && c.path.includes("payment-status"),
    ),
    false,
    "No client-invented cancellation",
  );

  booking = { ...booking, paymentStatus: "PAID", bookingStatus: "CONFIRMED" };
  await open("/payment-result?bookingId=77", "Thanh toán thành công");
  assert.equal(
    await page.getByRole("heading", { name: "Vé điện tử của bạn" }).count(),
    1,
  );
  await layout("return-success-375", true);
  booking = { ...booking, paymentStatus: "FAILED", bookingStatus: "CANCELLED" };
  await open("/payment-result?bookingId=77", "Thanh toán không thành công");
  assert.equal(
    await page.getByRole("heading", { name: "Vé điện tử của bạn" }).count(),
    0,
  );
  await layout("return-failed-375");
  bookingFail = true;
  await open("/payment-result?bookingId=77", "Chưa xác minh được giao dịch");
  await layout("return-error-375");
  bookingFail = false;
  booking = { ...booking, paymentStatus: "PENDING", bookingStatus: "PENDING" };
  returnState = "error";
  await open(
    "/payment-result?vnp_TxnRef=77&vnp_ResponseCode=00&vnp_SecureHash=test-only-invalid",
    "Chưa xác minh được giao dịch",
  );
  assert.equal(
    await page.getByRole("heading", { name: "Vé điện tử của bạn" }).count(),
    0,
    "Query code alone cannot confirm payment",
  );
  returnState = "success";
  booking = { ...booking, paymentStatus: "PAID", bookingStatus: "CONFIRMED" };
  await page.getByRole("button", { name: "Kiểm tra lại trạng thái" }).click();
  await page
    .getByRole("heading", { name: "Thanh toán thành công", exact: true })
    .waitFor();

  await open("/user-info", "Thông tin & đơn vé");
  await page.getByRole("button", { name: "Chỉnh sửa thông tin" }).click();
  await page.getByLabel("Họ và tên").fill("Tên đã chỉnh sửa");
  await page.getByRole("button", { name: "Lưu thông tin" }).click();
  await page
    .getByText("Thông tin tài khoản đã được cập nhật.", { exact: true })
    .waitFor();
  assert.equal(
    await page.evaluate(
      () => JSON.parse(localStorage.getItem("userInfo")).access_token,
    ),
    "test-only-token",
  );

  filmsFail = true;
  await open("/", "Chưa tải được danh sách phim");
  await layout("home-error-375");
  filmsFail = false;
  await page.getByRole("button", { name: "Thử lại", exact: true }).click();
  await page
    .getByRole("heading", { name: films[0].title, exact: true })
    .first()
    .waitFor();
  filmsEmpty = true;
  await open("/", "Phim & lịch chiếu tại CGV");
  await layout("home-empty-375", true);
  filmsEmpty = false;
  await open("/movie", "Phim tại rạp");
  await page.getByLabel("Tìm phim theo tên").fill("không có phim này");
  await page
    .getByRole("heading", { name: "Không tìm thấy phim phù hợp" })
    .waitFor();

  await open("/seat-selection/11", "Chọn ghế");
  // Simulate backend expiry, then verify reconciliation without inventing a TTL.
  seats = seats.map((seat) => ({
    ...seat,
    status: seat.seat_id === 3 ? "AVAILABLE" : seat.status,
    is_held_by_me: false,
    hold_expired_at: null, hold_token: '00000000-0000-0000-0000-000000000001',
  }));
  await page.getByRole("button", { name: "Cập nhật", exact: true }).click();
  await page.waitForFunction(
    () =>
      document
        .querySelector('button[aria-label^="Ghế A3,"]')
        ?.getAttribute("aria-pressed") === "false",
  );
  assert.equal(
    await page
      .getByRole("button", { name: /^Ghế A3,/ })
      .getAttribute("aria-pressed"),
    "false",
  );
  assert.equal(
    await page
      .getByRole("button", { name: "Tiếp tục chọn bỏng, nước", exact: true })
      .isDisabled(),
    true,
  );
  await page.evaluate(() => {
    localStorage.removeItem("userInfo");
    window.dispatchEvent(new Event("loginStatusChanged"));
  });
  await page.locator('.site-header .account-link[href="/login"]').waitFor({ state: "attached" });
  await page.getByRole("button", { name: /^Ghế A3,/ }).click();
  await page
    .getByRole("heading", { name: "Chào mừng trở lại", exact: true })
    .waitFor();
  await page.waitForURL(baseURL + "/login");
  await page.evaluate(() => {
    history.replaceState(history.state, "", "/LoginPage?from=seat#form");
    window.dispatchEvent(new PopStateEvent("popstate", { state: history.state }));
  });
  await page.waitForURL(baseURL + "/login?from=seat#form");
  await page.getByRole("status").filter({ hasText: "Vui lòng đăng nhập để đặt vé" }).waitFor();
  await page.getByLabel("Tên đăng nhập").fill("ui-test");
  await page.getByLabel("Mật khẩu", { exact: true }).fill("test-only-password");
  await page.getByRole("button", { name: "Đăng nhập", exact: true }).click();
  await page.getByRole("heading", { name: "Chọn ghế", exact: true }).waitFor();
  await page.waitForURL(baseURL + "/seat-selection/11");
  assert.equal(
    await page.evaluate(
      () => JSON.parse(localStorage.getItem("userInfo")).access_token,
    ),
    "test-only-token",
  );
  await page
    .getByRole("button", { name: "Hỏi trợ lý", exact: true })
    .scrollIntoViewIfNeeded();
  await page.getByRole("button", { name: "Hỏi trợ lý", exact: true }).click();
  await page
    .getByRole("button", { name: "Đóng trợ lý", exact: true })
    .waitFor();
  await layout("assistant-375", true);
  await page.getByRole("button", { name: "Lịch sử", exact: true }).click();
  await page.getByRole("button", { name: /^Hội thoại đã lưu/ }).click();
  await page.getByText("Hướng dẫn đã lưu", { exact: true }).waitFor();
  await page.getByRole("button", { name: "Tải tin nhắn cũ hơn", exact: true }).click();
  await page.getByText("Câu hỏi đầu tiên", { exact: true }).waitFor();
  await page.getByLabel("Câu hỏi cho trợ lý").fill("Cách đặt vé?");
  await page.getByRole("button", { name: "Gửi", exact: true }).click();
  await page.getByText("Câu trả lời vừa lưu", { exact: true }).waitFor();
  assert.equal(calls.filter(c => c.path === "/ai/chat").at(-1).body.includes(savedChatId), true);
  await page.getByRole("button", { name: "Hội thoại mới", exact: true }).click();
  await page.getByLabel("Câu hỏi cho trợ lý").fill("Hội thoại mới để kiểm tra tải lại");
  await page.getByRole("button", { name: "Gửi", exact: true }).click();
  await page.getByText("Câu trả lời vừa lưu", { exact: true }).waitFor();
  await page.reload();
  await page.getByRole("button", { name: "Hỏi trợ lý", exact: true }).click();
  await page.getByRole("button", { name: "Lịch sử", exact: true }).click();
  const recentConversation = page.getByRole("button", { name: /^Hội thoại mới để kiểm tra tải lại/ });
  await recentConversation.click();
  await page.getByRole("log").getByText("Hội thoại mới để kiểm tra tải lại", { exact: true }).waitFor();
  await page.getByRole("button", { name: "Lịch sử", exact: true }).click();
  await page.getByRole("button", { name: "Xóa hội thoại", exact: true }).click();
  await page.getByRole("log").getByText("Hội thoại mới để kiểm tra tải lại", { exact: true }).waitFor({ state: "detached" });
  assert.equal(await recentConversation.count(), 0);
  assert.equal(await page.locator(":focus").getAttribute("id"), "ai-conversation-history");
  await layout("assistant-history-375", true);
  await page.keyboard.press("Escape");
  await page.locator("#cinema-assistant").waitFor({ state: "detached" });
  assert.equal(await page.locator("#cinema-assistant").count(), 0);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await open("/movie", "Phim tại rạp");
  await page
    .getByRole("link", { name: /^Xem chi tiết/ })
    .first()
    .focus();
  assert.notEqual(
    await page
      .locator(":focus")
      .evaluate((el) => getComputedStyle(el).outlineStyle),
    "none",
  );
  assert.equal(
    await page
      .locator(".movie-card")
      .first()
      .evaluate((el) => getComputedStyle(el).transitionDuration),
    "1e-05s",
  );
  assert.deepEqual(errors, [], "No browser runtime errors");
  console.log(
    JSON.stringify(
      {
        passedLayouts: results.length,
        layouts: results,
        checked: [
          "editorial hero", "URL filters reload/back", "canonical routes and legacy aliases", "cinema context", "support without simulated send",
          "mobile menu",
          "search",
          "external poster and trailer, trailer keyboard",
          "hold/release payload",
          "booking payload",
          "VNPay error retry",
          "pending/success/failure/unverified",
          "profile session",
          "API retry",
          "empty",
          "assistant",
          "chat history, older messages, continuation, reload and deletion",
          "backend hold reconciliation",
          "login returns to seat selection",
          "focus",
          "reduced motion",
        ],
        browserErrors: errors,
        paymentRequests: "isolated fixtures only",
      },
      null,
      2,
    ),
  );
} finally {
  await browser.close();
}
