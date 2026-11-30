import { Button, FormField, Poster } from "./ui/Primitives";
import React, { useEffect, useRef, useState } from "react";
import "./LoginPage.css";
import { Link, useLocation, useNavigate } from "react-router-dom";
import api, { withAuthSessionLock } from "../config/api";
import { clearSession, setSession } from "../services/authStorage";
import logger from "../utils/logger";
import useFilms from "../hooks/useFilms";

const LoginPage = () => {
  const navigate = useNavigate();
  const { data: films } = useFilms();
  const location = useLocation();
  const [formData, setFormData] = useState({
    username: "",
    email: "",
    password: "",
    confirmPassword: "",
    phone: "",
    fullName: "",
  });

  const [isSignUp, setIsSignUp] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const heading = useRef(null);
  const previousMode = useRef(isSignUp);
  useEffect(() => {
    if (previousMode.current !== isSignUp) heading.current?.focus({ preventScroll: true });
    previousMode.current = isSignUp;
  }, [isSignUp]);
  const handleChange = (e) => {
    const { id, value } = e.target;
    setFormData((prevState) => ({
      ...prevState,
      [id]: value,
    }));
  };
  // Toggle between login and signup modes
  const toggleMode = () => {
    setIsSignUp(!isSignUp);
    setError("");
  };
  const fieldError = (name) => error.toLocaleLowerCase("vi").includes(name) ? error : undefined;
  // Form validation
  const validateForm = () => {
    if (isSignUp) {
      // Signup validation
      if (!formData.username.trim()) {
        setError("Vui lòng nhập tên đăng nhập");
        return false;
      }
      if (!formData.fullName.trim()) {
        setError("Vui lòng nhập họ tên đầy đủ");
        return false;
      }
      if (!formData.email.trim()) {
        setError("Vui lòng nhập email");
        return false;
      }
      if (formData.password !== formData.confirmPassword) {
        setError("Mật khẩu xác nhận không khớp");
        return false;
      }
      if (Array.from(formData.password).length < 8) {
        setError("Mật khẩu phải có ít nhất 8 ký tự");
        return false;
      }
      if (new TextEncoder().encode(formData.password).length > 72) {
        setError("Mật khẩu không được vượt quá 72 byte UTF-8");
        return false;
      }
    } else {
      // Login validation
      if (!formData.username.trim()) {
        setError("Vui lòng nhập tên đăng nhập");
        return false;
      }
      if (!formData.password) {
        setError("Vui lòng nhập mật khẩu");
        return false;
      }
    }
    return true;
  };
  // Handle form submission
  const handleSubmit = async (e) => {
    e.preventDefault();
    setError("");

    // Validate form
    if (!validateForm()) {
      return;
    }
    setLoading(true);

    try {
      if (isSignUp) {
        // Registration request
        const response = await api.post("/auth/register", {
          username: formData.username,
          email: formData.email,
          password: formData.password,
          phone: formData.phone,
          full_name: formData.fullName,
        });

        // If registration successful, automatically log in
        if (response.data) {
          await login(response.data);
        }
      } else {
        await login();
      }
    } catch (err) {
      logger.error(isSignUp ? "Lỗi đăng ký:" : "Lỗi đăng nhập:", err);
      const errorMessage =
        err.response?.data?.detail ||
        err.response?.data?.message ||
        (isSignUp
          ? "Đã có lỗi xảy ra khi đăng ký. Vui lòng thử lại."
          : "Đã có lỗi xảy ra khi đăng nhập. Vui lòng thử lại.");
      setError(
        typeof errorMessage === "string"
          ? errorMessage
          : JSON.stringify(errorMessage),
      );
    } finally {
      setLoading(false);
    }
  };

  const login = (registeredUser = null) => withAuthSessionLock(async () => {
    const loginFormData = new URLSearchParams({
      username: formData.username,
      password: formData.password,
    });
    const { data: loginData } = await api.post("/auth/login", loginFormData, {
      _skipAuthRefresh: true,
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
    });

    let user = registeredUser;
    if (!user) {
      try {
        const userResponse = await api.get("/auth/me", {
          _skipAuthRefresh: true,
          headers: { Authorization: `Bearer ${loginData.access_token}` },
        });
        user = userResponse.data;
      } catch (error) {
        // The cookie now belongs to the new login, so the old profile is stale.
        clearSession();
        throw error;
      }
    }
    setSession(loginData, user);

    // Resume the booking route supplied by the login guard.
    const landing = ["ADMIN", "MANAGER"].includes(user?.role) ? "/admin" : "/";
    navigate(location.state?.redirectTo || landing, { replace: true });
  });
  return (
    <div className="auth-page">
      <aside className="auth-art" aria-label="CGV Cinema Booking">
        <Link to="/" className="brand">CGV<span>Cinema booking</span></Link>
        {films[0]?.image && <Poster src={films[0].image} title={films[0].title} />}
        <div><h2>Buổi hẹn<br />với màn ảnh.</h2><p className="mt-6 text-gray-600">Chọn phim. Đặt ghế. Theo dõi đơn vé.</p></div>
      </aside>
      <div className="auth-card">
        <Link
          to="/"
          className="brand inline-block mb-7"
          aria-label="CGV — Trang chủ"
        >
          CGV
        </Link>
        <div key={isSignUp ? "signup" : "login"} className="auth-form-panel">
        <p className="eyebrow">Tài khoản Cinema</p>
        <h1 ref={heading} tabIndex={-1} className="page-title !text-3xl">
          {isSignUp ? "Tạo tài khoản" : "Chào mừng trở lại"}
        </h1>
        <p className="text-gray-500 text-sm leading-6 mb-6">
          {isSignUp
            ? "Đăng ký để đặt vé và quản lý các buổi xem phim."
            : "Đăng nhập để chọn ghế và tiếp tục đặt vé."}
        </p>
        {location.state?.message && (
          <p
            role="status"
            className="bg-amber-50 text-amber-800 text-sm p-3 rounded-lg mb-4"
          >
            {location.state.message}
          </p>
        )}
        <form onSubmit={handleSubmit} className="space-y-4" aria-busy={loading}>
          {error && (
            <div
              id="auth-error"
              role="alert"
              className="auth-error bg-red-50 text-red-800 border border-red-200 p-3 rounded-lg text-sm"
            >
              {error}
            </div>
          )}
          <FormField
            label="Tên đăng nhập"
            error={fieldError("tên đăng nhập")}
            id="username"
            name="username"
            autoComplete="username"
            value={formData.username}
            onChange={handleChange}
            placeholder="Nhập tên đăng nhập"
            required
            disabled={loading}
            aria-describedby={error ? "auth-error" : undefined}
          />
          {isSignUp && (
            <>
              <FormField
                label="Họ và tên"
                error={fieldError("họ tên")}
                id="fullName"
                name="fullName"
                autoComplete="name"
                value={formData.fullName}
                onChange={handleChange}
                required
                disabled={loading}
              />
              <FormField
                label="Email"
                error={fieldError("email")}
                id="email"
                name="email"
                type="email"
                autoComplete="email"
                value={formData.email}
                onChange={handleChange}
                required
                disabled={loading}
              />
              <FormField
                label="Số điện thoại"
                id="phone"
                name="phone"
                type="tel"
                autoComplete="tel"
                value={formData.phone}
                onChange={handleChange}
                disabled={loading}
              />
            </>
          )}
          <FormField
            label="Mật khẩu"
            error={fieldError("mật khẩu")}
            id="password"
            name="password"
            type="password"
            autoComplete={isSignUp ? "new-password" : "current-password"}
            hint={isSignUp ? "Tối thiểu 8 ký tự, tối đa 72 byte UTF-8." : undefined}
            minLength={isSignUp ? 8 : undefined}
            maxLength={isSignUp ? 72 : undefined}
            value={formData.password}
            onChange={handleChange}
            required
            disabled={loading}
          />
          {isSignUp && (
            <FormField
              label="Xác nhận mật khẩu"
              error={fieldError("không khớp")}
              id="confirmPassword"
              name="confirmPassword"
              type="password"
              autoComplete="new-password"
              value={formData.confirmPassword}
              onChange={handleChange}
              required
              disabled={loading}
            />
          )}
          <Button type="submit" className="w-full mt-2" busy={loading}>
            {loading ? "Đang xử lý…" : isSignUp ? "Tạo tài khoản" : "Đăng nhập"}
          </Button>
        </form>
        <div className="border-t border-gray-200 pt-5 mt-6 text-center">
          <p className="text-gray-500 text-sm">
            {isSignUp ? "Đã có tài khoản?" : "Chưa có tài khoản?"}
          </p>
          <Button variant="ghost" onClick={toggleMode} disabled={loading}>
            {isSignUp ? "Đăng nhập" : "Đăng ký tài khoản"}
          </Button>
        </div>
        <Link to="/" className="block text-center text-sm text-gray-500 py-3">
          ← Về trang chủ
        </Link>
        </div>
      </div>
    </div>
  );
};

export default LoginPage;
