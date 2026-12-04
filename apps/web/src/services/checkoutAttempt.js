// Keep the same body/key when a response is lost, including across page reloads.
export function attemptScope(userId, showtimeId, seatIds, holdExpiredAt = "", holdToken = "") {
  const parsed = holdExpiredAt ? Date.parse(holdExpiredAt) : NaN;
  const exp = holdExpiredAt ? (Number.isFinite(parsed) ? parsed : String(holdExpiredAt)) : "";
  return `checkout:${userId}:${showtimeId}:${[...seatIds].sort((a, b) => a - b).join(",")}:${exp}${holdToken ? `:${holdToken}` : ""}`;
}

export function readAttempt(storage, scope) {
  try {
    const item = JSON.parse(storage.getItem(scope));
    return item?.key && item?.payload ? item : null;
  } catch { return null; }
}

export function saveAttempt(storage, scope, payload, key) {
  const existing = readAttempt(storage, scope);
  if (existing) return existing;
  const item = { key, payload };
  try { storage.setItem(scope, JSON.stringify(item)); } catch { /* Keep this attempt in component state when storage is unavailable. */ }
  return item;
}
