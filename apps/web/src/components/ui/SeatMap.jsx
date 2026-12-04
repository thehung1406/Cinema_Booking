import { formatCurrency, formatSeatType } from '../../utils/formatters';

export default function SeatMap({ seats, selectedSeatIds, onSelect, disabled = false, busySeatId = null, maxSelected = Infinity }) {
  const rows = [...new Set(seats.map(seat => seat.seat_name?.match(/^[^0-9]+/)?.[0]).filter(Boolean))].sort();
  return <div className="min-w-0">
    <div className="screen">Màn hình</div>
    {!seats.length ? <p role="status">Chưa có sơ đồ ghế cho suất chiếu này.</p> :
      <div className="seat-scroll" role="region" aria-label="Sơ đồ ghế có thể cuộn ngang" tabIndex={0}>
        <div className="seat-map">
          {rows.map(row => <div key={row} className="flex gap-2 items-center" role="group" aria-label={`Hàng ${row}`}>
            <span className="w-6 text-sm font-bold shrink-0" aria-hidden="true">{row}</span>
            {seats.filter(seat => seat.seat_name?.match(/^[^0-9]+/)?.[0] === row)
              .sort((a, b) => parseInt(a.seat_name.replace(row, '')) - parseInt(b.seat_name.replace(row, '')))
              .map(seat => {
                const selected = selectedSeatIds.includes(seat.seat_id);
                const booked = ['BOOKED', 'UNAVAILABLE'].includes(seat.status);
                const held = seat.status === 'HOLD' && !selected;
                const type = seat.seat_type?.toLowerCase();
                const state = booked ? 'Đã đặt' : selected ? 'Đang chọn' : held ? 'Đang giữ'
                  : seat.status === 'AVAILABLE' ? 'Trống' : 'Không khả dụng';
                const style = booked ? 'seat-booked' : selected ? 'seat-selected' : held ? 'seat-held'
                  : ['vip', 'premium'].includes(type) ? 'seat-vip' : type === 'couple' ? 'seat-couple' : 'seat-standard';
                return <button type="button" key={seat.seat_id} className={`seat ${style}`}
                  aria-pressed={selected} aria-busy={busySeatId === seat.seat_id || undefined}
                  aria-label={`Ghế ${seat.seat_name}, ${formatSeatType(seat.seat_type)}, ${formatCurrency(seat.price)}, ${state}`}
                  title={`${formatSeatType(seat.seat_type)} · ${formatCurrency(seat.price)} · ${state}`}
                  disabled={disabled || busySeatId !== null || booked || held || (!selected && seat.status !== 'AVAILABLE')
                    || (!selected && selectedSeatIds.length >= maxSelected)}
                  onClick={() => onSelect(seat)}>{busySeatId === seat.seat_id ? '…' : seat.seat_name}</button>;
              })}
            <span className="w-6 text-sm font-bold shrink-0" aria-hidden="true">{row}</span>
          </div>)}
        </div>
      </div>}
    <div className="flex flex-wrap justify-center gap-x-5 gap-y-3 mt-6">
      {[
        ['seat-standard', 'Trống / Thường'], ['seat-vip', 'Trống / VIP'], ['seat-couple', 'Trống / Đôi'],
        ['seat-selected', 'Đang chọn'], ['seat-held', 'Đang giữ'], ['seat-booked', 'Đã đặt'],
      ].map(([style, label]) => <div className="flex items-center gap-2 text-xs" key={label}>
        <span className={`seat ${style} !w-4 !h-4`} aria-hidden="true" />{label}
      </div>)}
    </div>
  </div>;
}
