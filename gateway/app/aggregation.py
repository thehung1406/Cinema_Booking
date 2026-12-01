"""Preserve the admin reference contract while each owner authorizes its part."""
import asyncio

from starlette.responses import JSONResponse

from .proxy import filtered_headers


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
