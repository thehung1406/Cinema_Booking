import assert from 'node:assert/strict';
import test from 'node:test';
import axios from 'axios';
import { api, createResponseErrorHandler } from '../src/config/api.js';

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

const createTestClient = (adapter) => {
  let token = 'expired-access';
  let cleared = 0;
  let redirects = 0;

  const client = axios.create({
    baseURL: '/api',
    withCredentials: true,
    adapter,
  });

  client.interceptors.request.use((config) => {
    if (!config._skipAuthRefresh && token) {
      config.headers = config.headers || {};
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  });

  client.interceptors.response.use(
    (response) => response,
    createResponseErrorHandler(client, {
      getToken: () => token,
      saveAccessToken: (next) => {
        token = next;
      },
      clear: () => {
        token = null;
        cleared += 1;
      },
      redirectToLogin: () => {
        redirects += 1;
      },
    }),
  );

  return {
    client,
    state: () => ({ token, cleared, redirects }),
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
      return ok(config, { access_token: 'fresh-access', token_type: 'bearer' });
    }
    if (config.headers?.Authorization === 'Bearer fresh-access') {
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
  assert.deepEqual(state(), { token: 'fresh-access', cleared: 0, redirects: 0 });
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
  assert.deepEqual(state(), { token: 'expired-access', cleared: 0, redirects: 0 });
});
