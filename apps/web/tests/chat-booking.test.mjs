import assert from 'node:assert/strict';
import { test } from 'node:test';
import { attemptScope } from '../src/services/checkoutAttempt.js';
import { bookingCommand, checkoutPayload, seatIdsForCommand, shouldInterceptBookingCommand, showtimeAtClock,
  seatMapTarget, showtimeAtOrdinal } from '../src/services/chatBooking.js';

test('recognizes ordinal and seat commands without intercepting general questions', () => {
  assert.deepEqual(bookingCommand('Suất thứ hai, ghế a5 A6'), { ordinal: 2, seatNames: ['A5', 'A6'] });
  assert.deepEqual(bookingCommand('suất thứ 2'), { ordinal: 2, seatNames: [] });
  assert.deepEqual(bookingCommand('Ghế A5, A6'), { ordinal: null, seatNames: ['A5', 'A6'] });
  assert.equal(bookingCommand('Ghế A5 có giá bao nhiêu?'), null);
  assert.equal(bookingCommand('Xác nhận đặt vé'), null);
});

test('recognizes an explicit clock selection without capturing schedule or price questions', () => {
  for (const message of ['tôi muốn xem suất 10 giờ', 'Mình chọn suất 10:00', 'suất 10h nhé']) {
    assert.deepEqual(bookingCommand(message), { ordinal: null, clock: '10:00', seatNames: [] });
  }
  assert.deepEqual(bookingCommand('Chọn suất 14h30'), { ordinal: null, clock: '14:30', seatNames: [] });
  for (const message of ['Giá vé suất 10 giờ', 'Suất 10 giờ còn ghế không?', 'Lịch chiếu sau 10 giờ',
    'Tôi muốn xem sau 10 giờ', 'Chọn suất 25 giờ', 'Chọn suất 10:70', 'Chọn suất 10 giờ ngày mai']) {
    assert.equal(bookingCommand(message), null, message);
  }
});

const schedule = {
  role: 'assistant', tool: 'get_showtimes', context: { party_size: 2 }, sources: [
    { id: 'showtime:80', title: 'Suất 10:00', url: '/seat-selection/80' },
    { id: 'showtime:83', title: 'Suất 14:00', url: '/seat-selection/83' },
  ],
};

test('seat map requests open a picker without selecting or holding any seats', () => {
  for (const message of ['đưa tôi danh sách ghế để tôi chonk', 'Cho tôi xem danh sách ghế để tôi chọn',
    'Xem sơ đồ ghế', 'Cho mình chọn ghế nhé!', 'hien thi ghe trong', 'Tôi muốn chọn ghế', 'Sơ đồ ghế suất này',
    'Hiển thị danh sách ghế cho tôi chọn', 'Mở sơ đồ ghế cho tôi với']) {
    assert.deepEqual(bookingCommand(message), { seatMap: true, ordinal: null, seatNames: [] }, message);
  }
  assert.equal(bookingCommand('Cho xem sơ đồ ghế suất 19h30').clock, '19:30');
  assert.equal(bookingCommand('Xem danh sách ghế suất thứ hai').ordinal, 2);
  for (const message of ['Còn bao nhiêu ghế?', 'Giá ghế VIP?', 'Cách chọn ghế', 'Không muốn chọn ghế',
    'Sơ đồ ghế của rạp khác ngày mai', 'Chọn ghế A5 giúp tôi', 'Cho xem sơ đồ ghế suất thứ hai, ghế A5']) {
    assert.equal(bookingCommand(message), null, message);
  }
});

test('the current seat map uses one unambiguous showtime and respects changed filters', () => {
  const context = { showtime_id: 310, party_size: 2, film_id: 1 };
  const availability = { role: 'assistant', status: 'ok', context, tool: 'get_seat_availability',
    sources: [{ id: 'seats:310', kind: 'live', url: '/seat-selection/310' }] };
  assert.deepEqual(seatMapTarget(availability, context), { showtime_id: 310, party_size: 2 });
  assert.equal(seatMapTarget({ ...availability, sources: [] }, context).showtime_id, 310);
  assert.equal(seatMapTarget(availability, { ...context, film_id: 2, showtime_id: null }), undefined);
  assert.equal(seatMapTarget({ ...availability, status: 'needs_clarification' }, context), undefined);
  assert.equal(seatMapTarget({ ...availability, sources: [{ id: 'seats:310', url: '/seat-selection/999' }] }, context), undefined);
  assert.equal(seatMapTarget({ ...availability, sources: [...availability.sources,
    { id: 'seats:311', kind: 'live', url: '/seat-selection/311' }] }, context), undefined);
  assert.equal(seatMapTarget({ ...availability, sources: [
    { id: 'price:1', url: '/seat-selection/311' }, { id: 'price:2', url: '/seat-selection/310' }] }, context), undefined);
  assert.equal(seatMapTarget(schedule, {}), undefined);
  assert.equal(seatMapTarget({ ...schedule, sources: schedule.sources.slice(0, 1) }, schedule.context).showtime_id, 80);
  const card = { showtime_id: 11, url: '/seat-selection/11', party_size: 3 };
  assert.equal(seatMapTarget({ cards: [card] }, {}), card);
  assert.equal(seatMapTarget({ cards: [card], has_more: true }, {}), undefined);
});

test('multi-step lookups keep schedule choices for clock and ordinal selection', () => {
  const mixed = { ...schedule, tool: 'get_seat_availability', showtime_options: true };
  assert.equal(showtimeAtOrdinal([mixed], 2).showtime_id, 83);
  assert.equal(showtimeAtClock([mixed], '10:00').showtime_id, 80);
});

test('selects the clock from owner showtime sources rather than generated prose', () => {
  const messages = [schedule, { role: 'user', answer: 'tôi muốn xem suất 10 giờ' }];
  assert.deepEqual(showtimeAtClock(messages, '10:00'), { showtime_id: 80, party_size: 2 });
  assert.deepEqual(showtimeAtClock(messages, '14:00'), { showtime_id: 83, party_size: 2 });
  assert.equal(showtimeAtClock(messages, '20:00'), undefined);
});

test('clock selection uses the latest list and normalizes recommendation card times', () => {
  const card = { showtime_id: 90, start_time: '10:00:00', party_size: 3, url: '/seat-selection/90' };
  assert.deepEqual(showtimeAtClock([schedule, { cards: [card] }], '10:00'), card);
  assert.equal(showtimeAtClock([schedule, { showtime_options: true, cards: [] }], '10:00'), undefined);
});

test('ambiguous clocks and invalid source links cannot choose a showtime', () => {
  const ambiguous = { ...schedule, sources: [...schedule.sources,
    { id: 'showtime:85', title: 'Suất 10:00', url: '/seat-selection/85' }] };
  assert.equal(showtimeAtClock([ambiguous], '10:00'), undefined);
  const invalid = { ...schedule, sources: [{ id: 'showtime:80', title: 'Suất 10:00', url: '/seat-selection/999' }] };
  assert.equal(showtimeAtClock([invalid], '10:00'), undefined);
});

test('resolves seat names only to available seats of the selected showtime', () => {
  const seats = [
    { seat_id: 4, seat_name: 'A5', status: 'AVAILABLE' },
    { seat_id: 6, seat_name: 'A6', status: 'BOOKED' },
  ];
  assert.deepEqual(seatIdsForCommand(['A5'], seats), [4]);
  assert.throws(() => seatIdsForCommand(['A5', 'A5'], seats));
  assert.throws(() => seatIdsForCommand(['A6'], seats));
  assert.throws(() => seatIdsForCommand(['A7'], seats));
});

test('checkout uses cents and an empty item list when food is skipped', () => {
  const hold_token = '00000000-0000-0000-0000-000000000001';
  const seats = [{ seat_id: 1, price: '10.20', hold_token }, { seat_id: 2, price: 20.35, hold_token }];
  const body = checkoutPayload(11, seats, [{ id: 3, price: '5.15' }], { 3: 2 });
  assert.deepEqual(body, {
    showtime_id: 11, hold_token, total_amount: '40.85',
    seats: [{ seat_id: 1, price: '10.20' }, { seat_id: 2, price: '20.35' }],
    food_items: [{ food_item_id: 3, quantity: 2 }],
  });
  assert.equal(checkoutPayload(11, seats, [], {}).total_amount, '30.55');
});

test('does not intercept clock or ordinal commands while AI awaits clarification', () => {
  const clarification = { role: 'assistant', status: 'needs_clarification', missing_fields: ['showtime_id'] };
  assert.equal(shouldInterceptBookingCommand([schedule, clarification], bookingCommand('suất 14h')), false);
  assert.equal(shouldInterceptBookingCommand([schedule, clarification], bookingCommand('suất thứ 1')), false);
  assert.equal(shouldInterceptBookingCommand([schedule], bookingCommand('suất 14h')), true);
  assert.equal(shouldInterceptBookingCommand([schedule, clarification], bookingCommand('Ghế A5')), true);
});

test('attemptScope isolates checkout attempts by hold expiry timestamp', () => {
  const first = attemptScope(7, 11, [5, 4], '2026-12-01T15:00:00Z');
  const equivalent = attemptScope(7, 11, [4, 5], '2026-12-01T15:00:00+00:00');
  const nextHold = attemptScope(7, 11, [4, 5], '2026-12-01T15:10:00Z');
  assert.equal(first, equivalent);
  assert.notEqual(first, nextHold);
});
