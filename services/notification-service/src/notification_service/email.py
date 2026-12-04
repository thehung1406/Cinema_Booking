"""SMTP adapter with bounded calls; tests use a local capture server only."""

from email.message import EmailMessage
from html import escape
import smtplib
import ssl


def render_booking_html(detail):
    def text(value):
        return escape(str(value)) if value is not None else "—"

    def money(value):
        return f"{value:,.0f}".replace(",", ".") + " ₫"

    seats = ", ".join(item.seat_name for item in detail.seats)
    information = [
        ("Mã đặt vé", f"#{detail.bookingId}"),
        ("Rạp", detail.theaterName),
        ("Phòng chiếu", detail.roomName),
        ("Ngày chiếu", detail.showDate),
        ("Giờ chiếu", detail.startTime),
        ("Ghế", seats),
    ]
    information.extend(
        (f"{item.quantity} × {item.name}", money(item.line_total))
        for item in detail.foodItems
    )
    rows = "".join(
        f"""
        <tr>
          <th scope="row" align="left"
              style="padding:10px 0;border-bottom:1px solid #deddd7;
                     font-size:14px;font-weight:400;color:#656774;
                     vertical-align:top;width:40%;overflow-wrap:anywhere;">
            {text(label)}
          </th>
          <td align="right"
              style="padding:10px 0;border-bottom:1px solid #deddd7;
                     font-size:15px;font-weight:600;vertical-align:top;
                     overflow-wrap:anywhere;">
            {text(value)}
          </td>
        </tr>
        """
        for label, value in information
    )
    return f"""<!doctype html>
<html lang="vi">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Xác nhận đặt vé</title>
</head>
<body style="margin:0;padding:0;background:#f7f6f3;
             font-family:Arial,Helvetica,sans-serif;color:#20232c;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0"
         style="background:#f7f6f3;">
    <tr>
      <td align="center" style="padding:28px 12px;">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0"
               style="max-width:600px;background:#ffffff;
                      border:1px solid #deddd7;border-top:5px solid #c92530;">
          <tr>
            <td style="padding:28px 24px;">
              <p style="margin:0 0 20px;color:#c92530;font-weight:700;">
                Vé xem phim
              </p>
              <h1 style="margin:0 0 12px;font-size:28px;line-height:1.2;">
                Đặt vé thành công
              </h1>
              <p style="margin:0 0 24px;font-size:15px;line-height:1.7;">
                Xin chào {text(detail.fullName or "bạn")},<br>
                Vé của bạn đã được thanh toán và xác nhận.
              </p>
              <h2 style="margin:0 0 16px;font-size:24px;line-height:1.3;
                         overflow-wrap:anywhere;">
                {text(detail.filmTitle)}
              </h2>
              <table width="100%" cellspacing="0" cellpadding="0"
                     aria-label="Thông tin đặt vé"
                     style="border-collapse:collapse;table-layout:fixed;">
                {rows}
              </table>
              <p style="margin:24px 0 6px;font-size:14px;color:#656774;">
                Tổng tiền đã thanh toán
              </p>
              <p style="margin:0;font-size:30px;font-weight:700;color:#c92530;">
                {money(detail.totalAmount)}
              </p>
              <p style="margin:28px 0 0;font-size:14px;line-height:1.7;color:#656774;">
                Bạn có thể xem lại thông tin đơn trong tài khoản đặt vé.
                Chúc bạn có buổi xem phim vui vẻ.
              </p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def build_message(data, settings):
    detail = data.booking_detail
    message = EmailMessage()
    message["Subject"] = f"Xác nhận đặt vé #{detail.bookingId}"
    message["From"], message["To"] = settings.smtp_from, str(data.to_email)
    senders = message["From"].addresses
    if len(senders) != 1 or not senders[0].domain:
        raise ValueError("SMTP From must be one mailbox with a domain")
    message["Message-ID"] = f"<cinema-booking-{detail.bookingId}-confirmation-v1@{senders[0].domain}>"
    seats = ", ".join(item.seat_name for item in detail.seats)
    lines = [
        f"Xin chào {detail.fullName or ''}", "Vé của bạn đã được thanh toán và xác nhận.",
        f"Mã đơn: {detail.bookingId}", f"Phim: {detail.filmTitle or ''}",
        f"Rạp: {detail.theaterName or ''}", f"Phòng: {detail.roomName or ''}",
        f"Suất: {detail.showDate or ''} {detail.startTime or ''}", f"Ghế: {seats}",
        f"Tổng tiền: {detail.totalAmount} VND",
    ]
    for item in detail.foodItems:
        lines.append(f"{item.quantity} x {item.name}: {item.line_total} VND")
    lines.append("Cảm ơn bạn đã sử dụng dịch vụ!")
    message.set_content("\n".join(lines))
    message.add_alternative(render_booking_html(detail), subtype="html")
    return message


def send(data, settings):
    if not settings.smtp_host:
        raise RuntimeError("SMTP is not configured")
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout_seconds) as smtp:
        if settings.smtp_tls:
            smtp.starttls(context=ssl.create_default_context())
        if settings.smtp_user:
            smtp.login(settings.smtp_user, settings.smtp_password)
        refused = smtp.send_message(build_message(data, settings))
        if refused:
            raise smtplib.SMTPRecipientsRefused(refused)
