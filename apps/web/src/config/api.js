import axios from 'axios';
import {
  clearSession,
  getAccessToken,
  updateAccessToken,
} from '../services/authStorage.js';

const env = import.meta.env || {};

// Base URL cho API - ưu tiên env, development mặc định dùng proxy của Vite.
export const API_BASE_URL = env.VITE_API_BASE_URL
  || (env.MODE === 'development'
    ? env.VITE_API_PROXY_PATH || '/api'
    : '/api');

const isAuthPath = (url, suffix) =>
  typeof url === 'string' && new RegExp(`(^|/)${suffix.replace(/^\//, '')}(\\?|$)`).test(url);

export const withAuthSessionLock = (operation) => {
  const locks = globalThis.navigator?.locks;
  if (locks) return locks.request('cinema-auth-session', () => operation(true));
  return operation(false);
};

const readSessionClaims = (token) => {
  try {
    const payload = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
    const { sid, sub } = JSON.parse(atob(payload));
    if (typeof sid === 'string' && sid && typeof sub === 'string' && sub) {
      return { sid, sub };
    }
  } catch {
    return null;
  }
  return null;
};

export const sameSession = (first, second) => {
  if (!first || !second) return false;
  if (first === second) return true;
  // These claims only select a retry credential. The server validates the JWT.
  const firstSession = readSessionClaims(first);
  const secondSession = readSessionClaims(second);
  return Boolean(firstSession && secondSession
    && firstSession.sid === secondSession.sid && firstSession.sub === secondSession.sub);
};

export const runSessionRotation = async (
  requestWithToken,
  {
    client = api,
    getToken = getAccessToken,
    saveAccessToken = updateAccessToken,
    clear = clearSession,
    redirectToLogin = () => {
      if (typeof window !== 'undefined') window.location.href = '/login';
    },
  } = {},
) => {
  const startingToken = getToken();
  if (!startingToken) return { applied: false, sessionChanged: true };

  return withAuthSessionLock(async (locked) => {
    let activeToken = getToken();
    if (!sameSession(startingToken, activeToken)) {
      return { applied: false, sessionChanged: true };
    }

    let response;
    try {
      response = await requestWithToken(activeToken);
    } catch (err) {
      if (err?.response?.status !== 401) throw err;
      if (!locked) {
        if (getToken() === activeToken) {
          clear();
          redirectToLogin();
        }
        throw err;
      }

      let refreshed;
      try {
        const { data } = await client.post('/auth/refresh', null, { _skipAuthRefresh: true });
        refreshed = data;
      } catch (refreshError) {
        if (getToken() === activeToken) {
          clear();
          redirectToLogin();
        }
        throw refreshError;
      }

      if (getToken() !== activeToken || !sameSession(startingToken, refreshed?.access_token)) {
        return { applied: false, sessionChanged: true };
      }
      saveAccessToken(refreshed.access_token, refreshed.token_type);
      activeToken = refreshed.access_token;

      try {
        response = await requestWithToken(activeToken);
      } catch (retryErr) {
        if (retryErr?.response?.status === 401 && getToken() === activeToken) {
          clear();
          redirectToLogin();
        }
        throw retryErr;
      }
    }

    const latestToken = getToken();
    if (!sameSession(startingToken, latestToken)) {
      return { applied: false, sessionChanged: true, response };
    }

    const nextToken = response?.data?.access_token;
    if (nextToken) {
      const startClaims = readSessionClaims(startingToken);
      const nextClaims = readSessionClaims(nextToken);
      if (startClaims && (!nextClaims || nextClaims.sub !== startClaims.sub)) {
        return { applied: false, sessionChanged: true, response };
      }
      saveAccessToken(nextToken, response.data.token_type);
    }
    return { applied: true, sessionChanged: false, response };
  });
};

const bearerToken = (config) => {
  const authorization = config.headers?.Authorization;
  return typeof authorization === 'string' ? authorization.match(/^Bearer (\S+)$/i)?.[1] : null;
};

// Tạo axios instance với cấu hình mặc định
export const api = axios.create({
  baseURL: API_BASE_URL,
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
  },
});

export const createResponseErrorHandler = (
  client,
  {
    getToken = getAccessToken,
    saveAccessToken = updateAccessToken,
    clear = clearSession,
    redirectToLogin = () => {
      if (typeof window !== 'undefined') window.location.href = '/login';
    },
  } = {},
) => {
  const endSession = () => {
    clear();
    redirectToLogin();
  };

  return async (error) => {
    const original = error?.config;
    if (error?.response?.status !== 401 || !original) {
      return Promise.reject(error);
    }

    const url = original.url || '';
    if (
      original._skipAuthRefresh
      || isAuthPath(url, '/auth/login')
      || isAuthPath(url, '/auth/refresh')
    ) {
      return Promise.reject(error);
    }

    const failedToken = bearerToken(original);
    const currentToken = getToken();
    if (!failedToken && !currentToken) endSession();
    if (!sameSession(failedToken, currentToken)) throw error;

    if (original._retry) {
      if (failedToken === currentToken) endSession();
      throw error;
    }

    const nextToken = await withAuthSessionLock(async (locked) => {
      const sharedToken = getToken();
      if (!sameSession(failedToken, sharedToken)) return null;
      if (sharedToken !== failedToken) return sharedToken;

      // An uncoordinated refresh can revoke the entire session on cookie reuse.
      if (!locked) {
        endSession();
        return null;
      }

      try {
        const { data } = await client.post('/auth/refresh', null, { _skipAuthRefresh: true });
        if (getToken() !== sharedToken) return null;
        const accessToken = data?.access_token;
        if (!sameSession(failedToken, accessToken)) {
          throw new Error('Refresh response does not match the current session');
        }
        saveAccessToken(accessToken, data.token_type);
        return accessToken;
      } catch (refreshError) {
        if (getToken() === sharedToken) endSession();
        throw refreshError;
      }
    });

    if (!sameSession(nextToken, getToken())) throw error;
    original._retry = true;
    original.headers = original.headers || {};
    original.headers.Authorization = `Bearer ${nextToken}`;
    return client(original);
  };
};

// Interceptor để thêm token vào mọi request
api.interceptors.request.use(
  (config) => {
    if (!config._skipAuthRefresh) {
      const token = getAccessToken();
      if (config._retry && !sameSession(bearerToken(config), token)) {
        throw new axios.CanceledError('Authentication session changed');
      }
      if (token) {
        config.headers.Authorization = `Bearer ${token}`;
      }
    }
    return config;
  },
  (error) => {
    return Promise.reject(error);
  }
);

// Interceptor để xử lý response errors
api.interceptors.response.use(
  (response) => {
    if (response.status === 202 && response.data?.operation_id && /^\/?admin\//.test(response.config.url)) {
      window.dispatchEvent(new CustomEvent("cinema-operation-submitted", { detail: response.data }));
      const pending = new Error(response.data.message);
      pending.cinemaOperation = response.data;
      return Promise.reject(pending);
    }
    return response;
  },
  createResponseErrorHandler(api)
);

export default api;
