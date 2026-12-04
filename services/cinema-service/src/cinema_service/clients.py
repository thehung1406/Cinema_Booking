
import httpx
from anyio import fail_after, from_thread

from . import price_deadline


class RemoteFailure(Exception):
    def __init__(self, status, message="Dịch vụ phụ thuộc chưa sẵn sàng"):
        self.status = status
        super().__init__(message)


class Clients:
    def __init__(self, settings, http, *, price_http=None):
        self.settings, self.http, self.price_http = settings, http, price_http

    async def _price_request(self, method, url, options):
        with fail_after(price_deadline.remaining()):
            return await self.price_http.request(method, url, **options)

    def call(self, origin, method, path, **kwargs):
        if len(self.settings.service_key) < 32: raise RemoteFailure(503)
        try:
            budget = price_deadline.remaining()
            options = dict(
                headers={"X-Service-Key": self.settings.service_key},
                timeout=5,
                follow_redirects=False,
                **kwargs,
            )
            if budget is not None and self.price_http is not None:
                response = from_thread.run(self._price_request, method, origin + path, options)
            else:
                response = self.http.request(method, origin + path, **options)
            data = response.json()
            if response.status_code != 200:
                message = data.get("detail") if isinstance(data, dict) else None
                if message is None:
                    message = "Dịch vụ phụ thuộc từ chối thao tác"
                raise RemoteFailure(response.status_code, message if isinstance(message,str) else "Dữ liệu không hợp lệ")
            return data
        except TimeoutError as exc:
            raise price_deadline.Expired() from exc
        except (httpx.RequestError, ValueError) as exc:
            raise RemoteFailure(503) from exc

    def booking(self, method, path, **kwargs):
        data = self.call(self.settings.booking_origin, method, "/internal/v1/sales"+path, **kwargs)
        if not isinstance(data, dict):
            raise RemoteFailure(503, "Phản hồi bán vé Booking không hợp lệ")
        return data

    def catalog(self, method, path, **kwargs):
        return self.call(self.settings.catalog_origin, method, "/internal/v1"+path, **kwargs)

    def sync_seat_inventory(self, config):
        result = self.booking('PUT', f'/{config.showtime_id}/seat-inventory', json=config.model_dump(mode='json'))
        if (type(result.get('showtime_id')) is not int or result['showtime_id'] != config.showtime_id
            or type(result.get('seat_count')) is not int or result['seat_count'] != len(config.seats)
            or result.get('configuration_digest') != config.digest()):
            raise RemoteFailure(503, 'Booking chưa xác nhận đủ dữ liệu ghế')
        return result

    def state(self, show_id, seat_id=None):
        params = {'seat_id':seat_id} if seat_id is not None else {}
        data = self.booking('GET', f'/{show_id}/state', params=params)
        counts=('live_holds','pending_bookings','bookings','seat_references')
        booked=data.get('booked_seat_ids')
        if any(type(data.get(k)) is not int or data[k]<0 for k in counts) or not isinstance(booked,list) or any(type(i) is not int or i<1 for i in booked):
            raise RemoteFailure(503,'Thiếu trạng thái xử lý hold/đơn')
        return data
