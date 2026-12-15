const ORDINALS = ['nhat', 'hai', 'ba', 'tu', 'nam', 'sau', 'bay', 'tam', 'chin', 'muoi'];

// Only handle direct requests locally. Leave questions about pricing, policy or a new date to chat.
function seatMapCommand(text) {
  const request = text.replace(/\s+/g, ' ').replace(/[.!?]+$/, '').replace(/ (?:nhe|nha|a|di|voi|duoc khong)$/, '')
    .replace(/^(?:ban |lam on |vui long )?(?:(?:dua|cho|gui) )?(?:(?:toi|minh|em) )?(?:muon |can )?/, '')
    .replace(/^(mo|xem|hien thi) (?:cho |giup )?(?:toi|minh|em) /, '$1 ')
    .replace(/ (?:cho|giup) (?:toi|minh|em)$/, '')
    .replace(/ (?:de|cho) (?:(?:toi|minh|em) )?chon\w?(?: ghe)?$/, '');
  const match = /^(?:(?:xem |mo |hien thi |lay )?(?:danh sach|so do|ban do|vi tri) (?:cac )?ghe|(?:xem|hien thi|chon) ghe)(?: (?:con )?trong)?(?: (?:cua |cho )?(suat .+))?$/.exec(request);
  if (!match) return null;
  if (!match[1] || /^suat (?:chieu )?(?:nay|do)$/.test(match[1])) {
    return { seatMap: true, ordinal: null, seatNames: [] };
  }
  const selection = showtimeCommand(match[1]);
  return selection && !selection.seatNames.length ? { ...selection, seatMap: true } : null;
}

export function bookingCommand(message) {
  const text = message.normalize('NFD').replace(/\p{M}/gu, '').replace(/đ/gi, 'd').trim().toLowerCase();
  return showtimeCommand(text) || seatMapCommand(text);
}

function showtimeCommand(text) {
  const clock = /^(?:(?:toi|minh|em)\s+)?(?:(?:muon\s+)?(?:xem|chon|lay|dat)(?:\s+ve)?\s+)?suat(?:\s+chieu)?\s+(\d{1,2})(?::(\d{2})|\s*(?:h|gio)(?:\s*(\d{2}))?)(?:\s+(?:nhe|nha|a))?[.!]?$/.exec(text);
  if (clock) {
    const hour = Number(clock[1]), minute = Number(clock[2] || clock[3] || 0);
    if (hour > 23 || minute > 59) return null;
    return { ordinal: null, clock: `${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')}`, seatNames: [] };
  }
  const match = /^(?:suat\s+thu\s+(\d{1,2}|nhat|hai|ba|tu|bon|nam|sau|bay|tam|chin|muoi))?(?:\s*[,;]?\s*ghe\s+([a-z]+\d+(?:[\s,]+[a-z]+\d+)*))?[.!]?$/.exec(text);
  if (!match || (!match[1] && !match[2])) return null;
  const ordinal = match[1] ? (/^\d+$/.test(match[1]) ? Number(match[1]) : ORDINALS.indexOf(match[1] === 'bon' ? 'tu' : match[1]) + 1) : null;
  return { ordinal, seatNames: match[2]?.toUpperCase().split(/[\s,]+/) || [] };
}

export function shouldInterceptBookingCommand(messages, command) {
  if (!command) return false;
  if (command.seatMap) return true;
  const lastAssistant = messages.findLast(message => message.role === 'assistant');
  const awaitingClarification = lastAssistant?.status === 'needs_clarification' || Boolean(lastAssistant?.missing_fields?.length);
  return !(awaitingClarification && !command.seatNames.length);
}

function latestSchedule(messages) {
  return messages.findLast(message => message.showtime_options || message.cards?.length
    || message.tool === 'get_showtimes' || message.tool === 'react_lookup');
}

function sourceShowtime(source, prefix) {
  const id = Number(String(source.id).split(':')[1]);
  return Number.isSafeInteger(id) && id > 0 && source.id === prefix + ':' + id
    && source.url === '/seat-selection/' + id ? id : undefined;
}

function scheduleChoices(message, clock) {
  if (message?.cards?.length) {
    return message.cards.filter(card => Number.isSafeInteger(card.showtime_id) && card.showtime_id > 0
      && card.url === '/seat-selection/' + card.showtime_id
      && (!clock || (/^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?$/.test(card.start_time)
        && card.start_time.slice(0, 5) === clock)));
  }
  const ids = new Set();
  for (const source of message?.sources || []) {
    const id = sourceShowtime(source, 'showtime');
    if (id && (!clock || source.title === 'Suất ' + clock)) ids.add(id);
  }
  return [...ids].map(showtime_id => ({ showtime_id, party_size: message.context?.party_size }));
}

export function showtimeAtOrdinal(messages, ordinal) {
  return scheduleChoices(latestSchedule(messages))[ordinal - 1];
}

export function showtimeAtClock(messages, clock) {
  const choices = scheduleChoices(latestSchedule(messages), clock);
  if (choices.length === 1) return choices[0];
}

export function seatMapTarget(message, context = {}) {
  if (!message || (message.status && message.status !== 'ok') || message.missing_fields?.length) return;
  if (['film_id', 'theater_id', 'show_date', 'showtime_id'].some(key =>
    (message.context?.[key] ?? null) !== (context[key] ?? null))) return;

  // A comparison can leave the last tool's ID in context. Never treat it as a selection.
  const seats = (message.sources || []).filter(source => /^seats:/.test(source.id));
  const choices = scheduleChoices(message);
  if (seats.length > 1 || choices.length > 1 || message.has_more) return;
  const id = context.showtime_id;
  if (message.sources?.some(s => /^price:/.test(s.id) && s.url !== '/seat-selection/' + id)) return;
  if (seats.length && (!id || sourceShowtime(seats[0], 'seats') !== id)) return;
  if (choices.length) return !id || choices[0].showtime_id === id ? choices[0] : undefined;
  if (!seats.length && (message.showtime_options || message.cards?.length || message.tool === 'get_showtimes')) return;
  if (Number.isSafeInteger(id) && id > 0) return { showtime_id: id, party_size: context.party_size };
}

export function seatIdsForCommand(names, seats) {
  if (names.length > 20 || new Set(names).size !== names.length) throw new Error('Hãy chọn tối đa 20 ghế và chỉ nhập mỗi ghế một lần.');
  return names.map(name => {
    const matches = seats.filter(seat => seat.seat_name.toUpperCase() === name);
    if (matches.length !== 1 || matches[0].status !== 'AVAILABLE') throw new Error(`Ghế ${name} không có hoặc không còn trống. Hãy chọn lại.`);
    return matches[0].seat_id;
  });
}

export function checkoutPayload(showtimeId, seats, items, quantities) {
  const holdToken = seats[0]?.hold_token;
  if (!holdToken || seats.some(seat => seat.hold_token !== holdToken)) {
    throw new Error('Chưa xác minh được lượt giữ ghế. Hãy tải lại danh sách ghế.');
  }
  const cents = price => {
    if (!/^\d{1,10}(?:\.\d{1,2})?$/.test(String(price))) throw new Error('Chưa xác minh được giá. Hãy tải lại dữ liệu.');
    return Math.round(Number(price) * 100);
  };
  let total = 0;
  const seatLines = seats.map(seat => {
    const price = cents(seat.price);
    total += price;
    return { seat_id: seat.seat_id, price: (price / 100).toFixed(2) };
  });
  const food = items.filter(item => quantities[item.id] > 0).map(item => {
    total += cents(item.price) * quantities[item.id];
    return { food_item_id: item.id, quantity: quantities[item.id] };
  });
  return {
    showtime_id: showtimeId, hold_token: holdToken, seats: seatLines,
    food_items: food, total_amount: (total / 100).toFixed(2),
  };
}
