import assert from 'node:assert/strict';
import test from 'node:test';
import axios from 'axios';
import { api, createResponseErrorHandler, runSessionRotation } from '../src/config/api.js';

const httpError = (config, status, data = { detail: 'Unauthorized' }) => {
  const err = new Error(`Request failed with status code ${status}`);
  err.config = config;
  err.response = { status, data, config, headers: {} };
  return err;
};

const ok = (config, data) => ({
  status: 200,
  statusText: 'OK',
  headers: {},
  config,
  data,
});

const accessToken = (sid, sub, jti) =>
  `header.${Buffer.from(JSON.stringify({ sid, sub, jti })).toString('base64url')}.signature`;
const expiredAccess = accessToken('first-session', '1', 'expired');
const freshAccess = accessToken('first-session', '1', 'fresh');
const otherAccess = accessToken('second-session', '2', 'fresh');

test.beforeEach(() => {
  let pending = Promise.resolve();
  Object.defineProperty(navigator, 'locks', {
    configurable: true,
    value: {
      request(_name, callback) {
        const result = pending.then(callback);
        pending = result.catch(() => {});
        return result;
      },
    },
  });
});

const createTestClient = (adapter, session = { token: expiredAccess }) => {
  let cleared = 0;
  let redirects = 0;

  const client = axios.create({
    baseURL: '/api',
    withCredentials: true,
    adapter,
  });

  client.interceptors.request.use((config) => {
    if (!config._skipAuthRefresh && !config._retry && session.token) {
      config.headers = config.headers || {};
      config.headers.Authorization = `Bearer ${session.token}`;
    }
    return config;
  });

  client.interceptors.response.use(
    (response) => response,
    createResponseErrorHandler(client, {
      getToken: () => session.token,
      saveAccessToken: (next) => {
        session.token = next;
      },
      clear: () => {
        session.token = null;
        cleared += 1;
      },
      redirectToLogin: () => {
        redirects += 1;
      },
    }),
  );

  return {
    client,
    state: () => ({ token: session.token, cleared, redirects }),
  };
};

test('shared api client sends HttpOnly cookies by default', () => {
  assert.equal(api.defaults.withCredentials, true);
});

test('concurrent 401 responses trigger a single /auth/refresh and retry all requests', async () => {
  let refreshCalls = 0;
  const { client, state } = createTestClient(async (config) => {
    if (config.url === '/auth/refresh') {
      refreshCalls += 1;
      assert.equal(config.withCredentials, true);
      assert.equal(config.headers?.Authorization, undefined);
      await new Promise((resolve) => setTimeout(resolve, 10));
      return ok(config, { access_token: freshAccess, token_type: 'bearer' });
    }
    if (config.headers?.Authorization === `Bearer ${freshAccess}`) {
      return ok(config, { url: config.url });
    }
    throw httpError(config, 401);
  });

  const results = await Promise.all([
    client.get('/bookings'),
    client.get('/auth/me'),
    client.get('/admin/session'),
  ]);

  assert.equal(refreshCalls, 1);
  assert.deepEqual(
    results.map((r) => r.data.url),
    ['/bookings', '/auth/me', '/admin/session'],
  );
  assert.deepEqual(state(), { token: freshAccess, cleared: 0, redirects: 0 });
});

test('two tabs with the same expired access token rotate the shared cookie only once', async () => {
  const session = { token: expiredAccess };
  let refreshCalls = 0;
  const adapter = async (config) => {
    if (config.url === '/auth/refresh') {
      refreshCalls += 1;
      await new Promise((resolve) => setTimeout(resolve, 10));
      return ok(config, { access_token: freshAccess });
    }
    if (config.headers.Authorization === `Bearer ${freshAccess}`) return ok(config, {});
    throw httpError(config, 401);
  };
  const first = createTestClient(adapter, session);
  const second = createTestClient(adapter, session);

  await Promise.all([first.client.get('/bookings'), second.client.get('/auth/me')]);

  assert.equal(refreshCalls, 1);
  assert.equal(session.token, freshAccess);
});

for (const [description, replacement] of [
  ['a different account', otherAccess],
  ['a new login for the same account', accessToken('second-session', '1', 'fresh')],
]) {
  test(`does not adopt the refresh token response or retry when the cookie belongs to ${description}`, async () => {
    let attempts = 0;
    const { client, state } = createTestClient(async (config) => {
      if (config.url === '/auth/refresh') return ok(config, { access_token: replacement });
      attempts += 1;
      if (config._retry) return ok(config, {});
      throw httpError(config, 401);
    });

    await assert.rejects(client.post('/bookings', { showtime_id: 1 }));

    assert.equal(attempts, 1);
    assert.deepEqual(state(), { token: null, cleared: 1, redirects: 1 });
  });
}

test('a delayed 401 leaves the newly signed-in session alone', async () => {
  const session = { token: expiredAccess };
  let refreshCalls = 0;
  const { client, state } = createTestClient(async (config) => {
    if (config.url === '/auth/refresh') {
      refreshCalls += 1;
      return ok(config, { access_token: otherAccess });
    }
    if (config._retry) return ok(config, {});
    session.token = otherAccess;
    throw httpError(config, 401);
  }, session);

  await assert.rejects(client.get('/bookings'));

  assert.equal(refreshCalls, 0);
  assert.deepEqual(state(), { token: otherAccess, cleared: 0, redirects: 0 });
});

test('a refresh response cannot overwrite a session changed while it was pending', async () => {
  const session = { token: expiredAccess };
  const { client, state } = createTestClient(async (config) => {
    if (config.url === '/auth/refresh') {
      session.token = otherAccess;
      return ok(config, { access_token: freshAccess });
    }
    if (config._retry) return ok(config, {});
    throw httpError(config, 401);
  }, session);

  await assert.rejects(client.get('/bookings'));

  assert.deepEqual(state(), { token: otherAccess, cleared: 0, redirects: 0 });
});

test('requires sign-in again when the browser cannot coordinate cookie rotation', async () => {
  Object.defineProperty(navigator, 'locks', { configurable: true, value: undefined });
  let refreshCalls = 0;
  const { client, state } = createTestClient(async (config) => {
    if (config.url === '/auth/refresh') {
      refreshCalls += 1;
      return ok(config, { access_token: freshAccess });
    }
    throw httpError(config, 401);
  });

  await assert.rejects(client.get('/bookings'));

  assert.equal(refreshCalls, 0);
  assert.deepEqual(state(), { token: null, cleared: 1, redirects: 1 });
});

test('failed /auth/refresh clears session and redirects once', async () => {
  let refreshCalls = 0;
  const { client, state } = createTestClient(async (config) => {
    if (config.url === '/auth/refresh') {
      refreshCalls += 1;
      throw httpError(config, 401, { detail: 'Refresh token revoked' });
    }
    throw httpError(config, 401);
  });

  await Promise.all([
    assert.rejects(() => client.get('/bookings')),
    assert.rejects(() => client.get('/auth/me')),
  ]);

  assert.equal(refreshCalls, 1);
  assert.deepEqual(state(), { token: null, cleared: 1, redirects: 1 });
});

test('401 on /auth/login does not refresh, clear session, or redirect', async () => {
  let refreshCalls = 0;
  const { client, state } = createTestClient(async (config) => {
    if (config.url === '/auth/refresh') {
      refreshCalls += 1;
      return ok(config, { access_token: 'unexpected' });
    }
    throw httpError(config, 401, { detail: 'Invalid username or password' });
  });

  await assert.rejects(() => client.post('/auth/login', 'username=u&password=wrong'));
  assert.equal(refreshCalls, 0);
  assert.deepEqual(state(), { token: expiredAccess, cleared: 0, redirects: 0 });
});

test('a direct 401 from /auth/refresh passes through without ending the session', async () => {
  let refreshCalls = 0;
  let refreshError;
  const { client, state } = createTestClient(async (config) => {
    refreshCalls += 1;
    assert.equal(config.url, '/auth/refresh');
    assert.equal(config._skipAuthRefresh, undefined);
    refreshError = httpError(config, 401, { detail: 'Refresh token revoked' });
    throw refreshError;
  });

  await assert.rejects(client.post('/auth/refresh'), (error) => error === refreshError);
  assert.equal(refreshCalls, 1);
  assert.deepEqual(state(), { token: expiredAccess, cleared: 0, redirects: 0 });
});

test('a 401 from a retried request ends the matching session without another refresh', async () => {
  let refreshCalls = 0;
  let retryError;
  const bookingAuth = [];
  const { client, state } = createTestClient(async (config) => {
    if (config.url === '/auth/refresh') {
      refreshCalls += 1;
      assert.equal(refreshCalls, 1, 'a second refresh must not be sent');
      return ok(config, { access_token: freshAccess });
    }

    bookingAuth.push(config.headers.Authorization);
    if (bookingAuth.length === 1) throw httpError(config, 401);
    assert.equal(bookingAuth.length, 2, 'the request may only be retried once');
    retryError = httpError(config, 401, { detail: 'Booking request unauthorized' });
    throw retryError;
  });

  await assert.rejects(client.get('/bookings'), (error) => error === retryError);
  assert.equal(refreshCalls, 1);
  assert.deepEqual(bookingAuth, [`Bearer ${expiredAccess}`, `Bearer ${freshAccess}`]);
  assert.deepEqual(state(), { token: null, cleared: 1, redirects: 1 });
});

test('runSessionRotation aborts without sending request when another tab changed session before lock', async () => {
  let lockBusy = true;
  let releaseLock;
  const gate = new Promise((resolve) => {
    releaseLock = () => {
      lockBusy = false;
      resolve();
    };
  });
  Object.defineProperty(navigator, 'locks', {
    configurable: true,
    value: {
      async request(_name, callback) {
        if (lockBusy) await gate;
        return callback(true);
      },
    },
  });

  const session = { token: freshAccess };
  let requestCalls = 0;
  let saved = 0;

  const pending = runSessionRotation(
    async () => {
      requestCalls += 1;
      return ok({}, { access_token: accessToken('rotated-a', '1', 'new') });
    },
    {
      getToken: () => session.token,
      saveAccessToken: (next) => {
        saved += 1;
        session.token = next;
      },
    },
  );

  // Another tab logs in as account B before Tab A acquires the lock.
  session.token = otherAccess;
  releaseLock();

  const result = await pending;
  assert.deepEqual(result, { applied: false, sessionChanged: true });
  assert.equal(requestCalls, 0);
  assert.equal(saved, 0);
  assert.equal(session.token, otherAccess);
});

test('runSessionRotation skips saving rotated token if another tab switched account mid-flight without locks', async () => {
  Object.defineProperty(navigator, 'locks', { configurable: true, value: undefined });
  const session = { token: freshAccess };
  let saved = 0;

  const result = await runSessionRotation(
    async () => {
      session.token = otherAccess;
      return ok({}, { access_token: accessToken('rotated-a', '1', 'new') });
    },
    {
      getToken: () => session.token,
      saveAccessToken: (next) => {
        saved += 1;
        session.token = next;
      },
    },
  );

  assert.equal(result.applied, false);
  assert.equal(result.sessionChanged, true);
  assert.equal(saved, 0);
  assert.equal(session.token, otherAccess);
});

test('runSessionRotation refreshes an expired token once inside the lock without deadlock and rejects wrong-sub tokens', async () => {
  const session = { token: expiredAccess };
  let refreshCalls = 0;
  const attempts = [];
  const { client } = createTestClient(async (config) => {
    if (config.url === '/auth/refresh') {
      refreshCalls += 1;
      return ok(config, { access_token: freshAccess, token_type: 'bearer' });
    }
    throw httpError(config, 404);
  }, session);

  const rotatedA = accessToken('rotated-a', '1', 'new');
  const result = await runSessionRotation(
    async (token) => {
      attempts.push(token);
      if (token === expiredAccess) throw httpError({ url: '/user/password' }, 401);
      return ok({ url: '/user/password' }, { access_token: rotatedA, token_type: 'bearer' });
    },
    {
      client,
      getToken: () => session.token,
      saveAccessToken: (next) => {
        session.token = next;
      },
    },
  );

  assert.equal(result.applied, true);
  assert.equal(result.sessionChanged, false);
  assert.equal(refreshCalls, 1);
  assert.deepEqual(attempts, [expiredAccess, freshAccess]);
  assert.equal(session.token, rotatedA);

  // Reject a response token whose subject belongs to another user.
  const wrongSub = await runSessionRotation(
    async () => ok({}, { access_token: otherAccess, token_type: 'bearer' }),
    {
      client,
      getToken: () => session.token,
      saveAccessToken: (next) => {
        session.token = next;
      },
    },
  );
  assert.equal(wrongSub.applied, false);
  assert.equal(wrongSub.sessionChanged, true);
  assert.equal(session.token, rotatedA);
});
