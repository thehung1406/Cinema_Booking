const ORDINALS = ['nhat', 'hai', 'ba', 'tu', 'nam', 'sau', 'bay', 'tam', 'chin', 'muoi'];

export function bookingCommand(message) {
  const text = message.normalize('NFD').replace(/\p{M}/gu, '').replace(/đ/gi, 'd').trim().toLowerCase();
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
  const lastAssistant = messages.findLast(message => message.role === 'assistant');
  const awaitingClarification = lastAssistant?.status === 'needs_clarification' || Boolean(lastAssistant?.missing_fields?.length);
  return !(awaitingClarification && !command.seatNames.length);
}

export function showtimeAtOrdinal(messages, ordinal) {
  const latest = messages.findLast(message => message.showtime_options || message.cards?.length
    || message.tool === 'get_showtimes' || message.tool === 'react_lookup');
  if (latest?.tool !== 'get_showtimes' && latest?.tool !== 'react_lookup') {
    return latest?.cards?.[ordinal - 1];
  }

  const showtimeIds = new Set();
  for (const source of latest.sources || []) {
    const match = /^showtime:([1-9]\d*)$/.exec(source.id);
    if (!match || source.url !== `/seat-selection/${match[1]}`) continue;
    const id = Number(match[1]);
    if (Number.isSafeInteger(id)) showtimeIds.add(id);
  }
  const showtimeId = [...showtimeIds][ordinal - 1];
  if (showtimeId !== undefined) return { showtime_id: showtimeId, party_size: latest.context?.party_size };
}

export function showtimeAtClock(messages, clock) {
  const latest = messages.findLast(message => message.showtime_options || message.cards?.length
    || message.tool === 'get_showtimes' || message.tool === 'react_lookup');
  const choices = latest?.tool === 'get_showtimes' || latest?.tool === 'react_lookup'
    ? (latest.sources || []).flatMap(source => {
      const id = /^showtime:([1-9]\d*)$/.exec(source.id);
      const time = /^Suất ((?:[01]\d|2[0-3]):[0-5]\d)$/.exec(source.title);
      if (!id || !time || time[1] !== clock || source.url !== `/seat-selection/${id[1]}`) return [];
      return [{ showtime_id: Number(id[1]), party_size: latest.context?.party_size }];
    })
    : (latest?.cards || []).filter(card => /^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?$/.test(card.start_time)
      && card.start_time.slice(0, 5) === clock && card.url === `/seat-selection/${card.showtime_id}`);
  const unique = new Map(choices.filter(card => Number.isSafeInteger(card.showtime_id) && card.showtime_id > 0)
    .map(card => [card.showtime_id, card]));
  if (unique.size === 1) return unique.values().next().value;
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
