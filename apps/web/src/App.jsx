import { useEffect } from "react";
import { Navigate, Route, Routes, useLocation, useMatch } from "react-router-dom";
import "./customer-theme.css";
import NotFound from "./components/NotFound";
import LoginPage from "./components/LoginPage";
import HomePage from "./components/HomePage";
import MainHomePage from "./components/MainHomePage";
import Contact from "./components/Contact";
import About from "./components/About";
import Movie from "./components/Movie";
import CinemaList from "./components/CinemaList";
import UserInfor from "./components/UserInfor";
import SeatSelection from "./components/SeatSelection";
import FoodSelection from "./components/FoodSelection";
import MovieDetail from "./components/MovieDetail";
import TicketBooking from "./components/TicketBooking";
import VNPayReturn from "./components/VNPayReturn";
import PaymentPage from "./components/PaymentPage";
import AIAssistant from "./components/AIAssistant";
import ReviewsPage from "./components/admin/ReviewsPage";
import AdminLayout from "./components/admin/AdminLayout";
import PaymentReconciliation from "./components/admin/PaymentReconciliation";
import { FilmsPage, RoomsPage, RoomTypesPage, SeatsPage, ShowtimesPage, PricesPage } from "./components/admin/AdminCatalogPages";
import { EmployeesPage, RolesPage } from "./components/admin/AdminPeoplePages";
import { DocumentsPage, ReportsPage } from "./components/admin/AdminKnowledgeReports";
function LegacyRoute({ to }) {
  const { pathname, search, hash, state } = useLocation();
  const target = typeof to === "function" ? to(pathname) : to;
  return <Navigate replace to={{ pathname: target, search, hash }} state={state} />;
}

function App() {
  const adminPage = useMatch("/admin/*");
  const moderationPage = useMatch("/review-moderation/*");
  const staffPage = Boolean(adminPage || moderationPage);
  useEffect(() => {
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", staffPage ? "#f7f6f3" : "#101117");
  }, [staffPage]);
  return (
    <div className={staffPage ? undefined : "customer-theme"}>
      <Routes>
        <Route path="/admin" element={<AdminLayout />}>
          <Route path="films" element={<FilmsPage />} />
          <Route path="rooms" element={<RoomsPage />} />
          <Route path="rooms/:roomId/seats" element={<SeatsPage />} />
          <Route path="room-types" element={<RoomTypesPage />} />
          <Route path="showtimes" element={<ShowtimesPage />} />
          <Route path="prices" element={<PricesPage />} />
          <Route path="employees" element={<EmployeesPage />} />
          <Route path="roles" element={<RolesPage />} />
          <Route path="documents" element={<DocumentsPage />} />
          <Route path="reports" element={<ReportsPage />} />
          <Route path="payment-reconciliation" element={<PaymentReconciliation />} />
          <Route path="reviews" element={<ReviewsPage />} />
          <Route path="*" element={<NotFound />} />
        </Route>
        <Route path="/review-moderation/*" element={<Navigate to="/admin/reviews" replace />} />
        <Route path="/" element={<HomePage />}>
          <Route index element={<MainHomePage />} />
          <Route path="cinema" element={<CinemaList />} />
          <Route path="contact" element={<Contact />} />
          <Route path="about" element={<About />} />
          <Route path="movie" element={<Movie />} />
          <Route path="movies" element={<LegacyRoute to="/movie" />} />
          <Route path="movie/:id" element={<MovieDetail />} />
          <Route path="MovieDetail/:id" element={<LegacyRoute to={pathname => pathname.replace(/^\/+[^/]+/, "/movie")} />} />
          <Route path="ticket-booking" element={<TicketBooking />} />
          <Route path="TicketBooking" element={<LegacyRoute to="/ticket-booking" />} />
          <Route path="booking" element={<LegacyRoute to="/ticket-booking" />} />
          <Route path="payment/:bookingId" element={<PaymentPage />} />
          <Route path="payment-result" element={<VNPayReturn />} />
          <Route path="seat-selection/:showtimeId" element={<SeatSelection />} />
          <Route path="food-selection/:showtimeId" element={<FoodSelection />} />
          <Route path="user-info" element={<UserInfor />} />
          <Route path="userInfo" element={<LegacyRoute to="/user-info" />} />
        </Route>
        <Route path="login" element={<LoginPage />} />
        <Route path="loginpage" element={<LegacyRoute to="/login" />} />
        <Route path="*" element={<NotFound />} />
      </Routes>
      {!staffPage && <AIAssistant />}
    </div>
  );
}
export default App;
