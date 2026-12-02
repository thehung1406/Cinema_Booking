// Browser contracts use isolated fixtures. No requests reach a real backend.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const browser = await chromium.launch({ headless: true, ...(process.env.BROWSER_EXECUTABLE ? { executablePath: process.env.BROWSER_EXECUTABLE } : {}) });
const baseURL = process.env.UI_BASE_URL || "http://127.0.0.1:5173";
const screenshotDir = process.env.UI_SCREENSHOT_DIR;
if (screenshotDir) await mkdir(screenshotDir, { recursive: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
const errors = [];
page.on("pageerror", (error) => errors.push(error.message));
const user = { id: 1, username: "admin-test", full_name: "Quản trị viên kiểm thử", role: "ADMIN", access_token: "isolated-test-token" };
await page.addInitScript((value) => localStorage.setItem("userInfo", JSON.stringify(value)), user);
const permissions = ["films.manage", "rooms.manage", "showtimes.manage", "seat_types.manage", "users.manage", "roles.manage", "knowledge.manage", "reports.view"];
const roles = [{ id: 1, code: "ADMIN", name: "Quản trị viên" }, { id: 2, code: "MANAGER", name: "Quản lý" }, { id: 3, code: "STAFF", name: "Nhân viên" }];
const films = [{ id: 1, title: "Hành trình điện ảnh", duration_minutes: 120, genre_ids: [1], format_ids: [1], release_date: "2026-01-01", end_date: "2030-12-31", rating: "T13", language: "Tiếng Việt" }];
const roomTypes = [{ id: 1, code: "2D", name: "Chuẩn 2D" }, { id: 2, code: "IMAX", name: "Rạp IMAX" }];
const rooms = [{ id: 1, theater_id: 1, name: "Phòng 01", capacity: 20, room_type_id: 1, room_type: "2D", status: "ACTIVE" }];
const prices = [{ id: 1, room_id: 1, name: "Standard", base_price: "75000" }];
const seats = [{ id: 1, room_id: 1, seat_type_id: 1, seat_name: "A1" }];
const employees = [{ ...user, email: "admin@example.com", phone: "0900000000", role_id: 1, is_active: true }];
const documents = [];
const shows = [];
const rolePermissions = new Map([[1, permissions], [2, permissions.slice(0, 4)], [3, []]]);
let role = "ADMIN";
let rejectSchedule = true;
const writes = [];
let activeHold = true;
let closeHasActiveHold = true;
let bookingAvailable = false;
let publicationAvailable = true;
let reportStale = true;
let reportTitle = "Phim #1";
let catalogAvailable = true;


await page.route("**/*", async (route) => {
  const request = route.request();
  if (!["fetch", "xhr"].includes(request.resourceType())) return route.continue();
  const url = new URL(request.url());
  const path = url.pathname.replace(/^\/api/, "").replace(/\/$/, "");
  const method = request.method();
  const body = method !== "GET" && request.postData() ? request.postDataJSON() : null;
  if (body) writes.push({ path, method, body });
  const respond = (data, status = 200) => route.fulfill({ status, json: data });
  if (path === "/admin/session") {
    if (role === "USER") return respond({ detail: "Không đủ quyền" }, 403);
    const granted = role === "ADMIN" ? permissions : role === "MANAGER" ? permissions.slice(0, 4) : ["films.manage"];
    return respond({ user: { ...user, role }, permissions: granted });
  }
  if (path === "/admin/catalog") {
    if (!catalogAvailable) return respond({ detail: "Danh mục phim không khả dụng" }, 503);
    return respond({ films, rooms, room_types: roomTypes, genres: [{ id: 1, name: "Hành động" }], formats: [{ id: 1, name: "2D", code: "2D" }], theaters: [{ id: 1, name: "CGV Kiểm thử" }] });
  }
  const roomTypeMatch = path.match(/^\/admin\/room-types(?:\/(\d+))?$/);
  if (roomTypeMatch) {
    if (role === "STAFF") return respond({ detail: "Không đủ quyền" }, 403);
    if (method === "GET") {
      const q = (url.searchParams.get("q") || "").toLowerCase();
      const filtered = roomTypes.filter(({ code, name }) => code.toLowerCase().includes(q) || name.toLowerCase().includes(q));
      return respond({ items: filtered, total: filtered.length });
    }
    const id = Number(roomTypeMatch[1]);
    const index = roomTypes.findIndex((item) => item.id === id);
    if (method === "DELETE") {
      if (rooms.some((room) => room.room_type_id === id)) return respond({ detail: "Loại phòng đang được sử dụng" }, 409);
      roomTypes.splice(index, 1);
      return route.fulfill({ status: 204 });
    }
    const code = body.code.trim().toUpperCase();
    if (roomTypes.some((item) => item.code === code && item.id !== id)) return respond({ detail: "Mã loại phòng đã tồn tại" }, 409);
    const item = { id: id || Math.max(...roomTypes.map((type) => type.id)) + 1, code, name: body.name.trim() };
    if (method === "PUT") roomTypes[index] = item;
    else roomTypes.push(item);
    return respond(item, method === "POST" ? 201 : 200);
  }
  if (path === "/access-control/roles") return respond(roles);
  if (path === "/access-control/permissions") return respond(permissions.map((code, index) => ({ id: index + 1, code, name: code })));
  const permissionMatch = path.match(/^\/access-control\/roles\/(\d+)\/permissions$/);
  if (permissionMatch) {
    const id = Number(permissionMatch[1]);
    if (method === "PUT") { rolePermissions.set(id, body.permission_ids.map((i) => permissions[i - 1])); return respond(body); }
    return respond((rolePermissions.get(id) || []).map((code) => ({ id: permissions.indexOf(code) + 1, code, name: code })));
  }
  const assignment = path.match(/^\/access-control\/users\/(\d+)\/role$/);
  if (assignment) {
    const employee = employees.find((item) => item.id === Number(assignment[1]));
    Object.assign(employee, { role_id: body.role_id, role: roles.find((item) => item.id === body.role_id)?.code });
    return respond(employee);
  }
  const status = path.match(/^\/admin\/employees\/(\d+)\/status$/);
  if (status) { const employee = employees.find((item) => item.id === Number(status[1])); Object.assign(employee, body); return respond(employee); }
  if (path === "/admin/rooms/1/seats") {
    if (method === "GET") return respond({ room: rooms[0], seats, seat_types: prices });
    const seat = { ...body, id: seats.length + 1, room_id: 1 }; seats.push(seat); return respond(seat, 201);
  }
  const docMatch = path.match(/^\/admin\/documents\/(\d+)(\/approval)?$/);
  if (docMatch) {
    const doc = documents.find((item) => item.id === Number(docMatch[1]));
    if (docMatch[2]) { assert.equal(body.version, doc.version); assert.equal(body.expected_updated_at, doc.updated_at); doc.approved = body.approved; return respond(doc); }
    if (method === "DELETE") { documents.splice(documents.indexOf(doc), 1); return respond({ message: "Đã xóa" }); }
    return respond(doc);
  }
  if (path === "/admin/reports.csv") return route.fulfill({ status: 200, contentType: "text/csv; charset=utf-8", body: "film_id,title,revenue_vnd\n1,Hành trình điện ảnh,150000\n" });
  if (path === "/admin/reports") return respond({ revenue: "150000", booking_count: 2, ticket_count: 2, occupied_seats: 2, seat_slots: 20, occupancy: 10,
    sentiments: { positive: 3, neutral: 1, negative: 1, total: 6, pending: 1, coverage: 83.33 }, by_film: [{ film_id: 1, title: reportTitle, revenue: "150000", bookings: 2, tickets: 2 }],
    filters: Object.fromEntries(url.searchParams), as_of: new Date().toISOString(), stale: reportStale,
    watermarks: Object.fromEntries(["booking", "payment", "catalog", "cinema", "review"].map((source) => [source, {
      verified_at: reportStale && source === "payment" ? null : new Date().toISOString(),
    }])) });
  const entities = { films, rooms, prices, employees, documents, showtimes: shows };
  const salesMatch = path.match(/^\/admin\/showtimes\/(\d+)\/sales\/(open|close|publish)$/);
  if (salesMatch && method === "POST") {
    const index = shows.findIndex((item) => item.id === Number(salesMatch[1]));
    const show = shows[index];
    const action = salesMatch[2];
    if (action === "publish") {
      if (!publicationAvailable) return respond({ detail: "Booking chưa xác nhận cấu hình" }, 503);
      if (show.sales_version === 0) Object.assign(show, { sales_version: 1, sales_state: "OPEN" });
      show.sales_acknowledged = true;
      if (show.deletion_pending) shows.splice(index, 1);
      return respond(show);
    }
    const opening = action === "open";
    if (opening && !bookingAvailable) {
      show.sales_state = "CLOSING";
      return respond({ detail: "Dịch vụ đặt vé chưa khả dụng" }, 503);
    }
    show.sales_state = opening ? "OPEN" : "CLOSED";
    if (!opening && closeHasActiveHold) return respond({ detail: "Còn hold hoặc đơn đang xử lý" }, 409);
    return respond(show);
  }
  const match = path.match(/^\/admin\/(films|rooms|prices|employees|documents|showtimes)(?:\/(\d+))?$/);
  if (match) {
    const items = entities[match[1]];
    if (method === "GET") {
      const q = (url.searchParams.get("q") || "").toLowerCase();
      const filtered = items.filter((item) => !q || (item.title || item.name || item.username || "").toLowerCase().includes(q));
      return respond({ items: filtered, total: filtered.length });
    }
    if (match[1] === "showtimes" && rejectSchedule) { rejectSchedule = false; return respond({ detail: "Lịch chiếu bị trùng trong phòng. Vui lòng chọn lại thời gian." }, 409); }
    if (match[1] === "rooms" && (method === "POST" || method === "PUT")) {
      assert.equal(typeof body.room_type_id, "number");
      assert.equal(Object.hasOwn(body, "room_type"), false);
      const roomType = roomTypes.find((item) => item.id === body.room_type_id);
      const room = { ...body, room_type: roomType.code, id: Number(match[2]) || rooms.length + 1 };
      if (method === "PUT") {
        rooms[rooms.findIndex((item) => item.id === room.id)] = room;
        return respond(room);
      }
      rooms.push(room);
      return respond(room, 201);
    }
    if (match[1] === "prices" && method === "PUT" && activeHold) {
      return respond({ detail: "Suất chiếu còn lượt giữ ghế hoặc đơn đang xử lý" }, 409);
    }
    if (method === "DELETE") {
      const index = items.findIndex((item) => item.id === Number(match[2]));
      if (match[1] === "showtimes" && !publicationAvailable) {
        const show = items[index];
        Object.assign(show, { deletion_pending: true, status: "CANCELLED", sales_state: "CLOSED", sales_acknowledged: false, sales_version: show.sales_version + 1 });
        return respond({ detail: "Booking chưa xác nhận cấu hình" }, 503);
      }
      items.splice(index, 1);
      return respond({ message: "Đã xóa" });
    }
    const item = { ...body, id: Number(match[2]) || items.length + 1 };
    if (match[1] === "employees") { item.is_active = true; item.role = roles.find((r) => r.id === body.role_id)?.code; }
    if (match[1] === "documents") Object.assign(item, { approved: false, updated_at: new Date().toISOString(), chunks: [{ id: 1, content: body.content, embedding_version: "test" }] });
    if (match[1] === "showtimes") Object.assign(item, { status: "ACTIVE", sales_state: "OPEN", sales_acknowledged: true, sales_version: 1 });
    if (match[2]) items.splice(items.findIndex((old) => old.id === item.id), 1, item); else items.push(item);
    return respond(item, method === "POST" ? 201 : 200);
  }
  if (path === "/ai/conversations") return respond([]);
  return respond({ detail: `Unexpected test request ${method} ${path}` }, 404);
});

try {
  await page.goto(`${baseURL}/admin`);
  await page.getByRole("heading", { name: "Quản lý phim", exact: true }).waitFor();
  await page.setViewportSize({ width: 1440, height: 768 });
  await page.evaluate(() => document.fonts.ready);
  await page.locator('.admin-sidebar').evaluate(sidebar => { sidebar.scrollTop = sidebar.scrollHeight; });
  assert.ok(await page.locator('.admin-back').evaluate(link => {
    const bounds = link.getBoundingClientRect();
    return bounds.top >= 0 && bounds.bottom <= innerHeight;
  }), 'All admin sidebar links must be reachable on shorter desktop screens');
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.getByRole("button", { name: "Thêm phim", exact: false }).click();
  await page.getByLabel("Tên phim *", { exact: true }).fill("Phim mới kiểm thử");
  await page.getByLabel("Hành động", { exact: true }).check();
  await page.getByLabel("2D", { exact: true }).check();
  await page.getByRole("button", { name: "Lưu thay đổi" }).click();
  await page.getByRole("cell", { name: /Phim mới kiểm thử/ }).waitFor();
  assert.deepEqual(writes.find((write) => write.path === "/admin/films").body.genre_ids, [1]);

  catalogAvailable = false;
  await page.getByRole("link", { name: "Loại phòng chiếu", exact: true }).click();
  await page.getByRole("heading", { name: "Loại phòng chiếu", exact: true }).waitFor();
  await page.getByRole("cell", { name: "Chuẩn 2D", exact: true }).waitFor();
  await page.getByRole("button", { name: "Thêm loại phòng" }).click();
  const roomTypeEditor = page.getByRole("dialog");
  const codeField = roomTypeEditor.getByLabel("Mã loại phòng *", { exact: true });
  const typeNameField = roomTypeEditor.getByLabel("Tên loại phòng *", { exact: true });
  await codeField.fill("2D");
  await typeNameField.fill("Phòng đặc biệt");
  await roomTypeEditor.getByRole("button", { name: "Lưu thay đổi" }).click();
  await roomTypeEditor.getByRole("alert").filter({ hasText: "Mã loại phòng đã tồn tại" }).waitFor();
  assert.equal(await typeNameField.inputValue(), "Phòng đặc biệt");
  await codeField.fill("SPX");
  await roomTypeEditor.getByRole("button", { name: "Lưu thay đổi" }).click();
  const createdType = page.getByRole("row").filter({ has: page.getByRole("cell", { name: "SPX", exact: true }) });
  await createdType.getByRole("cell", { name: "Phòng đặc biệt", exact: true }).waitFor();

  const roomTypeSearch = page.getByRole("searchbox", { name: "Tìm kiếm", exact: true });
  await roomTypeSearch.fill("spx");
  await page.getByText("1–1 / 1 bản ghi", { exact: true }).waitFor();
  await createdType.getByRole("button", { name: "Sửa", exact: true }).click();
  assert.equal(await codeField.inputValue(), "SPX");
  await typeNameField.fill("Phòng nâng cấp");
  await roomTypeEditor.getByRole("button", { name: "Lưu thay đổi" }).click();
  await createdType.getByRole("cell", { name: "Phòng nâng cấp", exact: true }).waitFor();
  assert.deepEqual(writes.find((write) => write.path === "/admin/room-types/3" && write.method === "PUT").body, { code: "SPX", name: "Phòng nâng cấp" });
  await roomTypeSearch.fill("nâng cấp");
  await page.getByText("1–1 / 1 bản ghi", { exact: true }).waitFor();
  await createdType.getByRole("cell", { name: "Phòng nâng cấp", exact: true }).waitFor();
  await roomTypeSearch.clear();

  const referencedType = page.getByRole("row").filter({ has: page.getByRole("cell", { name: "2D", exact: true }) });
  await referencedType.getByRole("button", { name: "Xóa", exact: true }).click();
  await roomTypeEditor.getByRole("button", { name: "Xác nhận", exact: true }).click();
  await roomTypeEditor.getByRole("alert").filter({ hasText: "Loại phòng đang được sử dụng" }).waitFor();
  await roomTypeEditor.getByRole("button", { name: "Hủy", exact: true }).click();

  catalogAvailable = true;
  await page.getByRole("link", { name: "Phòng chiếu & ghế", exact: true }).click();
  const existingRoom = page.getByRole("row").filter({ has: page.getByRole("cell", { name: "Phòng 01", exact: true }) });
  await existingRoom.getByRole("cell", { name: "Chuẩn 2D", exact: true }).waitFor();
  await page.getByRole("button", { name: "Thêm phòng chiếu" }).click();
  const roomEditor = page.getByRole("dialog");
  const roomTypeSelect = roomEditor.getByRole("combobox", { name: "Loại phòng *", exact: true });
  assert.equal(await roomTypeSelect.inputValue(), "");
  await roomEditor.getByLabel("Rạp *", { exact: true }).selectOption("1");
  await roomEditor.getByLabel("Tên phòng *", { exact: true }).fill("Phòng mới kiểm thử");
  await roomEditor.getByRole("button", { name: "Lưu thay đổi" }).click();
  assert.equal(await roomTypeSelect.evaluate((select) => select.validity.valueMissing), true);
  assert.equal(writes.some((write) => write.path === "/admin/rooms" && write.method === "POST"), false);
  await roomTypeSelect.selectOption({ label: "Phòng nâng cấp (SPX)" });
  await roomEditor.getByRole("button", { name: "Lưu thay đổi" }).click();
  const createdRoom = page.getByRole("row").filter({ has: page.getByRole("cell", { name: "Phòng mới kiểm thử", exact: true }) });
  await createdRoom.getByRole("cell", { name: "Phòng nâng cấp", exact: true }).waitFor();
  assert.deepEqual(writes.find((write) => write.path === "/admin/rooms" && write.method === "POST").body,
    { theater_id: 1, name: "Phòng mới kiểm thử", capacity: 100, room_type_id: 3, status: "ACTIVE" });

  await existingRoom.getByRole("button", { name: "Sửa", exact: true }).click();
  assert.equal(await roomTypeSelect.inputValue(), "1");
  await roomTypeSelect.selectOption({ label: "Rạp IMAX (IMAX)" });
  await roomEditor.getByRole("button", { name: "Lưu thay đổi" }).click();
  await roomEditor.waitFor({ state: "hidden" });
  await existingRoom.getByRole("cell", { name: "Rạp IMAX", exact: true }).waitFor();
  assert.deepEqual(writes.find((write) => write.path === "/admin/rooms/1" && write.method === "PUT").body,
    { theater_id: 1, name: "Phòng 01", capacity: 20, room_type_id: 2, status: "ACTIVE" });

  catalogAvailable = false;
  await page.getByRole("link", { name: "Loại phòng chiếu", exact: true }).click();
  await referencedType.getByRole("button", { name: "Xóa", exact: true }).click();
  await roomTypeEditor.getByRole("button", { name: "Xác nhận", exact: true }).click();
  await page.getByRole("status").filter({ hasText: "Đã xóa thành công." }).waitFor();
  await page.getByText("1–2 / 2 bản ghi", { exact: true }).waitFor();
  assert.equal(await referencedType.count(), 0);

  catalogAvailable = true;
  await page.getByRole("link", { name: "Phòng chiếu & ghế", exact: true }).click();
  await existingRoom.getByRole("link", { name: "Sơ đồ ghế" }).click();
  await page.getByRole("button", { name: "Thêm ghế", exact: false }).click();
  await page.getByLabel("Vị trí ghế *").fill("A2");
  await page.getByLabel("Loại ghế *", { exact: true }).selectOption("1");
  await page.getByRole("button", { name: "Lưu thay đổi" }).click();
  await page.getByRole("button", { name: "Sửa ghế A2", exact: true }).waitFor();

  await page.getByRole("link", { name: "Lịch chiếu", exact: true }).click();
  await page.getByRole("button", { name: "Thêm suất chiếu", exact: false }).click();
  await page.getByLabel("Phim *", { exact: true }).selectOption("1");
  await page.getByLabel("Phòng chiếu *", { exact: true }).selectOption("1");
  await page.getByLabel("Định dạng *", { exact: true }).selectOption("1");
  await page.getByRole("button", { name: "Lưu thay đổi" }).click();
  await page.getByRole("alert").filter({ hasText: "Lịch chiếu bị trùng" }).waitFor();
  assert.equal(await page.getByLabel("Phim *", { exact: true }).inputValue(), "1");
  await page.getByLabel("Giờ bắt đầu *").fill("15:00");
  await page.getByRole("button", { name: "Lưu thay đổi" }).click();
  await page.getByRole("cell", { name: "15:00 – 20:00", exact: true }).waitFor();
  const showRow = page.getByRole("row").filter({ hasText: "15:00 – 20:00" });
  const closeSales = showRow.getByRole("button", { name: "Đóng nhận hold", exact: true });
  const openSales = showRow.getByRole("button", { name: "Mở nhận hold", exact: true });
  await showRow.getByRole("cell", { name: /Đang mở/ }).waitFor();
  await closeSales.click();
  await showRow.getByRole("cell", { name: /Đang đóng/ }).waitFor();
  await page.getByRole("alert").filter({ hasText: "Còn hold hoặc đơn đang xử lý" }).waitFor();
  closeHasActiveHold = false;
  const openRefresh = page.waitForResponse((response) => response.request().method() === "GET" &&
    new URL(response.url()).pathname.endsWith("/admin/showtimes") && response.ok());
  await openSales.click();
  await openRefresh;
  await showRow.getByRole("cell", { name: /Đang đóng/ }).waitFor();
  const openError = page.getByRole("alert").filter({ hasText: "Dịch vụ đặt vé chưa khả dụng" });
  await openError.waitFor();
  bookingAvailable = true;
  await openSales.click();
  await showRow.getByRole("cell", { name: /Đang mở/ }).waitFor();
  await openError.waitFor({ state: "hidden" });
  await closeSales.click();
  await showRow.getByRole("cell", { name: /Đang đóng/ }).waitFor();

  publicationAvailable = false;
  await showRow.getByRole("button", { name: "Xóa", exact: true }).click();
  const deleteShow = page.getByRole("dialog", { name: "Xác nhận xóa" });
  await deleteShow.getByRole("button", { name: "Xác nhận", exact: true }).click();
  await deleteShow.getByRole("alert").filter({ hasText: "Booking chưa xác nhận cấu hình" }).waitFor();
  await deleteShow.getByRole("button", { name: "Hủy", exact: true }).click();
  await showRow.getByText("Đã hủy · Chờ công bố", { exact: true }).waitFor();
  const publishDeletion = showRow.getByRole("button", { name: "Công bố lại", exact: true });
  assert.equal(await showRow.getByRole("button").count(), 1);
  await publishDeletion.click();
  await page.getByRole("alert").filter({ hasText: "Booking chưa xác nhận cấu hình" }).waitFor();
  publicationAvailable = true;
  await publishDeletion.click();
  await page.getByRole("cell", { name: "Chưa có dữ liệu phù hợp.", exact: true }).waitFor();
  assert.equal(await showRow.count(), 0);

  shows.push(
    { id: 2, room_id: 1, film_id: 1, format_id: 1, show_date: "2025-01-01", start_time: "12:00", end_time: "14:00",
      status: "COMPLETED", sales_state: "CLOSED", sales_version: 2, sales_acknowledged: false },
    { id: 3, room_id: 1, film_id: 1, format_id: 1, show_date: "2099-01-01", start_time: "16:00", end_time: "18:00",
      status: "ACTIVE", sales_state: "CLOSED", sales_version: 0, sales_acknowledged: false },
  );
  await page.reload();
  const pastShow = page.getByRole("row").filter({ hasText: "12:00 – 14:00" });
  const publishPast = pastShow.getByRole("button", { name: "Công bố lại", exact: true });
  await publishPast.waitFor();
  assert.equal(await pastShow.getByRole("button", { name: "Mở nhận hold", exact: true }).count(), 0);
  await publishPast.click();
  await publishPast.waitFor({ state: "hidden" });
  await pastShow.getByRole("cell", { name: /Đang đóng/ }).waitFor();
  assert.equal(await publishPast.count(), 0);

  const newShow = page.getByRole("row").filter({ hasText: "16:00 – 18:00" });
  await newShow.getByText("Chưa công bố", { exact: true }).waitFor();
  assert.equal(await newShow.getByRole("button", { name: "Mở nhận hold", exact: true }).count(), 0);
  await newShow.getByRole("button", { name: "Công bố", exact: true }).click();
  await newShow.getByRole("cell", { name: /Đang mở/ }).waitFor();
  await newShow.getByText("Phiên bản 1", { exact: true }).waitFor();

  await page.getByRole("link", { name: "Giá vé", exact: true }).click();
  await page.getByRole("button", { name: "Sửa", exact: true }).click();
  const priceEditor = page.getByRole("dialog");
  const priceField = priceEditor.getByLabel("Giá vé (VNĐ) *", { exact: true });
  const savePrice = priceEditor.getByRole("button", { name: "Lưu thay đổi" });
  await priceField.fill("99000");
  await savePrice.click();
  await priceEditor.getByRole("alert").filter({ hasText: "Suất chiếu còn lượt giữ ghế hoặc đơn đang xử lý" }).waitFor();
  assert.equal(prices[0].base_price, "75000");
  assert.equal(await priceField.inputValue(), "99000");
  activeHold = false;
  await savePrice.click();
  await priceEditor.waitFor({ state: "hidden" });
  await page.getByRole("cell", { name: /99.000/ }).waitFor();

  await page.getByRole("link", { name: "Nhân viên", exact: true }).click();
  await page.getByRole("button", { name: "Thêm nhân viên", exact: false }).click();
  await page.getByLabel("Họ và tên *").fill("Nhân viên kiểm thử");
  await page.getByLabel("Email *", { exact: true }).fill("staff@example.com");
  await page.getByLabel("Tên đăng nhập *").fill("staff.test");
  await page.getByLabel(/Mật khẩu ban đầu/).fill("test-password-123");
  await page.getByLabel("Vai trò *", { exact: true }).selectOption("3");
  await page.getByRole("button", { name: "Lưu thay đổi" }).click();
  const staff = page.getByRole("row").filter({ hasText: "staff@example.com" });
  await staff.getByRole("button", { name: "Vai trò", exact: true }).click();
  await page.getByRole("dialog").getByLabel("Vai trò", { exact: true }).selectOption("2");
  await page.getByRole("button", { name: "Lưu thay đổi" }).click();
  await staff.getByRole("cell", { name: "Quản lý", exact: true }).waitFor();
  await staff.getByRole("button", { name: "Khóa", exact: true }).click();
  await page.getByRole("button", { name: "Xác nhận", exact: true }).click();
  await staff.getByText("Đã khóa", { exact: true }).waitFor();

  await page.getByRole("link", { name: "Phân quyền", exact: true }).click();
  await page.getByLabel("Vai trò", { exact: true }).selectOption("3");
  await page.getByLabel("reports.view (reports.view)", { exact: true }).check();
  await page.getByRole("button", { name: "Lưu phân quyền" }).click();
  await page.getByRole("status").filter({ hasText: "Đã lưu phân quyền" }).waitFor();

  await page.getByRole("link", { name: "Tài liệu chatbot", exact: true }).click();
  await page.getByRole("button", { name: "Nhập tài liệu", exact: false }).click();
  await page.getByLabel("Mã nguồn tài liệu *").fill("policy-test");
  await page.getByLabel("Tiêu đề *", { exact: true }).fill("Chính sách đặt vé kiểm thử");
  await page.getByLabel("Nội dung tài liệu *").fill("Đặt vé bằng cách chọn phim, suất chiếu và ghế ngồi.");
  await page.getByRole("button", { name: "Lưu & xử lý tài liệu" }).click();
  await page.getByRole("button", { name: "Xem / duyệt" }).click();
  await page.getByRole("button", { name: "Phê duyệt phiên bản này" }).click();
  await page.getByRole("cell", { name: "Đã duyệt", exact: true }).waitFor();
  assert.equal(documents[0].approved, true);

  await page.getByRole("link", { name: "Báo cáo thống kê", exact: true }).click();
  await page.getByText("150.000", { exact: false }).first().waitFor();
  await page.getByRole("columnheader", { name: "Doanh thu (vé và đồ ăn)", exact: true }).waitFor();
  await page.getByRole("cell", { name: "Phim #1", exact: true }).waitFor();
  const staleNotice = page.getByRole("status").filter({ hasText: "Dữ liệu đang chờ đồng bộ" });
  await staleNotice.waitFor();
  await page.getByText("Thời điểm cập nhật từng nguồn", { exact: true }).click();
  await page.getByText("Thanh toán: Đang xác minh đồng bộ", { exact: true }).waitFor();
  assert.equal(await page.locator("details li").count(), 5);
  reportStale = false;
  reportTitle = films[0].title;
  await page.getByRole("button", { name: "Xem báo cáo", exact: true }).click();
  await staleNotice.waitFor({ state: "hidden" });
  await page.getByRole("cell", { name: reportTitle, exact: true }).waitFor();
  assert.equal(await page.getByText("Thanh toán: Đang xác minh đồng bộ", { exact: true }).count(), 0);
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Xuất CSV" }).click();
  assert.match((await download).suggestedFilename(), /^bao-cao-.*\.csv$/);
  if (screenshotDir) await page.screenshot({ path: resolve(screenshotDir, "admin-reports-desktop.png"), fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Report must fit mobile viewport");
  if (screenshotDir) await page.screenshot({ path: resolve(screenshotDir, "admin-reports-mobile.png"), fullPage: true });
  await page.goto(`${baseURL}/admin/films`);
  await page.getByRole("heading", { name: "Quản lý phim", exact: true }).waitFor();
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Film table scrolls inside its panel on mobile");
  if (screenshotDir) await page.screenshot({ path: resolve(screenshotDir, "admin-films-mobile.png"), fullPage: true });

  for (const width of [320, 390, 768, 820, 1024, 1440]) {
    await page.setViewportSize({ width, height: width === 820 ? 1180 : width === 768 ? 1024 : 900 });
    for (const route of ["films", "rooms", "rooms/1/seats", "room-types", "showtimes", "prices", "employees", "roles", "documents", "reports"]) {
      await page.goto(`${baseURL}/admin/${route}`);
      await page.locator(".admin-content h1").waitFor();
      await page.evaluate(() => document.fonts.ready);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `Admin ${route} ${width} overflow`);
      if (screenshotDir) await page.screenshot({ path: resolve(screenshotDir, `admin-${route.replaceAll("/", "-")}-${width}.png`), fullPage: true });
    }
  }

  const roomCatalogRoute = (url) => /^\/api\/admin\/(catalog|rooms(?:\/\d+)?)$/.test(url.pathname);
  for (const roomTypeReferences of [
    {},
    { room_types: [], room_types_supported: false },
    { room_types: [], room_types_supported: true },
  ]) {
    const fixtureRooms = [{ id: 20, theater_id: 1, name: "Phòng cũ", capacity: 20, room_type: "4DX", status: "ACTIVE" }];
    const roomWrites = [];
    await page.route(roomCatalogRoute, async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path.endsWith("/catalog")) {
        return route.fulfill({ json: { ...roomTypeReferences, rooms: fixtureRooms, theaters: [{ id: 1, name: "CGV Kiểm thử" }] } });
      }
      if (request.method() === "GET") return route.fulfill({ json: { items: fixtureRooms, total: fixtureRooms.length } });
      const body = request.postDataJSON();
      roomWrites.push(body);
      const updated = request.method() === "PUT";
      const room = { ...body, id: updated ? 20 : 21 };
      if (updated) fixtureRooms[0] = room;
      else fixtureRooms.push(room);
      return route.fulfill({ status: updated ? 200 : 201, json: room });
    });

    await page.goto(`${baseURL}/admin/rooms`);
    await page.getByRole("button", { name: "Thêm phòng chiếu" }).click();
    await roomEditor.getByLabel("Rạp *", { exact: true }).selectOption("1");
    await roomEditor.getByLabel("Tên phòng *", { exact: true }).fill("Phòng thêm mới");
    if (roomTypeReferences.room_types_supported) {
      assert.equal(await roomTypeSelect.locator("option").count(), 1);
      await roomEditor.getByRole("button", { name: "Lưu thay đổi" }).click();
      assert.equal(await roomTypeSelect.evaluate((select) => select.validity.valueMissing), true);
      assert.deepEqual(roomWrites, []);
      await roomEditor.getByRole("button", { name: "Hủy", exact: true }).click();
    } else {
      const roomTypeInput = roomEditor.getByRole("textbox", { name: "Loại phòng", exact: true });
      assert.equal(await roomTypeInput.inputValue(), "2D");
      await roomEditor.getByRole("button", { name: "Lưu thay đổi" }).click();
      await page.getByRole("cell", { name: "Phòng thêm mới", exact: true }).waitFor();
      assert.deepEqual(roomWrites[0], { theater_id: 1, name: "Phòng thêm mới", capacity: 100, room_type: "2D", status: "ACTIVE" });

      const oldRoom = page.getByRole("row").filter({ has: page.getByRole("cell", { name: "Phòng cũ", exact: true }) });
      await oldRoom.getByRole("button", { name: "Sửa", exact: true }).click();
      assert.equal(await roomTypeInput.inputValue(), "4DX");
      await roomTypeInput.fill("Phòng đặc biệt");
      await roomEditor.getByRole("button", { name: "Lưu thay đổi" }).click();
      await oldRoom.getByRole("cell", { name: "Phòng đặc biệt", exact: true }).waitFor();
      assert.deepEqual(roomWrites[1], { theater_id: 1, name: "Phòng cũ", capacity: 20, room_type: "Phòng đặc biệt", status: "ACTIVE" });
    }
    await page.unroute(roomCatalogRoute);
  }

  role = "MANAGER";
  await page.goto(`${baseURL}/admin`);
  await page.getByRole("heading", { name: "Quản lý phim", exact: true }).waitFor();
  assert.equal(await page.getByRole("link", { name: "Nhân viên", exact: true }).count(), 0);
  await page.getByRole("link", { name: "Loại phòng chiếu", exact: true }).click();
  await page.getByRole("heading", { name: "Loại phòng chiếu", exact: true }).waitFor();
  await page.goto(`${baseURL}/admin/employees`);
  await page.getByRole("heading", { name: "Không đủ quyền", exact: true }).waitFor();
  role = "STAFF";
  await page.goto(`${baseURL}/admin/films`);
  await page.getByRole("heading", { name: "Quản lý phim", exact: true }).waitFor();
  assert.equal(await page.getByRole("link", { name: "Loại phòng chiếu", exact: true }).count(), 0);
  await page.goto(`${baseURL}/admin/room-types`);
  await page.getByRole("heading", { name: "Không đủ quyền", exact: true }).waitFor();
  role = "USER";
  await page.goto(`${baseURL}/admin`);
  await page.getByRole("heading", { name: "Không thể truy cập", exact: true }).waitFor();
  assert.deepEqual(errors, []);
  console.log("Admin browser workflows passed: films, room types, rooms, seats, schedule conflicts, sales and publication recovery, prices, employees, roles, knowledge approval, report CSV, mobile layout and access guards.");
} catch (error) {
  if (screenshotDir) await page.screenshot({ path: resolve(screenshotDir, "admin-failure.png"), fullPage: true });
  throw error;
} finally {
  await browser.close();
}
