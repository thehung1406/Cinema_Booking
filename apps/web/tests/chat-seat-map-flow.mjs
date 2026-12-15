// Exercise both seat views with the same owner inventory; no real bookings.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const browser = await chromium.launch({ headless: true,
  ...(process.env.BROWSER_EXECUTABLE ? { executablePath: process.env.BROWSER_EXECUTABLE } : {}) });
const base = process.env.UI_BASE_URL || 'http://127.0.0.1:5173';
const inventory = [
  { seat_id: 10, seat_name: 'A10', seat_type: 'standard', price: 90000, status: 'AVAILABLE' },
  { seat_id: 2, seat_name: 'A02', seat_type: 'vip', price: 120000, status: 'AVAILABLE' },
  { seat_id: 1, seat_name: 'A01', seat_type: 'standard', price: 90000, status: 'AVAILABLE' },
  { seat_id: 5, seat_name: 'B02', seat_type: 'couple', price: 160000, status: 'BOOKED' },
  { seat_id: 4, seat_name: 'B01', seat_type: 'couple', price: 160000, status: 'HOLD' },
  { seat_id: 7, seat_name: 'AA01', seat_type: 'standard', price: 90000, status: 'UNAVAILABLE' },
  ...Array.from({ length: 10 }, (_, index) => ({ seat_id: 100 + index,
    seat_name: `C${String(10 - index).padStart(2, '0')}`, seat_type: 'standard', price: 90000, status: 'AVAILABLE' })),
];

try {
  for (const width of [375, 1280]) {
    const layouts = [];
    for (const mode of ['page', 'chat']) {
      const page = await browser.newPage({ viewport: { width, height: 900 } });
      const writes = [], errors = [];
      page.on('pageerror', error => errors.push(error.message));
      await page.addInitScript(() => localStorage.setItem('userInfo', JSON.stringify({ id: 7, access_token: 'fixture-token', role: 'USER' })));
      await page.route('**/api/**', async route => {
        const request = route.request(), path = new URL(request.url()).pathname.slice(4);
        let body = [];
        if (path === '/showtimes/80') body = { film_title: 'Dune: Phần 2', theater_name: 'CGV Landmark 81', room_name: 'IMAX', show_date: '2030-12-01', start_time: '10:00:00' };
        if (path === '/seats/showtime/80') body = inventory;
        if (path === '/ai/chat') body = { conversation_id: '11111111-1111-4111-8111-111111111111', context: {}, status: 'ok',
          answer: 'Có suất lúc 10:00.\n' + 'Chi tiết suất chiếu.\n'.repeat(45), tool: 'get_showtimes',
          sources: [{ id: 'showtime:80', title: 'Suất 10:00', kind: 'live', url: '/seat-selection/80' }] };
        if (request.method() === 'POST' && (path.includes('/booking/') || path.startsWith('/seats/'))) {
          writes.push({ path, payload: request.postDataJSON() });
          body = [{ seat_id: 1, seat_name: 'A01', status: 'HOLD', hold_expired_at: new Date(Date.now() + 600000).toISOString() , hold_token: '00000000-0000-0000-0000-000000000001'}];
        }
        await route.fulfill({ json: body });
      });
      await page.goto(`${base}/${mode === 'page' ? 'seat-selection/80' : 'about'}`);
      await page.addStyleTag({ content: '.seat { transition: none !important; }' });
      let view = page.locator('main');
      if (mode === 'chat') {
        await page.getByRole('button', { name: 'Hỏi trợ lý', exact: true }).click();
        view = page.getByRole('dialog', { name: 'Trợ lý Cinema' });
        for (const message of ['Lịch chiếu Dune', 'tôi muốn xem suất 10 giờ']) {
          await view.getByLabel('Câu hỏi cho trợ lý').fill(message);
          await view.getByRole('button', { name: 'Gửi', exact: true }).click();
          if (message.startsWith('Lịch')) await view.getByText(/^Có suất lúc 10:00/).waitFor();
        }
      }
      await view.getByRole('button', { name: /^Ghế A01,/ }).waitFor();
      await view.getByText('Màn hình', { exact: true }).waitFor({ timeout: 3000 });
      const region = view.getByRole('region', { name: 'Sơ đồ ghế có thể cuộn ngang' });
      await region.waitFor();
      if (mode === 'chat') {
        assert.equal(await view.evaluate(dialog => dialog.scrollTop), 0,
          'Opening the seat map in a long chat must not scroll the dialog itself');
        const frame = await view.boundingBox();
        const header = await view.getByRole('button', { name: 'Hội thoại mới' }).boundingBox();
        const footer = await view.locator('footer').boundingBox();
        assert.ok(header.y >= frame.y && Math.abs(footer.y + footer.height - frame.y - frame.height) < 2,
          'Chat actions remain visible and the composer stays at the bottom');
        const viewport = await view.getByRole('log').boundingBox();
        const map = await region.boundingBox();
        assert.ok(map.y >= viewport.y && map.y + 44 <= viewport.y + viewport.height,
          'The first row of seats is in view once inventory loads');
      }
      const layout = await region.getByRole('button').evaluateAll(buttons => buttons.map(button => {
        const rect = button.getBoundingClientRect();
        return { name: button.textContent, y: rect.y, width: rect.width, height: rect.height };
      }));
      assert.deepEqual(layout.map(seat => seat.name), ['A01', 'A02', 'A10', 'AA01', 'B01', 'B02',
        'C01', 'C02', 'C03', 'C04', 'C05', 'C06', 'C07', 'C08', 'C09', 'C10']);
      assert.equal(layout[0].y, layout[1].y);
      assert.equal(layout[1].y, layout[2].y);
      assert.notEqual(layout[0].y, layout[3].y);
      assert.notEqual(layout[3].y, layout[4].y);
      assert.ok(layout.every(seat => seat.width >= 44 && seat.height >= 44));
      assert.ok(layout.slice(6).every(seat => seat.y === layout[6].y), 'A long row never wraps into another row');
      if (width === 375) {
        const overflow = await region.evaluate(element => ({ viewport: element.clientWidth, content: element.scrollWidth }));
        assert.ok(overflow.content > overflow.viewport && overflow.viewport <= width, 'Only the seat diagram scrolls horizontally');
      }
      layouts.push(layout.map(({ name, width, height }) => ({ name, width, height })));
      for (const name of ['AA01', 'B01', 'B02']) assert.ok(await view.getByRole('button', { name: new RegExp(`^Ghế ${name},`) }).isDisabled());
      for (const label of ['Trống / Thường', 'Trống / VIP', 'Trống / Đôi', 'Đang chọn', 'Đang giữ', 'Đã đặt']) {
        assert.equal(await view.getByText(label, { exact: true }).count(), 1);
      }
      assert.equal(writes.length, 0);
      const seat = view.getByRole('button', { name: /^Ghế A01,/ });
      await seat.click();
      await page.waitForFunction(() => [...document.querySelectorAll('button')].some(button =>
        button.getAttribute('aria-label')?.startsWith('Ghế A01,') && button.getAttribute('aria-pressed') === 'true'));
      assert.equal(await seat.getAttribute('aria-pressed'), 'true');
      const selectedColor = await seat.evaluate(button => getComputedStyle(button).backgroundColor);
      await seat.hover();
      assert.equal(await seat.evaluate(button => getComputedStyle(button).backgroundColor), selectedColor);
      await region.locator('..').screenshot({ path: resolve(`../../tmp/seat-map-${mode}-${width}.png`) });
      if (mode === 'chat') {
        assert.equal(writes.length, 0, 'Chat selection alone must not hold a seat');
        const holdResponse = page.waitForResponse(response => response.url().endsWith('/ai/booking/hold'));
        await view.getByRole('button', { name: 'Giữ ghế', exact: true }).click();
        await holdResponse;
        assert.deepEqual(writes[0], { path: '/ai/booking/hold', payload: { showtime_id: 80, seat_ids: [1] } });
      } else {
        assert.equal(writes[0].path, '/seats/hold', 'The page retains its existing hold-on-click flow');
      }
      assert.deepEqual(errors, []);
      await page.close();
      console.log(`PASS ${mode} ${width}px`);
    }
    assert.deepEqual(layouts[0], layouts[1], 'Both views must use the same seat shape and ordering');
  }
} finally {
  await browser.close();
}
