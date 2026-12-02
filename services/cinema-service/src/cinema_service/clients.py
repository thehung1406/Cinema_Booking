from re import fullmatch

import httpx
from anyio import fail_after, from_thread

from . import price_deadline
from .contracts import SalesSnapshot, normalize_snapshot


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

    def close(self, show_id, epoch):
        data = self.booking("POST", f"/{show_id}/close", json={"epoch":epoch})
        if data.get("epoch") != epoch or data.get("is_open") is not False: raise RemoteFailure(503,"Chưa xác nhận đóng bán")
        return data

    def state(self, show_id, seat_id=None):
        params = {"seat_id":seat_id} if seat_id is not None else {}
        data = self.booking("GET", f"/{show_id}/state", params=params)
        counts = ("epoch", "live_holds", "pending_bookings", "bookings", "seat_references")
        version = data.get("sales_version")
        digest = data.get("digest")
        booked = data.get("booked_seat_ids", [])
        if (
            "sales_version" not in data
            or type(data.get("is_open")) is not bool
            or any(type(data.get(key)) is not int or data[key] < 0 for key in counts)
            or (version is not None and (type(version) is not int or version < 1))
            or (digest is not None and (not isinstance(digest, str) or not fullmatch("[a-f0-9]{64}", digest)))
            or not isinstance(booked, list)
            or any(type(seat_id) is not int or seat_id < 1 for seat_id in booked)
        ):
            raise RemoteFailure(503,"Thiếu trạng thái xử lý hold/đơn")
        return data

    def install(self, snapshot, epoch):
        snapshot = SalesSnapshot.model_validate(normalize_snapshot(snapshot))
        digest = snapshot.digest()
        data = self.booking("POST", f"/{snapshot.showtime_id}/import", json={"epoch":epoch,"snapshot":snapshot.model_dump(mode="json"),"digest":digest})
        if data.get("showtime_id") != snapshot.showtime_id or data.get("acknowledged") is not True or data.get("digest") != digest or data.get("sales_version") != snapshot.sales_version or data.get("epoch") != epoch:
            raise RemoteFailure(503,"Chưa nhận đủ ACK cấu hình bán vé")
        return data

    def open(self, snapshot, epoch, *, digest=None):
        snapshot = SalesSnapshot.model_validate(normalize_snapshot(snapshot))
        expected_digest = digest or snapshot.digest()
        data = self.booking("POST", f"/{snapshot.showtime_id}/open", json={"epoch":epoch,"sales_version":snapshot.sales_version,"digest":expected_digest})
        if data.get("sales_version") != snapshot.sales_version or data.get("is_open") is not True or data.get("digest") != expected_digest or data.get("epoch") != epoch:
            raise RemoteFailure(503,"Chưa xác nhận mở bán")
        return data
