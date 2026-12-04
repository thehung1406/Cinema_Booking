import assert from 'node:assert/strict';
import { chromium } from 'playwright';
const browser = await chromium.launch({ headless: true, ...(process.env.BROWSER_EXECUTABLE ? { executablePath: process.env.BROWSER_EXECUTABLE } : {}) });
try {
  const page = await browser.newPage();
  await page.addInitScript(() => {
    localStorage.setItem('userInfo', JSON.stringify({ id: 7, access_token: 'test', role: 'USER' }));
    history.replaceState({ usr: { selectedSeatIds: [1], holdToken: '00000000-0000-0000-0000-000000000001' }, idx: 0, key: 'test' }, '');
  });
  let checkouts = 0;
  await page.route('**/*', async route => {
    if (!['fetch', 'xhr'].includes(route.request().resourceType())) return route.continue();
    const path = new URL(route.request().url()).pathname;
    let body = [];
    if (path.includes('/seats/showtime/')) body = [{ seat_id: 1, seat_name: 'A1', seat_type: 'Standard',
      price: 75000, status: 'HOLD', is_held_by_me: true,
      hold_token: '00000000-0000-0000-0000-000000000002', hold_expired_at: new Date(Date.now()+600000).toISOString() }];
    if (path.endsWith('/bookings')) checkouts++;
    return route.fulfill({ json: body });
  });
  await page.goto(`${process.env.UI_BASE_URL || 'http://127.0.0.1:5175'}/food-selection/1`);
  const checkout = page.getByRole('button', { name: 'Bỏ qua, chỉ mua vé', exact: true });
  await checkout.waitFor();
  assert.equal(await checkout.isDisabled(), true, 'A stale tab must not adopt a replacement hold token');
  assert.equal(checkouts, 0);
  console.log('Stale checkout tab rejected replacement hold token.');
} finally { await browser.close(); }
