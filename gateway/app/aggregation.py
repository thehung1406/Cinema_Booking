"""Preserve the admin reference and report contracts while owners authorize their parts."""
import asyncio
import csv
from datetime import date, datetime, timezone
from decimal import Decimal
import io

import httpx
from pydantic import BaseModel, Field, ValidationError, model_validator
from starlette.responses import JSONResponse, Response

from .proxy import filtered_headers

REPORT_OWNERS = ("identity", "booking", "cinema", "catalog", "review")
REVIEW_FILM_BATCH_SIZE = 10_000
_ZERO_SENTIMENTS = {"positive": 0, "neutral": 0, "negative": 0, "total": 0, "pending": 0, "coverage": 0}


class ReportFilters(BaseModel):
    start_date: date
    end_date: date
    film_id: int | None = Field(default=None, gt=0)
    theater_id: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def dates(self):
        if self.end_date < self.start_date or (self.end_date - self.start_date).days > 366:
            raise ValueError("Khoảng báo cáo không quá 367 ngày")
        return self


async def _authorize_reports(request, settings) -> JSONResponse | None:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        return JSONResponse({"detail": "Bearer token required"}, status_code=401)
    if len(settings.service_key) < 32:
        return JSONResponse({"detail": "Không thể xác thực quyền báo cáo"}, status_code=503)
    try:
        reply = await request.app.state.upstream.post(
            f"{settings.origin_for('identity')}/internal/v1/auth/introspect",
            headers={"X-Service-Key": settings.service_key, "X-Request-ID": request.state.request_id},
            json={"token": token},
        )
    except httpx.RequestError:
        return JSONResponse({"detail": "Không thể xác thực quyền báo cáo"}, status_code=503)
    if reply.status_code in {401, 403}:
        return JSONResponse({"detail": "Không thể xác thực quyền báo cáo"}, status_code=reply.status_code)
    if reply.status_code != 200:
        return JSONResponse({"detail": "Không thể xác thực quyền báo cáo"}, status_code=503)
    try:
        principal = reply.json()
        if not isinstance(principal, dict) or not isinstance(principal.get("is_active"), bool) or not isinstance(principal.get("permissions"), list):
            raise ValueError("Invalid principal")
    except (ValueError, TypeError):
        return JSONResponse({"detail": "Không thể xác thực quyền báo cáo"}, status_code=503)
    if not principal["is_active"] or "reports.view" not in principal["permissions"]:
        return JSONResponse({"detail": "Không thể xác thực quyền báo cáo"}, status_code=403)
    return None


def _parse_json_dict(reply, required_keys) -> dict | None:
    if isinstance(reply, Exception) or reply.status_code != 200:
        return None
    try:
        data = reply.json()
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or any(k not in data for k in required_keys):
        return None
    return data


def _csv_response(data: dict) -> Response:
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(["film_id", "title", "revenue_vnd", "bookings", "tickets", "as_of", "stale"])
    for row in data["by_film"]:
        title = row["title"]
        if title[:1] in {"=", "+", "-", "@", "\t", "\r", "\n"}:
            title = "'" + title
        writer.writerow([
            row["film_id"],
            title,
            row["revenue"],
            row["bookings"],
            row["tickets"],
            data["as_of"],
            str(data["stale"]).lower(),
        ])
    return Response(
        "\ufeff" + out.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="cinema-report.csv"', "X-Service-Name": "gateway"},
    )


async def admin_reports(request, settings, *, csv_export: bool = False):
    request.state.upstream_domain = "aggregation"
    if not settings.legacy_enabled and any(domain not in settings.enabled_domains for domain in REPORT_OWNERS):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    denied = await _authorize_reports(request, settings)
    if denied is not None:
        return denied
    try:
        filters = ReportFilters.model_validate(dict(request.query_params))
    except ValidationError as exc:
        errors = [{"loc": list(err["loc"]), "msg": err["msg"], "type": err["type"]} for err in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

    headers = {"X-Service-Key": settings.service_key, "X-Request-ID": request.state.request_id}
    params = {"start_date": filters.start_date.isoformat(), "end_date": filters.end_date.isoformat()}
    if filters.film_id is not None:
        params["film_id"] = str(filters.film_id)
    if filters.theater_id is not None:
        params["theater_id"] = str(filters.theater_id)

    client = request.app.state.upstream
    wave1 = [
        client.get(f"{settings.origin_for('booking')}/internal/v1/reports/summary", params=params, headers=headers),
        client.get(f"{settings.origin_for('cinema')}/internal/v1/reports/summary", params=params, headers=headers),
    ]
    if filters.theater_id is None:
        wave1.append(
            client.post(
                f"{settings.origin_for('review')}/internal/v1/report-sentiments",
                json={
                    "start_date": params["start_date"],
                    "end_date": params["end_date"],
                    "film_ids": [filters.film_id] if filters.film_id is not None else None,
                },
                headers=headers,
            )
        )
    replies1 = await asyncio.gather(*wave1, return_exceptions=True)
    booking_data = _parse_json_dict(replies1[0], ("by_film", "occupied_seats_by_showtime"))
    cinema_data = _parse_json_dict(replies1[1], ("seat_slots", "film_ids", "room_active_seats", "showtimes"))
    if booking_data is None or cinema_data is None:
        return JSONResponse({"detail": "Dữ liệu báo cáo tạm thời không khả dụng"}, status_code=503)
    if not isinstance(cinema_data["film_ids"], list) or any(
        type(fid) is not int or fid <= 0 for fid in cinema_data["film_ids"]
    ):
        return JSONResponse({"detail": "Dữ liệu báo cáo tạm thời không khả dụng"}, status_code=503)

    sentiments = None
    if filters.theater_id is None:
        sentiments = _parse_json_dict(replies1[2], ("positive", "neutral", "negative", "total", "pending", "coverage"))
        if sentiments is None:
            return JSONResponse({"detail": "Dữ liệu đánh giá tạm thời không khả dụng"}, status_code=503)
    elif not cinema_data["film_ids"]:
        sentiments = dict(_ZERO_SENTIMENTS)

    wave2 = []
    need_theater_sentiments = filters.theater_id is not None and sentiments is None
    review_batches = 0
    if need_theater_sentiments:
        review_film_ids = sorted(set(cinema_data["film_ids"]))
        for start in range(0, len(review_film_ids), REVIEW_FILM_BATCH_SIZE):
            wave2.append(
                client.post(
                    f"{settings.origin_for('review')}/internal/v1/report-sentiments",
                    json={
                        "start_date": params["start_date"],
                        "end_date": params["end_date"],
                        "film_ids": review_film_ids[start:start + REVIEW_FILM_BATCH_SIZE],
                    },
                    headers=headers,
                )
            )
            review_batches += 1
    film_ids = sorted({int(row["film_id"]) for row in booking_data["by_film"]})
    for start in range(0, len(film_ids), 200):
        wave2.append(
            client.post(
                f"{settings.origin_for('catalog')}/internal/v1/films/batch",
                json={"ids": film_ids[start:start + 200], "include_retired": True},
                headers=headers,
            )
        )

    replies2 = await asyncio.gather(*wave2, return_exceptions=True) if wave2 else []
    if need_theater_sentiments:
        totals = {"positive": 0, "neutral": 0, "negative": 0, "total": 0, "pending": 0}
        for reply in replies2[:review_batches]:
            part = _parse_json_dict(reply, ("positive", "neutral", "negative", "total", "pending", "coverage"))
            if part is None:
                return JSONResponse({"detail": "Dữ liệu đánh giá tạm thời không khả dụng"}, status_code=503)
            for key in totals:
                totals[key] += int(part[key])
        analyzed = totals["positive"] + totals["neutral"] + totals["negative"]
        totals["coverage"] = round(100 * analyzed / totals["total"], 2) if totals["total"] else 0
        sentiments = totals

    catalog_titles: dict[int, str] = {}
    catalog_failed = False
    for reply in replies2[review_batches:]:
        if isinstance(reply, Exception) or reply.status_code != 200:
            catalog_failed = True
            continue
        try:
            items = reply.json()
            if not isinstance(items, list):
                raise ValueError("Invalid catalog batch")
            for item in items:
                if isinstance(item, dict) and isinstance(item.get("id"), int):
                    title = item.get("title")
                    if isinstance(title, str) and title.strip():
                        catalog_titles[item["id"]] = title.strip()
        except (ValueError, TypeError):
            catalog_failed = True

    room_active = {str(k): set(v) for k, v in cinema_data["room_active_seats"].items()}
    booked_by_show = {str(k): set(v) for k, v in booking_data["occupied_seats_by_showtime"].items()}
    seat_slots = int(cinema_data["seat_slots"])
    occupied_seats = sum(
        len(room_active.get(str(show["room_id"]), set()) & booked_by_show.get(str(show["showtime_id"]), set()))
        for show in cinema_data["showtimes"]
    )
    occupancy = round(100 * occupied_seats / seat_slots, 2) if seat_slots else 0

    missing_title = False
    by_film = []
    for row in sorted(booking_data["by_film"], key=lambda item: int(item["film_id"])):
        fid = int(row["film_id"])
        title = catalog_titles.get(fid)
        if not title:
            missing_title = True
            fallback = row.get("fallback_title")
            title = fallback.strip() if isinstance(fallback, str) and fallback.strip() else f"Phim #{fid}"
        by_film.append({
            "film_id": fid,
            "title": title,
            "revenue": str(row["revenue"]),
            "bookings": int(row["bookings"]),
            "tickets": int(row["tickets"]),
        })

    total_revenue = sum((Decimal(item["revenue"]) for item in by_film), Decimal(0))
    payload = {
        "revenue": str(total_revenue),
        "booking_count": sum(item["bookings"] for item in by_film),
        "ticket_count": sum(item["tickets"] for item in by_film),
        "seat_slots": seat_slots,
        "occupied_seats": occupied_seats,
        "occupancy": occupancy,
        "by_film": by_film,
        "sentiments": sentiments,
        "as_of": datetime.now(timezone.utc).isoformat(),
        "filters": filters.model_dump(mode="json"),
        "stale": catalog_failed or missing_title,
    }
    if csv_export:
        return _csv_response(payload)
    return JSONResponse(payload, headers={"X-Service-Name": "gateway"})


async def admin_catalog(request, settings):
    request.state.upstream_domain = "aggregation"
    headers = filtered_headers(request.headers.raw, incoming=True)
    owners = (
        ("cinema", ("theaters", "rooms", "room_types")),
        ("catalog", ("genres", "formats", "films")),
    )
    if not settings.legacy_enabled and any(domain not in settings.enabled_domains for domain, _ in owners):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    replies = await asyncio.gather(
        *(request.app.state.upstream.get(f"{settings.origin_for(domain)}/admin/catalog", headers=headers)
          for domain, _ in owners),
        return_exceptions=True,
    )
    result = {}
    for (domain, keys), reply in zip(owners, replies):
        if isinstance(reply, Exception):
            return JSONResponse({"detail": "Admin references unavailable"}, status_code=503)
        if reply.status_code in {401, 403}:
            return JSONResponse({"detail": "Admin access denied"}, status_code=reply.status_code)
        if reply.status_code != 200:
            return JSONResponse({"detail": "Admin references unavailable"}, status_code=503)
        try:
            data = reply.json()
            if not isinstance(data, dict):
                raise ValueError("Invalid owner references")
            if domain == "cinema" and domain not in settings.enabled_domains:
                data.setdefault("room_types", [])
            if any(not isinstance(data.get(key), list) for key in keys):
                raise ValueError("Incomplete owner references")
            result.update({key: data[key] for key in keys})
        except (ValueError, TypeError):
            return JSONResponse({"detail": "Invalid admin reference response"}, status_code=503)
    result["room_types_supported"] = "cinema" in settings.enabled_domains
    return JSONResponse(result, headers={"X-Service-Name": "gateway"})
