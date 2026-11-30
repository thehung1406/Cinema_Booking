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
  let refreshPromise = null;

  const refreshAccessToken = () => {
    if (!refreshPromise) {
      // Single-flight refresh avoids parallel replay of rotated refresh cookies.
      refreshPromise = client
        .post('/auth/refresh', null, { _skipAuthRefresh: true })
        .then((res) => {
          const accessToken = res.data?.access_token;
          if (!accessToken) throw new Error('Missing access_token in refresh response');
          saveAccessToken(accessToken, res.data?.token_type);
          return accessToken;
        })
        .catch((refreshError) => {
          clear();
          redirectToLogin();
          throw refreshError;
        })
        .finally(() => {
          refreshPromise = null;
        });
    }
    return refreshPromise;
  };

  return async (error) => {
    const original = error?.config;
    if (error?.response?.status !== 401 || !original) {
      return Promise.reject(error);
    }

    const url = original.url || '';
    if (original._skipAuthRefresh || isAuthPath(url, '/auth/login')) {
      return Promise.reject(error);
    }

    if (original._retry || isAuthPath(url, '/auth/refresh') || !getToken()) {
      clear();
      redirectToLogin();
      return Promise.reject(error);
    }

    const nextToken = await refreshAccessToken();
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
