import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import api from '../config/api';
import { getCurrentUser } from '../services/authStorage';
import { attemptScope, readAttempt, saveAttempt } from '../services/checkoutAttempt';
import { checkoutPayload, seatIdsForCommand } from '../services/chatBooking';
import { formatCurrency, formatDate, formatTime } from '../utils/formatters';
import SeatMap from './ui/SeatMap';

const errorText = (error, fallback) => typeof error.response?.data?.detail === 'string' ? error.response.data.detail : error.response?.data?.detail?.message || fallback;
const orderScope = (userId, showtimeId, seatIds, holdExpiredAt = '', holdToken = '') => `ai:${attemptScope(userId, showtimeId, seatIds, holdExpiredAt, holdToken)}`;
const formatAmount = value => formatCurrency(value, 2);
const isHeldByCustomer = seat => seat.status === 'HOLD' && seat.is_held_by_me;

export default function ChatBooking({ draft, userId, consumeCommand, pendingSeatHolds, onSeatIds, onDiscard }) {
  const navigate = useNavigate();
  const { showtimeId } = draft;
  const holdScope = `${userId}:${showtimeId}`;
  const [show, setShow] = useState(null);
  const [seats, setSeats] = useState(null);
  const [selected, setSelected] = useState([]);
  const [items, setItems] = useState(null);
  const [quantities, setQuantities] = useState({});
  const [choosingFood, setChoosingFood] = useState(false);
  const [pending, setPending] = useState(() => {
    if (!draft.seatIds?.length || !draft.holdExpiredAt) return null;
    const scope = orderScope(userId, showtimeId, draft.seatIds, draft.holdExpiredAt, draft.holdToken);
    const item = readAttempt(sessionStorage, scope);
    return item ? { ...item, scope } : null;
  });
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const [menuError, setMenuError] = useState(false);
  const [error, setError] = useState('');
  const [unconfirmedHold, setUnconfirmedHold] = useState(false);
  const [checkoutConflict, setCheckoutConflict] = useState(false);
  const [revision, setRevision] = useState(0);
  const [now, setNow] = useState(Date.now());
  const operation = useRef(false);
  const mounted = useRef(false);
  const bookingPanel = useRef(null);
  const held = (seats || []).filter(isHeldByCustomer);
  const hasHeld = held.length > 0;
  const seconds = hasHeld ? Math.max(0, Math.ceil((Math.min(...held.map(seat => Date.parse(seat.hold_expired_at))) - now) / 1000)) : 0;

  const hasActiveHold = hasHeld && seconds > 0;

  // The inventory arrives after the chat has already scrolled to the loading message.
  useLayoutEffect(() => {
    if (seats && !hasHeld && !pending) bookingPanel.current?.scrollIntoView({ block: 'start' });
  }, [seats, hasHeld, pending]);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const reportHoldFailure = useCallback(exception => {
    const status = exception.response?.status;
    if (!status || status >= 500) setUnconfirmedHold(true);
    else setError(errorText(exception, 'Không giữ được ghế. Hãy kiểm tra danh sách mới.'));
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    async function readInventory() {
      // Wait for a hold started before this panel was dismissed.
      const inFlight = pendingSeatHolds.get(holdScope);
      if (inFlight) {
        try { await inFlight; }
        catch (exception) {
          if (controller.signal.aborted) return;
          reportHoldFailure(exception);
        }
      }
      if (controller.signal.aborted) return;
      const [info, inventory] = await Promise.all([
        api.get(`/showtimes/${showtimeId}`, { signal: controller.signal, timeout: 5000 }),
        api.get(`/seats/showtime/${showtimeId}`, { signal: controller.signal, timeout: 5000 }),
      ]);
      if (controller.signal.aborted) return;
      if (inventory.data.some(isHeldByCustomer)) setUnconfirmedHold(false);
      setShow(info.data);
      setSeats(inventory.data);
      setLoadError(false);
      setNow(Date.now());
    }
    readInventory().catch(() => { if (!controller.signal.aborted) setLoadError(true); });
    return () => controller.abort();
  }, [showtimeId, revision, pendingSeatHolds, holdScope, reportHoldFailure]);

  useEffect(() => {
    if (!choosingFood || !hasActiveHold || pending) return;
    const controller = new AbortController();
    api.get('/food-items', { signal: controller.signal, timeout: 5000 }).then(({ data }) => {
      if (controller.signal.aborted) return;
      setItems(data);
      setQuantities(current => Object.fromEntries(Object.entries(current).filter(([id]) => data.some(item => item.id === Number(id)))));
      setMenuError(false);
    }).catch(() => { if (!controller.signal.aborted) setMenuError(true); });
    return () => controller.abort();
  }, [choosingFood, hasActiveHold, hasHeld, pending, revision]);

  useEffect(() => {
    if (!hasHeld) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [hasHeld]);

  const refresh = useCallback(() => {
    setLoadError(false);
    setMenuError(false);
    setSelected([]);
    setSeats(null);
    setItems(null);
    setRevision(value => value + 1);
  }, []);

  const startOperation = useCallback(() => {
    if (operation.current || getCurrentUser()?.id !== userId) return false;
    operation.current = true;
    setBusy(true);
    setError('');
    return true;
  }, [userId]);

  const finishOperation = useCallback(() => {
    operation.current = false;
    if (mounted.current) setBusy(false);
  }, []);

  const hold = useCallback(async seatIds => {
    if (hasHeld || pending || unconfirmedHold || !seatIds.length || pendingSeatHolds.has(holdScope) || !startOperation()) return;
    setChoosingFood(false);
    setQuantities({});
    try {
      const request = api.post('/ai/booking/hold', { showtime_id: showtimeId, seat_ids: seatIds }, { timeout: 9000 });
      pendingSeatHolds.set(holdScope, request);
      const { data } = await request;
      if (!mounted.current) return;
      onSeatIds(data.map(seat => seat.seat_id), data[0]?.hold_expired_at || null, data[0]?.hold_token || null);
      refresh();
    } catch (exception) {
      if (!mounted.current) return;
      reportHoldFailure(exception);
      refresh();
    } finally {
      pendingSeatHolds.delete(holdScope);
      finishOperation();
    }
  }, [hasHeld, pending, unconfirmedHold, startOperation, showtimeId, onSeatIds, refresh, finishOperation, pendingSeatHolds, holdScope, reportHoldFailure]);

  useEffect(() => {
    if (!draft.command || !seats || busy || !consumeCommand(draft.command)) return;
    if (unconfirmedHold) return;
    if (hasHeld || pending) {
      setError('Hãy chọn Đổi ghế hoặc cập nhật ghế trước khi nhập nhóm ghế mới.');
      return;
    }
    try {
      void hold(seatIdsForCommand(draft.command, seats));
    } catch (exception) {
      setError(exception.message);
    }
  }, [draft.command, seats, busy, consumeCommand, hasHeld, pending, unconfirmedHold, hold]);

  async function release(discard = false) {
    if (!hasHeld || pending || !startOperation()) return;
    try {
      await api.post('/ai/booking/release', {
        showtime_id: showtimeId, seat_ids: held.map(seat => seat.seat_id),
        hold_token: held[0].hold_token,
        ...(held[0]?.hold_expired_at ? { hold_expired_at: held[0].hold_expired_at } : {}),
      }, { timeout: 9000 });
      if (!mounted.current) return;
      if (discard) onDiscard();
      else {
        onSeatIds([], null);
        setQuantities({});
        setChoosingFood(false);
        refresh();
      }
    } catch (exception) {
      if (!mounted.current) return;
      setError(errorText(exception, 'Chưa xác minh được việc trả ghế.'));
      refresh();
    } finally { finishOperation(); }
  }

  let preview = null;
  if (hasActiveHold && (!choosingFood || items)) {
    try { preview = checkoutPayload(showtimeId, held, choosingFood ? items : [], quantities); }
    catch { /* A missing or invalid price keeps checkout unavailable. */ }
  }

  async function checkout() {
    if ((!pending && !preview) || !startOperation()) return;
    setCheckoutConflict(false);
    const seatIds = pending?.payload?.seats?.map(seat => seat.seat_id) || held.map(seat => seat.seat_id);
    const holdExpiredAt = held[0]?.hold_expired_at || draft.holdExpiredAt || '';
    const holdToken = held[0]?.hold_token || draft.holdToken || '';
    const scope = pending?.scope || orderScope(userId, showtimeId, seatIds, holdExpiredAt, holdToken);
    let attempt = pending;
    try {
      if (!attempt) {
        onSeatIds(seatIds, holdExpiredAt || null, holdToken || null);
        attempt = { ...saveAttempt(sessionStorage, scope, preview, crypto.randomUUID()), scope };
      }
      setPending(attempt);
      const { data } = await api.post('/ai/booking/checkout', attempt.payload, {
        headers: { 'Idempotency-Key': attempt.key }, timeout: 18000,
      });
      if (!mounted.current || getCurrentUser()?.id !== userId) return;
      sessionStorage.removeItem(scope);
      onDiscard();
      navigate(`/payment/${data.bookingId}`);
    } catch (exception) {
      if (!mounted.current) return;
      setError(errorText(exception, 'Chưa nhận được kết quả tạo đơn. Hãy thử lại yêu cầu này.'));
      if ([400, 404, 409, 422].includes(exception.response?.status) && exception.response?.data?.detail?.code !== 'SEAT_LOCK_BUSY') {
        setCheckoutConflict(exception.response.status === 409);
        sessionStorage.removeItem(scope);
        setPending(null);
        refresh();
      }
    } finally { finishOperation(); }
  }

  return <section ref={bookingPanel} className="assistant-booking" aria-label="Đặt vé trong chat">
    <h3>{show?.film_title || 'Đặt vé trong chat'}</h3>
    {show && <p>{[show.theater_name, show.room_name, formatDate(show.show_date), formatTime(show.start_time)].filter(Boolean).join(' · ')}</p>}
    {error && <p className="assistant-error" role="alert">{error}</p>}
    {checkoutConflict && <Link className="assistant-direct-link" to="/user-info">Xem đơn của tôi</Link>}
    {pending ? <>
      <p role="status">Đang xác minh yêu cầu tạo đơn trước đó. Tổng đã xác nhận {formatAmount(pending.payload.total_amount)}.</p>
      <button type="button" className="assistant-primary" disabled={busy} onClick={checkout}>Thử lại tạo đơn</button>
    </> : loadError ? <>
      <p role="alert">Chưa tải được suất và ghế.</p>
      <button type="button" className="assistant-direct-link" onClick={refresh}>Tải lại</button>
      <button type="button" className="assistant-direct-link" onClick={onDiscard}>Đóng bước đặt vé</button>
    </> : !seats ? <p role="status">Đang tải ghế…</p> : unconfirmedHold ? <>
      <p className="assistant-error" role="alert">Chưa xác minh được kết quả giữ ghế. Hãy cập nhật ghế trước khi chọn lại.</p>
      <button type="button" className="assistant-direct-link" onClick={() => {
        setUnconfirmedHold(false);
        refresh();
      }}>Cập nhật ghế</button>
      <button type="button" className="assistant-direct-link" onClick={onDiscard}>Đóng bước đặt vé</button>
    </> : hasHeld ? <>
      <p>Ghế đang giữ {held.map(seat => seat.seat_name).join(', ')} · Tiền vé {formatAmount(held.reduce((total, seat) => total + Number(seat.price), 0))}</p>
      {seconds > 0 ? <p>Còn {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, '0')} giữ ghế</p> : <p role="status">Ghế đã hết hạn. Hãy cập nhật để chọn lại.</p>}
      {hasActiveHold && choosingFood && <>
        <h4>Bỏng, nước và combo</h4>
        {menuError ? <><p role="alert">Chưa tải được thực đơn. Bạn có thể tải lại hoặc quay lại để thanh toán tiền vé.</p>
          <button type="button" className="assistant-direct-link" onClick={refresh}>Tải lại thực đơn</button>
        </> : !items && <p role="status">Đang tải thực đơn…</p>}
        {items?.map(item => <div className="assistant-booking-food" key={item.id}>
          <span>{item.name} · {formatAmount(item.price)}</span>
          <div className="assistant-booking-actions">
            <button type="button" className="assistant-direct-link" aria-label={`Bớt ${item.name}`} disabled={busy || !quantities[item.id]}
              onClick={() => setQuantities(old => ({ ...old, [item.id]: old[item.id] - 1 }))}>−</button>
            <span>{quantities[item.id] || 0}</span>
            <button type="button" className="assistant-direct-link" aria-label={`Thêm ${item.name}`} disabled={busy || quantities[item.id] >= 20}
              onClick={() => setQuantities(old => ({ ...old, [item.id]: (old[item.id] || 0) + 1 }))}>+</button>
          </div>
        </div>)}
        {preview && <p><span>Tiền món {formatAmount(Number(preview.total_amount) - preview.seats.reduce((total, seat) => total + Number(seat.price), 0))}</span> · <strong>Tổng {formatAmount(preview.total_amount)}</strong></p>}
      </>}
      {hasActiveHold && <div className="assistant-booking-actions">
        <button type="button" className="assistant-primary" onClick={checkout} disabled={busy || !preview}>
          {choosingFood ? 'Xác nhận đặt vé' : 'Thanh toán'}
        </button>
        <button type="button" className="assistant-direct-link" onClick={() => {
          setItems(null);
          setMenuError(false);
          setChoosingFood(value => !value);
        }} disabled={busy}>
          {choosingFood ? 'Quay lại' : 'Chọn đồ ăn'}
        </button>
      </div>}
      <div className="assistant-booking-actions">
        <button type="button" className="assistant-direct-link" onClick={() => hasActiveHold ? release() : refresh()} disabled={busy}>
          {hasActiveHold ? 'Đổi ghế' : 'Cập nhật ghế'}
        </button>
        {seconds > 0 && <button type="button" className="assistant-direct-link" onClick={() => release(true)} disabled={busy}>Hủy giữ ghế</button>}
        {(seconds === 0 || checkoutConflict) && <button type="button" className="assistant-direct-link" onClick={onDiscard} disabled={busy}>Đóng bước đặt vé</button>}
      </div>
    </> : <>
      {busy ? <p role="status">Đang giữ ghế…</p> :
        <p>
          Còn {seats.filter(seat => seat.status === 'AVAILABLE').length} ghế trống · Đã chọn {selected.length} ghế
          {draft.partySize ? ` · yêu cầu ban đầu ${draft.partySize} vé` : ''}.
          {' '}Gõ “ghế” kèm mã trên sơ đồ để giữ ngay.
        </p>}
      <SeatMap seats={seats} selectedSeatIds={selected} disabled={busy} maxSelected={20}
        onSelect={seat => setSelected(old => old.includes(seat.seat_id) ? old.filter(id => id !== seat.seat_id) : [...old, seat.seat_id])} />
      <div className="assistant-booking-actions">
        <button type="button" className="assistant-primary" onClick={() => hold(selected)} disabled={busy || !selected.length}>Giữ ghế</button>
        <button type="button" className="assistant-direct-link" onClick={onDiscard} disabled={busy}>Đóng bước đặt vé</button>
      </div>
    </>}
  </section>;
}
