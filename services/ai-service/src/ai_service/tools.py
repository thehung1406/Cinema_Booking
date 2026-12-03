from fastapi import HTTPException


def validate_context(reader, context):
    reader.names(context)


def run_tool(reader, call, evening=False, *, booking=None, message=""):
    if call.name == "get_showing_films":
        return reader.showing_films(call.context)[0]
    if call.name == "get_upcoming_films":
        return reader.upcoming_films(call.context)[0]
    if call.name == "get_my_booking":
        if booking is None:
            raise HTTPException(503, "Chưa thể tra đơn lúc này. Bạn có thể thử lại sau.")
        return booking.get_my_booking(message)
    return reader.run(call, evening)


def missing_fields(call):
    required = {
        "search_films": (), "get_showtimes": ("film_id", "theater_id", "show_date"),
        "get_positive_films": ("theater_id", "show_date"),
        "get_ticket_prices": ("showtime_id",), "get_seat_availability": ("showtime_id",),
        "get_showing_films": (), "get_upcoming_films": (), "get_my_booking": (),
    }[call.name]
    return [field for field in required if getattr(call.context, field) is None]
