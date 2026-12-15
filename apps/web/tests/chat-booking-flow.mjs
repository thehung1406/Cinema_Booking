import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const browser = await chromium.launch(process.env.BROWSER_EXECUTABLE ? { executablePath: process.env.BROWSER_EXECUTABLE } : {});
const base = process.env.UI_BASE_URL || 'http://127.0.0.1:5174';

async function run({ typed, lookupTool, food, retry, conflict, holdFailure, expires, releaseAction, reopen, reloadMenu, switchChat }) {
  const page = await browser.newPage({ viewport: { width: 375, height: 760 } });
  await page.addInitScript(() => localStorage.setItem('userInfo', JSON.stringify({ id: 7, access_token: 'mock-token', role: 'USER' })));
  const holdDuration = 600000;
  const now = Date.now();
  const expiry = new Date(now + holdDuration).toISOString();
  if (expires) await page.clock.install({ time: now });
  const conversation = '11111111-1111-4111-8111-111111111111';
  const other = '22222222-2222-4222-8222-222222222222';
  const show = { film_title: 'Phim test', theater_name: 'Rạp test', room_name: 'Phòng 1', show_date: '2030-12-01', start_time: '19:30:00' };
  const cards = [10, 11].map(id => ({ ...show, showtime_id: id, party_size: 2, available_seats: 10, min_ticket_price: '90000', minimum_total: '180000', url: `/seat-selection/${id}` }));
  const recommendations = lookupTool ? [20, 21, 22].map(id => ({
    ...cards[0], showtime_id: id, film_title: 'Phim cũ', url: `/seat-selection/${id}`,
  })) : cards;
  const sources = cards.map(card => ({ id: `showtime:${card.showtime_id}`, kind: 'live', title: `Suất ${card.showtime_id}`, url: card.url }));
  let held = [];
  const openedShowtimes = [];
  const holdGate = reopen ? Promise.withResolvers() : null;
  const menuGate = reloadMenu ? Promise.withResolvers() : null;
  const holds = [];
  const releases = [];
  const checkouts = [];
  let menuReads = 0;
  let inventoryReads = 0;
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/api/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname.slice(4);
    let body = [];
    let status = 200;
    if (switchChat && path === '/ai/conversations') body = [{ id: other, title: 'Hỏi phim khác' }];
    if (switchChat && path.startsWith('/ai/conversations/')) {
      const id = path.split('/').pop();
      body = { id, context: {}, messages: [{ id: 1, role: 'assistant',
        content: id === conversation ? 'Suất đặt ban đầu' : 'Hội thoại khác', metadata: {} }] };
    }
    if (path === '/ai/chat') {
      const message = request.postDataJSON().message;
      const response = { conversation_id: conversation, answer: 'Có suất phù hợp.', context: {}, cards: recommendations, showtime_options: true, as_of: new Date().toISOString() };
      if (message === 'Cho tôi xem vé vừa mua') {
        body = { ...response, answer: 'Vé đã được phát hành.', cards: [], booking: { booking_id: 77, film_title: 'Phim test', seat_count: 2, total_amount: '240000', ticket_url: '/payment-result?bookingId=77' } };
      } else if (message === 'Tìm suất không có kết quả') {
        body = { ...response, answer: 'Chưa có suất phù hợp.', cards: [], tool: lookupTool, showtime_options: !lookupTool };
      } else if (message === 'Tìm suất của Phim test') {
        body = { ...response, answer: 'Đã tìm được lịch chiếu của Phim test.', cards: [], tool: lookupTool, showtime_options: true, sources };
        if (lookupTool === 'react_lookup') {
          body.sources = [...sources, { id: 'price:1', kind: 'live', title: 'Ghế thường', url: '/seat-selection/10' }];
        }
        body.links = body.sources.map(({ title, url }) => ({ title, url }));
      } else body = response;
    }
    if (path.startsWith('/showtimes/')) openedShowtimes.push(path);
    if (path === '/showtimes/11') body = show;
    if (path === '/seats/showtime/11') {
      inventoryReads++;
      const seatIds = holdFailure === 'delayed' ? [4, 5, 7] : [4, 5];
      body = seatIds.map(id => ({
        seat_id: id, seat_name: `A${id + 1}`, price: 90000,
        status: held.includes(id) ? 'HOLD' : 'AVAILABLE', is_held_by_me: held.includes(id),
        hold_expired_at: held.includes(id) ? expiry : null, hold_token: '00000000-0000-0000-0000-000000000001',
      }));
    }
    if (path === '/food-items') {
      menuReads++;
      if (reloadMenu && menuReads === 2) {
        await menuGate.promise;
        status = 503;
      } else {
        body = [{ id: 3, name: 'Combo test', category: 'COMBO', price: menuReads > 1 ? '70000.00' : '60000.00' }];
      }
    }
    if (path === '/ai/booking/hold') {
      const payload = request.postDataJSON();
      holds.push({ payload, auth: request.headers().authorization });
      if (holdGate) await holdGate.promise;
      if (holdFailure === 'conflict') {
        status = 409;
        body = { detail: 'Ghế đang được giữ hoặc đã bán' };
      } else if (holdFailure === 'delayed') {
        status = 503;
        body = { detail: 'Chưa nhận được kết quả giữ ghế' };
      } else {
        held = payload.seat_ids;
        if (holdFailure === 'lost') {
          status = 503;
          body = { detail: 'Chưa nhận được kết quả giữ ghế' };
        } else {
          body = held.map(id => ({ seat_id: id, seat_name: `A${id + 1}`, status: 'HOLD', hold_expired_at: expiry , hold_token: '00000000-0000-0000-0000-000000000001'}));
        }
      }
    }
    if (path === '/ai/booking/release') {
      releases.push(request.postDataJSON());
      body = { released_seats: held.length, message: 'Đã hủy giữ ghế' };
      held = [];
    }
    if (path === '/ai/booking/checkout') {
      checkouts.push({ key: request.headers()['idempotency-key'], body: request.postDataJSON() });
      if (conflict) { status = 409; body = { detail: 'Reservation đã có đơn' }; }
      else if (retry && checkouts.length === 1) { status = 503; body = { detail: 'Chưa nhận được phản hồi.' }; }
      else { status = 201; body = { bookingId: 77, expiresAt: expiry }; }
    }
    if (path === '/bookings/77') body = { bookingId: 77, bookingStatus: 'PENDING', totalAmount: 240000, seats: [] };
    if (path === '/payment/status/77') body = { booking_id: 77, provider_status: 'PENDING', fulfillment_status: 'AWAITING_PAYMENT', can_retry: true };
    await route.fulfill({ status, json: body });
  });

  async function openChat() {
    await page.getByRole('button', { name: 'Hỏi trợ lý', exact: true }).click();
    return page.getByRole('dialog', { name: 'Trợ lý Cinema' });
  }
  async function ask(chat, message) {
    await chat.getByLabel('Câu hỏi cho trợ lý').fill(message);
    await chat.getByRole('button', { name: 'Gửi', exact: true }).click();
  }

  try {
    await page.goto(`${base}/about`);
    let chat = await openChat();
    await ask(chat, 'Đặt 2 vé');
    await chat.getByText('Có suất phù hợp.', { exact: true }).waitFor();
    await chat.getByRole('button', { name: 'Đặt trong chat' }).first().waitFor();
    assert.equal(holds.length, 0);
    await ask(chat, 'Ghế A5 A6');
    await chat.getByText('Hãy chọn một suất trước khi nhập tên ghế.').waitFor();
    assert.equal(holds.length, 0);
    const startedHold = reopen ? page.waitForRequest('**/api/ai/booking/hold') : null;
    if (typed) {
      await ask(chat, 'Tìm suất không có kết quả');
      await chat.getByText('Chưa có suất phù hợp.').waitFor();
      await ask(chat, 'Suất thứ hai');
      await chat.getByText('Không có suất tương ứng trong danh sách gần nhất.').waitFor();
      if (lookupTool) {
        await ask(chat, 'Tìm suất của Phim test');
        await chat.getByText('Đã tìm được lịch chiếu của Phim test.').waitFor();
        await ask(chat, 'Suất thứ ba');
        await chat.getByText('Không có suất tương ứng trong danh sách gần nhất.').waitFor();
        assert.deepEqual(openedShowtimes, []);
      } else {
        await ask(chat, 'Đặt hai vé phim test tối nay');
        await chat.getByText('Có suất phù hợp.', { exact: true }).nth(1).waitFor();
      }
      if (lookupTool) {
        await ask(chat, 'Suất thứ hai');
        await chat.getByRole('button', { name: /^Ghế A5,/ }).waitFor();
        assert.equal(holds.length, 0);
        await ask(chat, 'Ghế A5 A5');
        await chat.getByText('Hãy chọn tối đa 20 ghế và chỉ nhập mỗi ghế một lần.').waitFor();
        assert.equal(holds.length, 0);
        await ask(chat, 'Ghế A5 A7');
        await chat.getByText('Ghế A7 không có hoặc không còn trống.', { exact: false }).waitFor();
        assert.equal(holds.length, 0);
        await ask(chat, 'Ghế A5 A6');
      } else {
        await ask(chat, 'Suất thứ hai, ghế A5 A6');
      }
    }
    else {
      await chat.getByRole('button', { name: 'Đặt trong chat', exact: true }).nth(1).click();
      await chat.getByRole('button', { name: /^Ghế A5,/ }).click();
      await page.waitForFunction(() => {
        const seat = document.querySelector('.assistant-booking button[aria-pressed="true"]');
        return seat && getComputedStyle(seat).backgroundColor === 'rgb(217, 45, 58)';
      });
      assert.equal(await chat.getByRole('button', { name: /^Ghế A5,/ }).evaluate(el => getComputedStyle(el).backgroundColor), 'rgb(217, 45, 58)', 'Selected chat seat keeps its fill while hovered');
      await chat.getByRole('button', { name: /^Ghế A6,/ }).click();
      assert.equal(holds.length, 0);
      await chat.getByRole('button', { name: 'Giữ ghế', exact: true }).click();
    }

    if (startedHold) {
      await startedHold;
      await chat.getByRole('button', { name: 'Đóng trợ lý' }).click();
      const prematureInventory = page.waitForRequest('**/api/seats/showtime/11', { timeout: 750 });
      const queriedBeforeHoldFinished = prematureInventory.then(() => true, error => {
        if (error.name !== 'TimeoutError') throw error;
        return false;
      });
      chat = await openChat();
      assert.equal(await queriedBeforeHoldFinished, false, 'Reopened chat must wait for the in-flight hold before reading inventory');
      holdGate.resolve();
    }

    const booking = chat.getByRole('region', { name: 'Đặt vé trong chat' });
    const pay = booking.getByRole('button', { name: 'Thanh toán', exact: true });
    const chooseFood = booking.getByRole('button', { name: 'Chọn đồ ăn', exact: true });
    if (holdFailure === 'conflict') {
      await booking.getByRole('alert').filter({ hasText: 'Ghế đang được giữ hoặc đã bán' }).waitFor();
      await booking.getByRole('region', { name: 'Sơ đồ ghế có thể cuộn ngang' }).waitFor();
      assert.equal(holds.length, 1);
      assert.equal(inventoryReads, 2);
      assert.equal(await pay.count(), 0);
      return;
    }
    if (holdFailure === 'delayed') {
      const refreshSeats = booking.getByRole('button', { name: 'Cập nhật ghế', exact: true });
      await refreshSeats.waitFor({ timeout: 3000 });
      assert.equal(inventoryReads, 2, 'First refresh sees the original hold before it commits');
      assert.equal(await booking.getByRole('button', { name: 'Giữ ghế', exact: true }).count(), 0);
      await ask(chat, 'Ghế A8');
      assert.equal(holds.length, 1, 'A different hold is blocked until inventory has been checked again');
      held = [4, 5];
      await refreshSeats.click();
    }
    await pay.waitFor({ timeout: 7000 });
    await chooseFood.waitFor();
    await booking.getByText(/^Ghế đang giữ A5, A6/).waitFor();
    if (holdFailure === 'lost') assert.equal(await booking.getByRole('alert').count(), 0);
    assert.deepEqual(holds, [{ payload: { showtime_id: 11, seat_ids: [4, 5] }, auth: 'Bearer mock-token' }]);
    assert.deepEqual(openedShowtimes, Array(holdFailure === 'delayed' ? 3 : 2).fill('/showtimes/11'));
    assert.equal(menuReads, 0);
    assert.equal(checkouts.length, 0);

    if (switchChat) {
      const selectHistory = async title => {
        await chat.getByRole('button', { name: 'Lịch sử', exact: true }).click();
        await chat.getByRole('button', { name: title }).click();
      };
      await chat.getByRole('button', { name: 'Hội thoại mới' }).click();
      await booking.waitFor({ state: 'detached', timeout: 3000 });
      await selectHistory(/^Đặt 2 vé/);
      await booking.getByText(/^Ghế đang giữ A5, A6/).waitFor({ timeout: 3000 });
      await selectHistory(/^Hỏi phim khác/);
      await chat.getByText('Hội thoại khác', { exact: true }).waitFor();
      assert.equal(await booking.count(), 0);
      assert.equal(holds.length, 1, 'Switching conversations cannot repeat a hold');
      assert.deepEqual(releases, [], 'A new chat must not release held seats');
      assert.deepEqual(checkouts, []);
      assert.deepEqual(errors, []);
      return;
    }

    if (releaseAction) {
      await booking.getByRole('button', { name: releaseAction, exact: true }).click();
      if (releaseAction === 'Đổi ghế') await booking.getByRole('region', { name: 'Sơ đồ ghế có thể cuộn ngang' }).waitFor();
      else await booking.waitFor({ state: 'detached' });
      assert.deepEqual(releases, [{ showtime_id: 11, seat_ids: [4, 5], hold_expired_at: expiry , hold_token: '00000000-0000-0000-0000-000000000001'}]);
      assert.equal(holds.length, 1);
      return;
    }
    if (expires) {
      await page.clock.fastForward(holdDuration + 1000);
      await booking.getByText(/Ghế đã hết hạn/).waitFor();
      assert.equal(await pay.count(), 0);
      assert.equal(await chooseFood.count(), 0);
      held = [];
      await booking.getByRole('button', { name: 'Cập nhật ghế' }).click();
      await booking.getByRole('region', { name: 'Sơ đồ ghế có thể cuộn ngang' }).waitFor();
      assert.equal(holds.length, 1);
      return;
    }

    if (food) {
      await chooseFood.click();
      await booking.getByRole('button', { name: 'Thêm Combo test' }).click();
      assert.equal(menuReads, 1);
      assert.equal(checkouts.length, 0);
      const confirm = booking.getByRole('button', { name: 'Xác nhận đặt vé' });
      if (reloadMenu) {
        await booking.getByRole('button', { name: 'Quay lại', exact: true }).click();
        assert.equal(await pay.isEnabled(), true);
        const reload = page.waitForRequest('**/api/food-items');
        await chooseFood.click();
        await reload;
        assert.equal(await confirm.isDisabled(), true, 'An in-flight menu request invalidates the old quote');
        menuGate.resolve();
        await booking.getByText(/Chưa tải được thực đơn/).waitFor();
        assert.equal(await confirm.isDisabled(), true, 'A failed menu request keeps the quote unavailable');
        await booking.getByRole('button', { name: 'Tải lại thực đơn' }).click();
      }
      await confirm.click();
    } else {
      await pay.click();
    }
    if (conflict) {
      await chat.getByText('Reservation đã có đơn', { exact: true }).waitFor();
      await chat.getByRole('link', { name: 'Xem đơn của tôi' }).waitFor();
      await chat.getByRole('button', { name: 'Đóng bước đặt vé' }).click();
      assert.equal(await chat.getByRole('region', { name: 'Đặt vé trong chat' }).count(), 0);
      return;
    }
    if (retry) {
      await chat.getByRole('button', { name: 'Thử lại tạo đơn' }).waitFor();
      await page.reload();
      chat = await openChat();
      await chat.getByRole('button', { name: 'Thử lại tạo đơn' }).click();
    }
    await page.waitForURL('**/payment/77');
    assert.equal(checkouts.length, retry ? 2 : 1);
    assert.equal(holds.length, 1);
    assert.equal(menuReads, reloadMenu ? 3 : food ? 1 : 0);
    assert.ok(checkouts[0].key);
    assert.equal(checkouts[0].body.total_amount, reloadMenu ? '250000.00' : food ? '240000.00' : '180000.00');
    assert.deepEqual(checkouts[0].body.food_items, food ? [{ food_item_id: 3, quantity: 1 }] : []);
    if (retry) assert.deepEqual(checkouts[0], checkouts[1]);
    await page.goto(`${base}/about`);
    chat = await openChat();
    await ask(chat, 'Cho tôi xem vé vừa mua');
    assert.equal(await chat.getByRole('link', { name: 'Xem vé' }).getAttribute('href'), '/payment-result?bookingId=77');
    assert.deepEqual(errors, []);
  } finally {
    holdGate?.resolve();
    menuGate?.resolve();
    await page.close();
  }
}

try {
  await run({ typed: true, switchChat: true });
  await run({ typed: true, food: true, retry: true });
  await run({ typed: true, lookupTool: 'get_showtimes', food: false });
  await run({ typed: true, lookupTool: 'react_lookup', food: false });
  await run({ typed: false, food: false, retry: false });
  await run({ typed: false, food: false, conflict: true });
  await run({ typed: true, holdFailure: 'conflict' });
  await run({ typed: true, reopen: true });
  await run({ typed: true, reopen: true, holdFailure: 'conflict' });
  await run({ typed: true, reopen: true, holdFailure: 'delayed' });
  await run({ typed: true, holdFailure: 'lost' });
  await run({ typed: true, holdFailure: 'delayed' });
  await run({ typed: true, food: true, reloadMenu: true });
  await run({ typed: true, releaseAction: 'Đổi ghế' });
  await run({ typed: true, releaseAction: 'Hủy giữ ghế' });
  await run({ typed: true, expires: true });
  console.log('Chat booking passed: typed and manual hold, late hold recovery, stale and expired seats, release, fresh menu checkout, ticket-only checkout, idempotent retry, and issued tickets.');
} finally {
  await browser.close();
}
