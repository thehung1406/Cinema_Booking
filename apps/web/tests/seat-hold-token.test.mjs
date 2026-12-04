import assert from 'node:assert/strict';
import { test } from 'node:test';
import { checkoutPayload } from '../src/services/chatBooking.js';
import { attemptScope } from '../src/services/checkoutAttempt.js';

const token = '00000000-0000-0000-0000-000000000001';
test('checkout carries one server-issued hold token for the whole group', () => {
  const seats = [{ seat_id: 1, price: '75000.00', hold_token: token }];
  assert.equal(checkoutPayload(1, seats, [], {}).hold_token, token);
  assert.throws(() => checkoutPayload(1, [{ ...seats[0], hold_token: null }], [], {}));
  assert.throws(() => checkoutPayload(1, [...seats, { seat_id: 2, price: '75000.00', hold_token: 'different' }], [], {}));
});

test('different hold tokens never reuse a stored checkout attempt', () => {
  assert.notEqual(attemptScope(1, 1, [1], '2030-01-01T00:00:00Z', token),
    attemptScope(1, 1, [1], '2030-01-01T00:00:00Z', 'another-token'));
});
