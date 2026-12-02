// Isolated fixtures: no account is created on a real backend.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { chromium } from 'playwright';

const browser = await chromium.launch({ headless: true, ...(process.env.BROWSER_EXECUTABLE ? { executablePath: process.env.BROWSER_EXECUTABLE } : {}) });
const base = process.env.UI_BASE_URL || 'http://127.0.0.1:5173';
const shots = process.env.UI_SCREENSHOT_DIR;
if (shots) await mkdir(shots, { recursive: true });
const page = await browser.newPage();
const errors = [], registrations = [], logins = [];
const wrongPassword = 'wrong-password';
const invalidCredentials = 'Invalid username or password';
let loginRefreshes = 0;
let reject = true;
page.on('pageerror', e => errors.push(e.message));
await page.route('**/*', async route => {
  const request = route.request();
  if (!['fetch', 'xhr'].includes(request.resourceType())) return route.continue();
  const path = new URL(request.url()).pathname.replace(/^\/api/, '');
  if (path === '/auth/register') {
    registrations.push(request.postDataJSON());
    return route.fulfill({ status: reject ? 503 : 201, json: reject ? { detail: 'Chưa kết nối được. Vui lòng thử lại.' } : { id: 7, username: 'auth-test', role: 'CUSTOMER' } });
  }
  if (path === '/auth/login') {
    const form = new URLSearchParams(request.postData());
    logins.push(form);
    if (form.get('password') === wrongPassword) {
      return route.fulfill({ status: 401, json: { detail: invalidCredentials } });
    }
    return route.fulfill({ json: { access_token: 'fixture-only' } });
  }
  if (path === '/auth/refresh') {
    loginRefreshes += 1;
    return route.fulfill({ status: 401, json: { detail: 'No refresh cookie' } });
  }
  if (path === '/auth/me') return route.fulfill({ json: { id: 7, username: 'auth-test', role: 'CUSTOMER' } });
  return route.fulfill({ json: [] });
});
async function signup() {
  await page.goto(base + '/login');
  await page.getByRole('button', { name: 'Đăng ký tài khoản', exact: true }).click();
  await page.getByRole('heading', { name: 'Tạo tài khoản', exact: true }).waitFor();
}
async function fill(password, email = 'auth-test@example.com') {
  await page.getByLabel('Tên đăng nhập', { exact: true }).fill('auth-test');
  await page.getByLabel('Họ và tên', { exact: true }).fill('Người kiểm thử');
  await page.getByLabel('Email', { exact: true }).fill(email);
  await page.getByLabel('Mật khẩu', { exact: true }).fill(password);
  await page.getByLabel('Xác nhận mật khẩu', { exact: true }).fill(password);
}

async function checkInvalidLogin() {
  await page.goto(base + '/login');
  const username = page.getByLabel('Tên đăng nhập', { exact: true });
  const password = page.getByLabel('Mật khẩu', { exact: true });
  await username.fill('auth-test');
  await password.fill(wrongPassword);
  const documentStart = await page.evaluate(() => performance.timeOrigin);

  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
  await page.getByRole('alert').filter({ hasText: invalidCredentials }).waitFor();
  assert.equal(page.url(), base + '/login');
  assert.equal(await page.evaluate(() => performance.timeOrigin), documentStart, 'Login kept the same document');
  assert.equal(await username.inputValue(), 'auth-test');
  assert.equal(await password.inputValue(), wrongPassword);
  assert.equal(logins.length, 1);
  assert.equal(loginRefreshes, 0);
}

async function checkConcurrentPaymentRefresh() {
  const paymentPage = await browser.newPage();
  paymentPage.on('pageerror', e => errors.push(e.message));
  const token = (jti) => `header.${Buffer.from(JSON.stringify({ sid: 'payment-session', sub: '7', jti })).toString('base64url')}.signature`;
  const expiredToken = token('expired');
  const freshToken = token('refreshed');
  await paymentPage.addInitScript(access_token => {
    localStorage.setItem('userInfo', JSON.stringify({ id: 7, username: 'auth-test', role: 'CUSTOMER', access_token }));
  }, expiredToken);
  await paymentPage.context().addCookies([{
    name: 'refresh_token', value: 'payment-fixture', domain: new URL(base).hostname, path: '/api/auth',
    httpOnly: true, sameSite: 'Lax',
  }]);

  const responses = new Map([
    ['/bookings/77', { id: 77, filmTitle: 'Phim kiểm thử', seats: [{ seat_id: 1, seat_name: 'A1' }], foodItems: [], totalAmount: 75000, bookingStatus: 'PENDING' }],
    ['/payment/status/77', { booking_id: 77, provider_status: 'PENDING', fulfillment_status: 'AWAITING_PAYMENT', can_retry: true }],
  ]);
  const authorization = new Map([...responses.keys()].map(path => [path, []]));
  const refreshRequests = [];
  await paymentPage.route('**/*', async route => {
    const request = route.request();
    if (!['fetch', 'xhr'].includes(request.resourceType())) return route.continue();
    const path = new URL(request.url()).pathname.replace(/^\/api/, '');
    if (path === '/auth/refresh') {
      const headers = await request.allHeaders();
      refreshRequests.push({ method: request.method(), cookie: headers.cookie, authorization: headers.authorization });
      await unauthorizedResponses;
      return route.fulfill({ json: { access_token: freshToken, token_type: 'bearer' } });
    }
    if (responses.has(path)) {
      const bearer = request.headers().authorization;
      authorization.get(path).push(bearer);
      if (bearer !== `Bearer ${freshToken}`) {
        return route.fulfill({ status: 401, json: { detail: 'Expired access token' } });
      }
      return route.fulfill({ json: responses.get(path) });
    }
    return route.fulfill({ json: [] });
  });

  const unauthorizedResponses = Promise.all([...responses.keys()].map(path =>
    paymentPage.waitForResponse(response =>
      response.status() === 401 && new URL(response.url()).pathname === '/api' + path
    )
  ));
  await Promise.all([paymentPage.goto(base + '/payment/77'), unauthorizedResponses]);
  await paymentPage.getByRole('heading', { name: 'Hoàn tất đơn vé', exact: true }).waitFor();
  assert.equal(paymentPage.url(), base + '/payment/77');
  assert.deepEqual(refreshRequests, [{ method: 'POST', cookie: 'refresh_token=payment-fixture', authorization: undefined }]);
  for (const [path, attempts] of authorization) {
    assert.deepEqual(attempts, [`Bearer ${expiredToken}`, `Bearer ${freshToken}`], path);
  }
  assert.equal(await paymentPage.evaluate(() => JSON.parse(localStorage.getItem('userInfo')).access_token), freshToken);
  await paymentPage.close();
}

async function checkProfileAndPasswordChange() {
  const accountPage = await browser.newPage();
  accountPage.on('pageerror', e => errors.push(e.message));
  const jwtToken = (sid, sub, jti) =>
    `header.${Buffer.from(JSON.stringify({ sid, sub, jti })).toString('base64url')}.signature`;
  const initialToken = jwtToken('sess-a', '7', '1');
  const freshToken = jwtToken('sess-a2', '7', '2');
  const accountBToken = jwtToken('sess-b', '8', '1');
  await accountPage.addInitScript(access_token => {
    if (!localStorage.getItem('userInfo')) {
      localStorage.setItem('userInfo', JSON.stringify({
        id: 7, username: 'auth-test', full_name: 'Người kiểm thử',
        email: 'auth-test@example.com', phone: '0900000000', role: 'USER', access_token,
      }));
    }
  }, initialToken);

  const passwordCalls = [];
  let accountRefreshes = 0;
  let holdPasswordResponse = null;
  await accountPage.route('**/*', async route => {
    const request = route.request();
    if (!['fetch', 'xhr'].includes(request.resourceType())) return route.continue();
    const path = new URL(request.url()).pathname.replace(/^\/api/, '');
    if (path === '/bookings') return route.fulfill({ json: [] });
    if (path === '/auth/refresh') {
      accountRefreshes += 1;
      return route.fulfill({ status: 401, json: { detail: 'No refresh cookie' } });
    }
    if (path === '/user/password') {
      assert.equal(request.method(), 'PUT');
      const payload = request.postDataJSON();
      passwordCalls.push(payload);
      if (holdPasswordResponse) await holdPasswordResponse;
      if (payload.current_password !== 'Strong-test-password') {
        return route.fulfill({ status: 400, json: { detail: 'Mật khẩu hiện tại không chính xác' } });
      }
      return route.fulfill({ json: { access_token: freshToken, token_type: 'bearer', message: 'Đổi mật khẩu thành công' } });
    }
    return route.fulfill({ json: [] });
  });

  await accountPage.goto(base + '/user-info');
  await accountPage.getByRole('heading', { name: 'Thông tin & đơn vé', exact: true }).waitFor();
  await accountPage.getByRole('button', { name: 'Đổi mật khẩu', exact: true }).click();
  await accountPage.locator('form').last().evaluate(form => { form.noValidate = true; });

  await accountPage.getByLabel('Mật khẩu hiện tại', { exact: true }).fill('Strong-test-password');
  await accountPage.getByLabel('Mật khẩu mới', { exact: true }).fill('New-password-1');
  await accountPage.getByLabel('Xác nhận mật khẩu mới', { exact: true }).fill('Mismatch-1');
  await accountPage.getByRole('button', { name: 'Lưu mật khẩu', exact: true }).click();
  await accountPage.getByRole('alert').filter({ hasText: 'Mật khẩu xác nhận không khớp' }).waitFor();
  assert.equal(passwordCalls.length, 0);

  await accountPage.getByLabel('Mật khẩu mới', { exact: true }).fill('1234567');
  await accountPage.getByLabel('Xác nhận mật khẩu mới', { exact: true }).fill('1234567');
  await accountPage.getByRole('button', { name: 'Lưu mật khẩu', exact: true }).click();
  await accountPage.getByRole('alert').filter({ hasText: 'Mật khẩu phải có ít nhất 8 ký tự' }).waitFor();
  assert.equal(passwordCalls.length, 0);

  await accountPage.getByLabel('Mật khẩu mới', { exact: true }).fill('ắ'.repeat(25));
  await accountPage.getByLabel('Xác nhận mật khẩu mới', { exact: true }).fill('ắ'.repeat(25));
  await accountPage.getByRole('button', { name: 'Lưu mật khẩu', exact: true }).click();
  await accountPage.getByRole('alert').filter({ hasText: 'Mật khẩu không được vượt quá 72 byte UTF-8' }).waitFor();
  assert.equal(passwordCalls.length, 0);

  await accountPage.getByLabel('Mật khẩu hiện tại', { exact: true }).fill('wrong-password');
  await accountPage.getByLabel('Mật khẩu mới', { exact: true }).fill('New-password-123');
  await accountPage.getByLabel('Xác nhận mật khẩu mới', { exact: true }).fill('New-password-123');
  await accountPage.getByRole('button', { name: 'Lưu mật khẩu', exact: true }).click();
  await accountPage.getByRole('alert').filter({ hasText: 'Mật khẩu hiện tại không chính xác' }).waitFor();
  assert.equal(accountPage.url(), base + '/user-info');
  assert.equal(accountRefreshes, 0);
  assert.equal(await accountPage.evaluate(() => JSON.parse(localStorage.getItem('userInfo')).access_token), initialToken);

  await accountPage.getByLabel('Mật khẩu hiện tại', { exact: true }).fill('Strong-test-password');
  await accountPage.getByRole('button', { name: 'Lưu mật khẩu', exact: true }).click();
  await accountPage.getByRole('status').filter({ hasText: 'Đổi mật khẩu thành công' }).waitFor();
  assert.equal(passwordCalls.length, 2);
  assert.equal(await accountPage.evaluate(() => JSON.parse(localStorage.getItem('userInfo')).access_token), freshToken);
  await accountPage.getByRole('button', { name: 'Đổi mật khẩu', exact: true }).waitFor();

  // Cross-tab account switch mid-flight must never overwrite Account B's session with Account A's token.
  await accountPage.getByRole('button', { name: 'Đổi mật khẩu', exact: true }).click();
  await accountPage.getByLabel('Mật khẩu hiện tại', { exact: true }).fill('Strong-test-password');
  await accountPage.getByLabel('Mật khẩu mới', { exact: true }).fill('New-password-123');
  await accountPage.getByLabel('Xác nhận mật khẩu mới', { exact: true }).fill('New-password-123');
  let releasePassword;
  holdPasswordResponse = new Promise(resolve => { releasePassword = resolve; });
  const pendingInFlight = accountPage.waitForRequest(req => req.url().includes('/user/password'));
  await accountPage.getByRole('button', { name: 'Lưu mật khẩu', exact: true }).click();
  await pendingInFlight;
  await accountPage.evaluate(tokenB => {
    localStorage.setItem('userInfo', JSON.stringify({
      id: 8, username: 'account-b', full_name: 'Tài khoản B',
      email: 'b@example.com', role: 'USER', access_token: tokenB,
    }));
  }, accountBToken);
  releasePassword();
  await accountPage.getByRole('alert').filter({ hasText: 'Phiên đăng nhập đã thay đổi' }).waitFor();
  const storedAfterRace = await accountPage.evaluate(() => JSON.parse(localStorage.getItem('userInfo')));
  assert.equal(storedAfterRace.id, 8);
  assert.equal(storedAfterRace.access_token, accountBToken);
  await accountPage.close();
}

try {
  await checkInvalidLogin();
  await signup();
  assert.equal(await page.getByLabel('Mật khẩu', { exact: true }).getAttribute('minlength'), '8');
  await fill('12345678', 'invalid-email');
  assert.equal(await page.getByLabel('Email', { exact: true }).evaluate(input => input.validity.typeMismatch), true);
  await page.getByRole('button', { name: 'Tạo tài khoản', exact: true }).click();
  assert.equal(registrations.length, 0, 'Native email validation blocks malformed addresses');
  await fill('1234567');
  await page.getByRole('button', { name: 'Tạo tài khoản', exact: true }).click();
  assert.equal(registrations.length, 0, 'Native validation prevents a short password request');
  await page.locator('form').evaluate(form => { form.noValidate = true; });
  await page.getByRole('button', { name: 'Tạo tài khoản', exact: true }).click();
  await page.getByText('Mật khẩu phải có ít nhất 8 ký tự', { exact: true }).first().waitFor();
  assert.equal(registrations.length, 0, 'Submit validation also enforces eight characters');
  await fill('😀😀😀😀');
  await page.getByRole('button', { name: 'Tạo tài khoản', exact: true }).click();
  assert.equal(registrations.length, 0, 'Unicode characters are counted correctly');
  await fill('ắ'.repeat(25));
  await page.getByRole('button', { name: 'Tạo tài khoản', exact: true }).click();
  await page.getByText('Mật khẩu không được vượt quá 72 byte UTF-8', { exact: true }).first().waitFor();
  assert.equal(registrations.length, 0);
  await fill('12345678');
  await page.getByRole('button', { name: 'Tạo tài khoản', exact: true }).click();
  await page.getByRole('alert').filter({ hasText: 'Chưa kết nối được' }).waitFor();
  assert.equal(await page.getByLabel('Mật khẩu', { exact: true }).inputValue(), '12345678');
  reject = false;
  await page.getByRole('button', { name: 'Tạo tài khoản', exact: true }).click();
  await page.waitForURL(base + '/');
  assert.equal(registrations.length, 2);
  assert.deepEqual(registrations.map(({ email }) => email), ['auth-test@example.com', 'auth-test@example.com']);
  assert.equal(logins.length, 2, 'Registration still automatically logs in');
  assert.equal(logins[1].get('username'), 'auth-test');
  assert.equal(logins[1].get('password'), '12345678');
  for (const width of [1440, 1024, 768, 390, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await signup();
    assert.equal(await page.locator('h1').evaluate(el => el === document.activeElement), true, 'Mode switch focuses its heading');
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Signup fits its viewport');
    if (shots) {
      await page.evaluate(async () => { await document.fonts.ready; await Promise.all(document.getAnimations().map(a => a.finished.catch(() => {}))); });
      await page.screenshot({ path: `${shots}/signup-motion-${width}.png`, fullPage: true });
    }
    await page.getByLabel('Tên đăng nhập', { exact: true }).fill('preserve-me');
    await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
    assert.equal(await page.getByLabel('Tên đăng nhập', { exact: true }).inputValue(), 'preserve-me');
    assert.equal(await page.getByLabel('Mật khẩu', { exact: true }).getAttribute('minlength'), null, 'Existing login credentials keep their current rules');
    assert.equal(await page.locator('.auth-form-panel').evaluate(el => getComputedStyle(el).animationName), 'auth-panel-enter');
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    if (shots) {
      await page.evaluate(async () => { await document.fonts.ready; await Promise.all(document.getAnimations().map(a => a.finished.catch(() => {}))); });
      await page.screenshot({ path: `${shots}/auth-motion-${width}.png`, fullPage: true });
    }
  }
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await signup();
  assert.equal(await page.locator('.auth-form-panel').evaluate(el => getComputedStyle(el).animationName), 'none');
  assert.equal(await page.locator('h1').isVisible(), true);
  await checkConcurrentPaymentRefresh();
  await checkProfileAndPasswordChange();
  assert.deepEqual(errors, []);
  console.log('Auth passed: invalid login without reload, concurrent payment refresh, validation, registration retry, auto login, mode focus/data preservation, five widths and reduced motion.');
} finally { await browser.close(); }
