// Isolated API fixtures: clock selection must only open the existing seat picker.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const browser = await chromium.launch({ headless: true,
  ...(process.env.BROWSER_EXECUTABLE ? { executablePath: process.env.BROWSER_EXECUTABLE } : {}) });
const base = process.env.UI_BASE_URL || 'http://127.0.0.1:5173';

try {
  for (const scenario of ['schedule', 'recommendation', 'ambiguous', 'stale', 'question', 'clarification', 'seat-map', 'seat-button', 'choose-show']) {
    const page = await browser.newPage();
    const errors = [], opened = [], writes = [];
    let chats = 0;
    page.on('pageerror', error => errors.push(error.message));
    await page.addInitScript(() => localStorage.setItem('userInfo', JSON.stringify({ id: 7, access_token: 'fixture-token', role: 'USER' })));
    const show = { film_title: 'Dune: Phần 2', theater_name: 'CGV Landmark 81', room_name: 'IMAX',
      show_date: '2030-12-01', start_time: '10:00:00' };
    const sources = [80, 83].map((id, index) => ({ id: `showtime:${id}`, kind: 'live',
      title: `Suất ${index ? '14:00' : '10:00'}`, url: `/seat-selection/${id}` }));
    if (scenario === 'ambiguous') sources.push({ id: 'showtime:85', kind: 'live', title: 'Suất 10:00', url: '/seat-selection/85' });
    await page.route('**/api/**', async route => {
      const request = route.request(), path = new URL(request.url()).pathname.slice(4);
      let body = [];
      if (path === '/ai/chat') {
        chats++;
        body = { conversation_id: '11111111-1111-4111-8111-111111111111', context: { party_size: 1 },
          answer: 'Lịch chiếu đã tra.', status: 'ok', tool: 'get_showtimes', sources, showtime_options: true };
        if (scenario === 'recommendation') body = { ...body, tool: null, sources: [], cards: [
          { ...show, showtime_id: 80, party_size: 1, available_seats: 5, min_ticket_price: '90000', minimum_total: '90000', url: '/seat-selection/80' }] };
        if (scenario === 'seat-map' || scenario === 'seat-button') {
          body = { ...body, context: { showtime_id: 80, party_size: 2 }, showtime_options: false, cards: [],
            tool: 'get_seat_availability', answer: 'Còn 40 ghế trống.',
            sources: [{ id: 'seats:80', kind: 'live', title: 'Ghế trống', url: '/seat-selection/80' }],
            links: [{ title: 'Ghế trống', url: '/seat-selection/80' }] };
        }
        if (request.postDataJSON().message === 'Đổi ngày tra cứu') body = { ...body, sources: [], cards: [], answer: 'Chưa có suất.', showtime_options: true };
        if (scenario === 'clarification' && chats === 2) {
          body = { conversation_id: '11111111-1111-4111-8111-111111111111', context: {},
            answer: 'Bạn muốn tra suất nào?', status: 'needs_clarification', missing_fields: ['showtime_id'] };
        }
        if (scenario === 'clarification' && chats === 3) {
          body = { conversation_id: '11111111-1111-4111-8111-111111111111', context: { showtime_id: 80 },
            answer: 'Giá vé suất 10:00 là 90.000 VND.', status: 'ok', tool: 'get_ticket_prices' };
        }
      }
      if (path.startsWith('/showtimes/')) { opened.push(path); body = show; }
      if (path.startsWith('/seats/showtime/')) body = [{ seat_id: 4, seat_name: 'A5', price: 90000, status: 'AVAILABLE' }];
      if (path.startsWith('/ai/booking/')) writes.push(path);
      await route.fulfill({ json: body });
    });
    await page.goto(`${base}/about`);
    await page.getByRole('button', { name: 'Hỏi trợ lý', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Trợ lý Cinema' });
    async function ask(message) {
      await dialog.getByLabel('Câu hỏi cho trợ lý').fill(message);
      await dialog.getByRole('button', { name: 'Gửi', exact: true }).click();
    }
    if (scenario === 'seat-map' || scenario === 'seat-button' || scenario === 'choose-show') {
      if (scenario === 'choose-show') {
        await ask('Lịch chiếu Dune');
        await dialog.getByText('Lịch chiếu đã tra.', { exact: true }).waitFor();
        await ask('Xem sơ đồ ghế');
        await dialog.getByText(/Bạn muốn xem sơ đồ ghế của suất nào/).waitFor();
        assert.deepEqual(opened, []);
        await ask('Suất thứ hai');
      } else {
        await ask('Suất này còn bao nhiêu ghế?');
        const button = dialog.getByRole('button', { name: 'Xem sơ đồ ghế', exact: true });
        await button.waitFor();
        assert.deepEqual(opened, [], 'Just asking for the count does not start booking');
        if (scenario === 'seat-button') await button.click();
        else await ask('đưa tôi danh sách ghế để tôi chonk');
      }
      const seat = dialog.getByRole('button', { name: /^Ghế A5,/ });
      await seat.waitFor();
      await dialog.getByText(/Còn 1 ghế trống · Đã chọn 0 ghế/).waitFor();
      await seat.click();
      assert.equal(await seat.getAttribute('aria-pressed'), 'true');
      assert.deepEqual(opened, [scenario === 'choose-show' ? '/showtimes/83' : '/showtimes/80']);
      assert.equal(chats, 1, 'A seat map request does not need another model call');
      if (scenario === 'seat-map') {
        await dialog.getByRole('button', { name: 'Hội thoại mới' }).click();
        await dialog.getByText('Trợ lý điện ảnh của bạn').waitFor();
        assert.equal(await dialog.getByRole('region', { name: 'Đặt vé trong chat' }).count(), 0,
          'New conversation must not inherit the seat picker');
        await ask('Ghế A5');
        await dialog.getByText('Hãy chọn một suất trước khi nhập tên ghế.').waitFor({ timeout: 3000 });
        await page.reload();
        await page.getByRole('button', { name: 'Hỏi trợ lý', exact: true }).click();
        await dialog.getByText('Trợ lý điện ảnh của bạn').waitFor();
        assert.equal(await dialog.getByRole('region', { name: 'Đặt vé trong chat' }).count(), 0,
          'A reload after starting a new chat must not restore the old picker');
      }
      assert.deepEqual(writes, [], 'Opening the map and selecting a seat do not create a hold');
      assert.deepEqual(errors, []);
      await page.close();
      console.log(`PASS ${scenario}`);
      continue;
    }
    await ask('Lịch chiếu Dune');
    await dialog.getByText('Lịch chiếu đã tra.', { exact: true }).waitFor();
    if (scenario === 'stale') {
      await ask('Đổi ngày tra cứu');
      await dialog.getByText('Chưa có suất.', { exact: true }).waitFor();
    }
    if (scenario === 'clarification') {
      await ask('Giá vé phim mới');
      await dialog.getByText('Bạn muốn tra suất nào?', { exact: true }).waitFor();
      await ask('suất 10h');
      await dialog.getByText('Giá vé suất 10:00 là 90.000 VND.', { exact: true }).waitFor();
      assert.equal(chats, 3);
      assert.equal(opened.length, 0);
      assert.deepEqual(writes, []);
      assert.deepEqual(errors, []);
      await page.close();
      console.log(`PASS ${scenario}`);
      continue;
    }
    await ask(scenario === 'question' ? 'Giá vé suất 10 giờ' : 'tôi muốn xem suất 10 giờ');
    if (['ambiguous', 'stale'].includes(scenario)) {
      await dialog.getByRole('alert').filter({ hasText: 'chưa xác định được một suất duy nhất' }).waitFor();
      assert.equal(opened.length, 0);
    } else if (scenario === 'question') {
      await dialog.getByText('Lịch chiếu đã tra.', { exact: true }).nth(1).waitFor();
      assert.equal(chats, 2);
      assert.equal(opened.length, 0);
    } else {
      await dialog.getByRole('button', { name: /^Ghế A5,/ }).waitFor();
      await dialog.getByText('Đã chọn suất 10:00. Bạn chọn ghế bên dưới nhé.', { exact: true }).waitFor();
      assert.deepEqual(opened, ['/showtimes/80']);
      assert.equal(chats, 1, 'Choosing a known clock must not call the planner again');
      await ask('Chọn suất 14:00');
      await dialog.getByRole('alert').filter({ hasText: scenario === 'recommendation'
        ? 'chưa xác định được một suất duy nhất' : 'Hãy đóng bước đặt vé' }).waitFor();
      assert.deepEqual(opened, ['/showtimes/80']);
    }
    assert.deepEqual(writes, [], 'Selecting a clock must not hold seats or create an order');
    assert.deepEqual(errors, []);
    await page.close();
    console.log(`PASS ${scenario}`);
  }
} finally {
  await browser.close();
}
