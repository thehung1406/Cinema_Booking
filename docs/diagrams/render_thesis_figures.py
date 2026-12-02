#!/usr/bin/env python3
"""Render clean, watermark-free UML Use Case, Architecture, and Sequence diagrams
for Cinema Booking (8 microservices, #113-#120) at print resolution."""

import math
import os
from PIL import Image, ImageDraw, ImageFont

OUT_DIR = r"d:\Cinema_Booking\docs\images\thesis"
os.makedirs(OUT_DIR, exist_ok=True)

FONT_REG = r"C:\Windows\Fonts\arial.ttf"
FONT_BOLD = r"C:\Windows\Fonts\arialbd.ttf"
FONT_ITALIC = r"C:\Windows\Fonts\ariali.ttf"

# Color palette (clean UML Visual Paradigm / architecture blue)
WHITE = "#FFFFFF"
BLACK = "#111827"
MUTED = "#4B5563"
BORDER = "#1F2937"
SYS_FILL = "#78C9F2"
UC_FILL = "#8FD5F7"
ACTOR_HEAD = "#78C9F2"
LIFE_FILL = "#8FD5F7"
ACT_FILL = "#7DD3FC"
ALT_BORDER = "#334155"

ARCH_BLUE = "#1E4E8C"
ARCH_LIGHT_BLUE = "#EBF3FC"
ARCH_RED = "#B91C1C"
ARCH_LIGHT_RED = "#FEF2F2"
ARCH_GREEN = "#166534"
ARCH_LIGHT_GREEN = "#ECFDF5"
ARCH_AMBER = "#B45309"
ARCH_LIGHT_AMBER = "#FFFBEB"
ARCH_DARK = "#1F2937"
ARCH_GRAY = "#F3F4F6"


def font(size, bold=False, italic=False):
    path = FONT_BOLD if bold else (FONT_ITALIC if italic else FONT_REG)
    return ImageFont.truetype(path, size)


def text_size(draw, txt, fnt):
    box = draw.textbbox((0, 0), txt, font=fnt)
    return box[2] - box[0], box[3] - box[1]


def wrap_text(draw, text, fnt, max_w):
    lines = []
    for para in text.split("\n"):
        words = para.split(" ")
        cur = ""
        for w in words:
            cand = (cur + " " + w).strip()
            if not cur or text_size(draw, cand, fnt)[0] <= max_w:
                cur = cand
            else:
                lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
    return lines or [""]


def draw_centered_text(draw, cx, cy, text, fnt, fill=BLACK, max_w=None, line_gap=4):
    lines = wrap_text(draw, text, fnt, max_w) if max_w else text.split("\n")
    heights = [text_size(draw, ln, fnt)[1] for ln in lines]
    total_h = sum(heights) + line_gap * (len(lines) - 1)
    y = cy - total_h / 2
    for ln, lh in zip(lines, heights):
        lw, _ = text_size(draw, ln, fnt)
        draw.text((cx - lw / 2, y), ln, font=fnt, fill=fill)
        y += lh + line_gap


def draw_dashed_line(draw, x1, y1, x2, y2, fill=BORDER, width=2, dash=8, gap=6):
    dx, dy = x2 - x1, y2 - y1
    dist = math.hypot(dx, dy)
    if dist < 1:
        return
    ux, uy = dx / dist, dy / dist
    pos = 0.0
    while pos < dist:
        end = min(pos + dash, dist)
        draw.line(
            [(x1 + ux * pos, y1 + uy * pos), (x1 + ux * end, y1 + uy * end)],
            fill=fill,
            width=width,
        )
        pos += dash + gap


def draw_arrow_head(draw, x1, y1, x2, y2, fill=BORDER, size=11, open_head=True, width=2):
    ang = math.atan2(y2 - y1, x2 - x1)
    a1 = ang + math.pi * 0.82
    a2 = ang - math.pi * 0.82
    p1 = (x2 + size * math.cos(a1), y2 + size * math.sin(a1))
    p2 = (x2 + size * math.cos(a2), y2 + size * math.sin(a2))
    if open_head:
        draw.line([(x2, y2), p1], fill=fill, width=width)
        draw.line([(x2, y2), p2], fill=fill, width=width)
    else:
        draw.polygon([(x2, y2), p1, p2], fill=fill)


def draw_hollow_triangle(draw, x1, y1, x2, y2, fill=WHITE, outline=BORDER, size=14, width=2):
    ang = math.atan2(y2 - y1, x2 - x1)
    a1 = ang + math.pi * 0.83
    a2 = ang - math.pi * 0.83
    p1 = (x2 + size * math.cos(a1), y2 + size * math.sin(a1))
    p2 = (x2 + size * math.cos(a2), y2 + size * math.sin(a2))
    draw.polygon([(x2, y2), p1, p2], fill=fill, outline=outline)
    draw.line([(x2, y2), p1, p2, (x2, y2)], fill=outline, width=width)


def draw_actor(draw, cx, top_y, label, scale=1.0, fnt_size=18):
    r = 14 * scale
    head_cy = top_y + r
    draw.ellipse(
        [cx - r, head_cy - r, cx + r, head_cy + r],
        fill=ACTOR_HEAD,
        outline=BORDER,
        width=2,
    )
    neck_y = head_cy + r
    hip_y = neck_y + 34 * scale
    arm_y = neck_y + 12 * scale
    draw.line([(cx, neck_y), (cx, hip_y)], fill=BORDER, width=2)
    draw.line([(cx - 22 * scale, arm_y), (cx + 22 * scale, arm_y)], fill=BORDER, width=2)
    draw.line([(cx, hip_y), (cx - 18 * scale, hip_y + 26 * scale)], fill=BORDER, width=2)
    draw.line([(cx, hip_y), (cx + 18 * scale, hip_y + 26 * scale)], fill=BORDER, width=2)
    fnt = font(fnt_size, bold=False)
    draw_centered_text(draw, cx, hip_y + 26 * scale + 18, label, fnt, fill=BLACK, max_w=170)
    return cx, neck_y + 18 * scale, hip_y + 26 * scale + 34


def draw_use_case(draw, cx, cy, rx, ry, title, ext_points=None):
    draw.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=UC_FILL, outline=BORDER, width=2)
    if ext_points:
        line_y = cy - 12
        chord_half = rx * math.sqrt(max(0.0, 1.0 - ((line_y - cy) / ry) ** 2))
        draw.line([(cx - chord_half + 2, line_y), (cx + chord_half - 2, line_y)], fill=BORDER, width=2)
        draw_centered_text(draw, cx, cy - ry * 0.45, title, font(18, bold=True), fill=BLACK, max_w=rx * 1.55)
        draw_centered_text(draw, cx, line_y + 16, "extension points", font(16, bold=True), fill=BLACK)
        pts_txt = "\n".join(ext_points)
        draw_centered_text(draw, cx, cy + ry * 0.43, pts_txt, font(15), fill=BLACK, max_w=rx * 1.6, line_gap=3)
    else:
        draw_centered_text(draw, cx, cy, title, font(18), fill=BLACK, max_w=rx * 1.65)


# ==============================================================================
# 1. USE CASE OVERVIEW (Hình 2.1)
# ==============================================================================
def render_uc_overview():
    W, H = 1920, 1340
    img = Image.new("RGB", (W, H), WHITE)
    draw = ImageDraw.Draw(img)

    # System box
    sx1, sy1, sx2, sy2 = 430, 130, 1490, 1305
    draw.rectangle([sx1, sy1, sx2, sy2], fill=SYS_FILL, outline=BORDER, width=2)
    draw_centered_text(draw, (sx1 + sx2) / 2, sy1 + 26, "Hệ thống đặt vé xem phim", font(22, bold=True))

    # Left UCs (8 items)
    left_ucs = [
        (705, 225, "Quản lý phim"),
        (705, 355, "Quản lý phòng chiếu và ghế ngồi"),
        (705, 485, "Quản lý lịch chiếu"),
        (705, 615, "Quản lý giá vé"),
        (705, 745, "Quản lý nhân viên và phân quyền"),
        (705, 875, "Quản lý tài liệu chatbot"),
        (705, 1005, "Xem báo cáo thống kê"),
        (705, 1135, "Kiểm duyệt đánh giá phim"),
    ]
    # Right UCs (8 items)
    right_ucs = [
        (1215, 225, "Tra cứu đơn đặt vé trực tuyến"),
        (1215, 355, "Hỗ trợ khách hàng"),
        (1215, 515, "Tra cứu phim và suất chiếu"),
        (1215, 665, "Quản lý tài khoản cá nhân"),
        (1215, 815, "Đặt vé trực tuyến"),
        (1215, 965, "Xem lịch sử đặt vé"),
        (1215, 1105, "Sử dụng chatbot"),
        (1215, 1230, "Đánh giá phim"),
    ]
    rx, ry = 215, 44
    for cx, cy, label in left_ucs + right_ucs:
        draw_use_case(draw, cx, cy, rx, ry, label)

    # Actors
    # Top parent: Nhân viên (center-left)
    draw_actor(draw, 190, 20, "Nhân viên", scale=0.85, fnt_size=18)
    # Nhân viên quản lý (inherits Nhân viên)
    draw_actor(draw, 190, 270, "Nhân viên quản lý", scale=0.9, fnt_size=18)
    # Quản trị viên (inherits Nhân viên quản lý)
    draw_actor(draw, 190, 810, "Quản trị viên", scale=0.9, fnt_size=18)

    # Inheritance arrows (clean vertical)
    # Nhân viên quản lý --|> Nhân viên
    draw.line([(190, 265), (190, 145)], fill=BORDER, width=2)
    draw_hollow_triangle(draw, 190, 265, 190, 145, size=14)
    # Quản trị viên --|> Nhân viên quản lý
    draw.line([(190, 800), (190, 405)], fill=BORDER, width=2)
    draw_hollow_triangle(draw, 190, 800, 190, 405, size=14)

    # Nhân viên bán vé (inherits Nhân viên via top orthogonal line)
    draw_actor(draw, 1730, 235, "Nhân viên bán vé", scale=0.9, fnt_size=18)
    draw.line([(1730, 230), (1730, 60), (230, 60)], fill=BORDER, width=2)
    draw_hollow_triangle(draw, 300, 60, 230, 60, size=14)

    # Khách vãng lai (top right) & Khách hàng (bottom right): Khách hàng --|> Khách vãng lai
    draw_actor(draw, 1730, 520, "Khách vãng lai", scale=0.9, fnt_size=18)
    draw_actor(draw, 1730, 895, "Khách hàng", scale=0.9, fnt_size=18)
    draw.line([(1730, 888), (1730, 660)], fill=BORDER, width=2)
    draw_hollow_triangle(draw, 1730, 888, 1730, 660, size=14)

    # Associations: Nhân viên quản lý -> UC01..04 + UC08 (Kiểm duyệt)
    mgr_x = 240
    for idx in (0, 1, 2, 3, 7):
        cx, cy, _ = left_ucs[idx]
        draw.line([(mgr_x, 325), (cx - rx, cy)], fill=BORDER, width=2)

    # Associations: Quản trị viên -> UC05, UC06, UC07 (nhận UC01-04,08 qua kế thừa)
    adm_x = 240
    for idx in (4, 5, 6):
        cx, cy, _ = left_ucs[idx]
        draw.line([(adm_x, 865), (cx - rx, cy)], fill=BORDER, width=2)

    # Associations: Nhân viên bán vé -> UC09, UC10
    stf_x = 1680
    for idx in (0, 1):
        cx, cy, _ = right_ucs[idx]
        draw.line([(stf_x, 290), (cx + rx, cy)], fill=BORDER, width=2)

    # Associations: Khách vãng lai -> UC11, UC13 (Đăng ký / Đăng nhập)
    gst_x = 1680
    for idx in (2, 3):
        cx, cy, _ = right_ucs[idx]
        draw.line([(gst_x, 575), (cx + rx, cy)], fill=BORDER, width=2)

    # Associations: Khách hàng -> UC12, UC13 (cập nhật/đăng xuất), UC14, UC15, UC16
    cus_x = 1680
    for idx in (3, 4, 5, 6, 7):
        cx, cy, _ = right_ucs[idx]
        draw.line([(cus_x, 950), (cx + rx, cy)], fill=BORDER, width=2)

    img.save(os.path.join(OUT_DIR, "uc_00_overview.png"))


# ==============================================================================
# 2. DETAILED USE CASE DIAGRAMS (UC01 - UC16)
# ==============================================================================
def render_uc_detail(filename, title, actors, main_uc, includes, extends, ext_points):
    n_ext = len(extends)
    W = 1480
    H = max(620, 210 + max(n_ext, 2) * 115)
    img = Image.new("RGB", (W, H), WHITE)
    draw = ImageDraw.Draw(img)

    sx1, sy1, sx2, sy2 = 250, 20, W - 20, H - 20
    draw.rectangle([sx1, sy1, sx2, sy2], fill=SYS_FILL, outline=BORDER, width=2)
    draw_centered_text(draw, (sx1 + sx2) / 2, sy1 + 24, "Hệ thống đặt vé xem phim", font(20, bold=True))

    main_cx, main_cy = 530, H // 2
    main_rx, main_ry = 195, 118 if ext_points else 68

    # Actors on left
    if len(actors) == 1:
        ay = main_cy - 45
        draw_actor(draw, 120, ay, actors[0], scale=0.85, fnt_size=18)
        draw.line([(165, main_cy), (main_cx - main_rx, main_cy)], fill=BORDER, width=2)
    else:
        y1 = main_cy - 135
        y2 = main_cy + 55
        draw_actor(draw, 120, y1, actors[0], scale=0.82, fnt_size=18)
        draw_actor(draw, 120, y2, actors[1], scale=0.82, fnt_size=18)
        draw.line([(165, y1 + 48), (210, y1 + 48), (210, main_cy - 18), (main_cx - main_rx, main_cy - 18)], fill=BORDER, width=2)
        draw.line([(165, y2 + 48), (210, y2 + 48), (210, main_cy + 18), (main_cx - main_rx, main_cy + 18)], fill=BORDER, width=2)

    draw_use_case(draw, main_cx, main_cy, main_rx, main_ry, main_uc, ext_points=ext_points)

    # Includes (placed top / bottom of main_uc, or right if no extends)
    if extends:
        if len(includes) >= 1:
            icx, icy = main_cx, 120
            draw_use_case(draw, icx, icy, 195, 42, includes[0])
            draw_dashed_line(draw, main_cx, main_cy - main_ry, icx, icy + 42)
            draw_arrow_head(draw, main_cx, main_cy - main_ry, icx, icy + 42)
            draw.text((main_cx + 12, (main_cy - main_ry + icy + 42) / 2 - 10), "«include»", font=font(17), fill=BLACK)
        if len(includes) >= 2:
            icx, icy = main_cx, H - 95
            draw_use_case(draw, icx, icy, 195, 42, includes[1])
            draw_dashed_line(draw, main_cx, main_cy + main_ry, icx, icy - 42)
            draw_arrow_head(draw, main_cx, main_cy + main_ry, icx, icy - 42)
            draw.text((main_cx + 12, (main_cy + main_ry + icy - 42) / 2 - 10), "«include»", font=font(17), fill=BLACK)
        # Extends on right
        ec_x, ec_rx, ec_ry = 1170, 240, 42
        top_e = 115
        span = (H - 190) / max(1, n_ext - 1) if n_ext > 1 else 0
        for idx, ext_name in enumerate(extends):
            ecy = int(top_e + idx * span) if n_ext > 1 else main_cy
            draw_use_case(draw, ec_x, ecy, ec_rx, ec_ry, ext_name)
            ang_y = main_cy + (idx - (n_ext - 1) / 2) * (main_ry * 1.35 / max(1, n_ext))
            dx_off = main_rx * math.sqrt(max(0.05, 1.0 - ((ang_y - main_cy) / main_ry) ** 2))
            tx = main_cx + dx_off
            draw_dashed_line(draw, ec_x - ec_rx, ecy, tx, ang_y)
            draw_arrow_head(draw, ec_x - ec_rx, ecy, tx, ang_y)
            mx = (ec_x - ec_rx + tx) / 2 - 36
            my = (ecy + ang_y) / 2 - 22
            draw.text((mx, my), "«extend»", font=font(16), fill=BLACK)
    else:
        # Include-only layout on right
        ic_x, ic_rx, ic_ry = 1130, 240, 42
        n_inc = len(includes)
        top_i = 115
        span = (H - 210) / max(1, n_inc - 1) if n_inc > 1 else 0
        for idx, inc_name in enumerate(includes):
            icy = int(top_i + idx * span) if n_inc > 1 else main_cy
            draw_use_case(draw, ic_x, icy, ic_rx, ic_ry, inc_name)
            ang_y = main_cy + (idx - (n_inc - 1) / 2) * (main_ry * 1.2 / max(1, n_inc))
            tx = main_cx + main_rx * math.sqrt(max(0.1, 1.0 - ((ang_y - main_cy) / main_ry) ** 2))
            draw_dashed_line(draw, tx, ang_y, ic_x - ic_rx, icy)
            draw_arrow_head(draw, tx, ang_y, ic_x - ic_rx, icy)
            mx = (tx + ic_x - ic_rx) / 2 - 36
            my = (ang_y + icy) / 2 - 22
            draw.text((mx, my), "«include»", font=font(16), fill=BLACK)

    img.save(os.path.join(OUT_DIR, filename))


UC_SPECS = [
    ("uc_01.png", "UC01", ["Quản trị viên", "Nhân viên quản lý"], "Quản lý phim",
     ["Xem danh sách phim", "Kiểm tra quyền quản lý"],
     ["Thêm phim", "Sửa thông tin phim", "Xóa phim", "Tìm kiếm phim"],
     ["Lựa chọn thao tác quản lý"]),
    ("uc_02.png", "UC02", ["Quản trị viên", "Nhân viên quản lý"], "Quản lý phòng chiếu và ghế ngồi",
     ["Xem phòng chiếu và sơ đồ ghế", "Kiểm tra quyền quản lý"],
     ["Thêm phòng chiếu", "Sửa phòng chiếu", "Xóa phòng chiếu", "Tìm kiếm phòng chiếu",
      "Thêm ghế ngồi", "Sửa ghế ngồi", "Xóa ghế ngồi", "Tìm kiếm ghế ngồi"],
     ["Lựa chọn thao tác quản lý"]),
    ("uc_03.png", "UC03", ["Quản trị viên", "Nhân viên quản lý"], "Quản lý lịch chiếu",
     ["Xem danh sách lịch chiếu", "Kiểm tra quyền quản lý"],
     ["Thêm lịch chiếu", "Sửa lịch chiếu", "Xóa lịch chiếu", "Tìm kiếm lịch chiếu"],
     ["Lựa chọn thao tác quản lý"]),
    ("uc_04.png", "UC04", ["Quản trị viên", "Nhân viên quản lý"], "Quản lý giá vé",
     ["Xem danh sách mức giá vé", "Kiểm tra quyền quản lý"],
     ["Thêm mức giá vé", "Sửa mức giá vé", "Xóa mức giá vé", "Tra cứu giá vé"],
     ["Lựa chọn thao tác quản lý"]),
    ("uc_05.png", "UC05", ["Quản trị viên"], "Quản lý nhân viên và phân quyền",
     ["Xem danh sách nhân viên", "Kiểm tra quyền quản lý"],
     ["Thêm nhân viên", "Cập nhật nhân viên", "Khóa hoặc mở tài khoản", "Phân quyền nhân viên", "Tra cứu nhân viên"],
     ["Lựa chọn thao tác quản lý"]),
    ("uc_06.png", "UC06", ["Quản trị viên"], "Quản lý tài liệu chatbot",
     ["Xem danh sách tài liệu chatbot", "Kiểm tra quyền quản lý"],
     ["Thêm tài liệu chatbot", "Xem tài liệu chatbot", "Cập nhật tài liệu chatbot",
      "Xóa tài liệu chatbot", "Tìm kiếm tài liệu chatbot", "Cập nhật kho tri thức"],
     ["Lựa chọn thao tác quản lý"]),
    ("uc_07.png", "UC07", ["Quản trị viên"], "Xem báo cáo thống kê",
     ["Lọc phạm vi báo cáo", "Kiểm tra quyền xem báo cáo"],
     ["Xem thống kê doanh thu", "Xem thống kê vé bán", "Xem tỷ lệ sử dụng ghế", "Xem thống kê cảm xúc đánh giá"],
     ["Chọn nhóm thống kê chi tiết"]),
    ("uc_08.png", "UC08", ["Quản trị viên", "Nhân viên quản lý"], "Kiểm duyệt đánh giá phim",
     ["Xem danh sách đánh giá", "Kiểm tra quyền kiểm duyệt"],
     ["Lọc theo trạng thái và cảm xúc", "Ẩn hoặc xóa đánh giá vi phạm", "Chạy lại phân tích cảm xúc"],
     ["Lựa chọn thao tác kiểm duyệt"]),
    ("uc_09.png", "UC09", ["Nhân viên bán vé"], "Tra cứu đơn đặt vé trực tuyến",
     ["Tìm kiếm đơn trực tuyến", "Xem chi tiết đơn trực tuyến", "Kiểm tra trạng thái thanh toán", "Đối chiếu thông tin đặt vé"],
     ["Check-in vé tại rạp"],
     ["Khách đến rạp check-in vé"]),
    ("uc_10.png", "UC10", ["Nhân viên bán vé"], "Hỗ trợ khách hàng",
     ["Tiếp nhận yêu cầu hỗ trợ"],
     ["Tra cứu thông tin phim", "Tra cứu suất chiếu và giá vé", "Hướng dẫn đặt và nhận vé", "Hỗ trợ kiểm tra đơn đặt vé"],
     ["Xác định nội dung cần hỗ trợ"]),
    ("uc_11.png", "UC11", ["Khách vãng lai", "Khách hàng"], "Tra cứu phim và suất chiếu",
     ["Xem danh sách phim"],
     ["Tìm kiếm phim", "Xem chi tiết phim", "Xem lịch và phòng chiếu", "Xem ghế trống và giá vé", "Xem đánh giá và cảm xúc tổng hợp"],
     ["Lựa chọn thông tin cần xem"]),
    ("uc_12.png", "UC12", ["Khách hàng"], "Đặt vé trực tuyến",
     ["Chọn phim và suất chiếu", "Chọn ghế trực tuyến", "Xác nhận thông tin đặt vé", "Thanh toán trực tuyến", "Nhận vé điện tử"],
     ["Chọn bỏng, nước và combo"],
     ["Tùy chọn thêm bỏng, nước"]),
    ("uc_13.png", "UC13", ["Khách vãng lai", "Khách hàng"], "Quản lý tài khoản cá nhân",
     ["Xem trạng thái tài khoản"],
     ["Đăng ký tài khoản", "Đăng nhập", "Cập nhật thông tin cá nhân", "Đổi mật khẩu", "Đăng xuất"],
     ["Chọn chức năng tài khoản"]),
    ("uc_14.png", "UC14", ["Khách hàng"], "Xem lịch sử đặt vé",
     ["Xem danh sách đơn đặt vé", "Kiểm tra quyền sở hữu đơn"],
     ["Xem chi tiết đơn đặt vé", "Xem hoặc tải vé điện tử"],
     ["Lựa chọn đơn hoặc vé cần xem"]),
    ("uc_15.png", "UC15", ["Khách hàng"], "Sử dụng chatbot",
     ["Gửi câu hỏi cho chatbot", "Xem câu trả lời và nguồn"],
     ["Tra cứu thông tin qua chatbot", "Nhận gợi ý phim"],
     ["Xử lý ý định câu hỏi"]),
    ("uc_16.png", "UC16", ["Khách hàng"], "Đánh giá phim",
     ["Kiểm tra điều kiện đánh giá"],
     ["Viết đánh giá mới", "Chỉnh sửa đánh giá", "Xóa đánh giá của mình"],
     ["Lựa chọn thao tác đánh giá"]),
]


# ==============================================================================
# 3. SEQUENCE DIAGRAMS (Clean, 8 microservices, no overlapping guards)
# ==============================================================================
def render_sequence(filename, lifelines, steps, blocks=None):
    """
    lifelines: list of (kind, top_label) where kind in {'actor','boundary','control','entity'}
    steps: list of (frm, to, label, style) where style in {'sync','reply','self'}
    blocks: list of (kind, guard, start_step_idx, end_step_idx, divider_list)
            divider_list: list of (step_idx, divider_guard)
    """
    n_life = len(lifelines)
    col_w = 340 if n_life <= 5 else (295 if n_life == 6 else 265)
    # Adjust right margin if a self-message near the right edge is wide
    W = max(1450, 140 + col_w * (n_life - 1) + 330)
    step_h = 56
    top_y = 140
    H = top_y + len(steps) * step_h + 150
    img = Image.new("RGB", (W, H), WHITE)
    draw = ImageDraw.Draw(img)

    xs = [150 + i * col_w for i in range(n_life)]
    bottom_y = H - 55

    # Draw blocks behind messages
    if blocks:
        for bkind, guard, s_idx, e_idx, divs in blocks:
            bx1 = 35
            bx2 = W - 30
            by1 = top_y + (s_idx - 0.65) * step_h
            by2 = top_y + (e_idx + 0.45) * step_h
            draw.rectangle([bx1, by1, bx2, by2], outline=ALT_BORDER, width=2)
            tw, _ = text_size(draw, bkind, font(15, bold=True))
            pw = max(56, tw + 22)
            draw.polygon(
                [(bx1, by1), (bx1 + pw, by1), (bx1 + pw, by1 + 18), (bx1 + pw - 10, by1 + 28), (bx1, by1 + 28)],
                fill="#E2E8F0",
                outline=ALT_BORDER,
            )
            draw.text((bx1 + 10, by1 + 5), bkind, font=font(15, bold=True), fill=BLACK)
            if guard:
                gx = bx1 + pw + 12
                gy = by1 + 5
                gw, gh = text_size(draw, guard, font(15, bold=True))
                draw.rectangle([gx - 3, gy - 2, gx + gw + 3, gy + gh + 2], fill=WHITE)
                draw.text((gx, gy), guard, font=font(15, bold=True), fill=BLACK)
            if divs:
                for d_idx, d_guard in divs:
                    dy = top_y + (d_idx - 0.6) * step_h
                    draw_dashed_line(draw, bx1, dy, bx2, dy, fill=ALT_BORDER, width=2, dash=8, gap=6)
                    if d_guard:
                        gx = bx1 + 14
                        gy = dy + 6
                        gw, gh = text_size(draw, d_guard, font(15, bold=True))
                        draw.rectangle([gx - 3, gy - 2, gx + gw + 3, gy + gh + 2], fill=WHITE)
                        draw.text((gx, gy), d_guard, font=font(15, bold=True), fill=BLACK)

    # Draw lifelines
    for i, (kind, lbl) in enumerate(lifelines):
        cx = xs[i]
        if kind == "actor":
            draw_actor(draw, cx, 16, lbl, scale=0.65, fnt_size=16)
        elif kind == "boundary":
            draw.ellipse([cx - 18, 28, cx + 18, 64], fill=LIFE_FILL, outline=BORDER, width=2)
            draw.line([(cx - 28, 28), (cx - 28, 64)], fill=BORDER, width=2)
            draw.line([(cx - 28, 46), (cx - 18, 46)], fill=BORDER, width=2)
            draw_centered_text(draw, cx, 92, lbl, font(16, bold=True), fill=BLACK, max_w=col_w - 20)
        elif kind == "control":
            draw.ellipse([cx - 18, 28, cx + 18, 64], fill=LIFE_FILL, outline=BORDER, width=2)
            draw.line([(cx - 4, 28), (cx + 6, 20)], fill=BORDER, width=2)
            draw.line([(cx - 4, 28), (cx + 6, 35)], fill=BORDER, width=2)
            draw_centered_text(draw, cx, 92, lbl, font(16, bold=True), fill=BLACK, max_w=col_w - 20)
        else:  # entity
            draw.ellipse([cx - 18, 28, cx + 18, 64], fill=LIFE_FILL, outline=BORDER, width=2)
            draw.line([(cx - 20, 64), (cx + 20, 64)], fill=BORDER, width=2)
            draw_centered_text(draw, cx, 92, lbl, font(16, bold=True), fill=BLACK, max_w=col_w - 20)
        draw_dashed_line(draw, cx, 122, cx, bottom_y, fill=MUTED, width=2, dash=7, gap=6)

    # Draw activation bars & messages
    for idx, (frm, to, label, style) in enumerate(steps):
        y = top_y + idx * step_h
        x1, x2 = xs[frm], xs[to]
        if style == "self":
            draw.rectangle([x1 - 5, y - 10, x1 + 5, y + 30], fill=ACT_FILL, outline=BORDER, width=1)
            draw.line([(x1 + 5, y), (x1 + 50, y), (x1 + 50, y + 22), (x1 + 5, y + 22)], fill=BORDER, width=2)
            draw_arrow_head(draw, x1 + 50, y + 22, x1 + 5, y + 22, open_head=False)
            if frm >= n_life - 2:
                lines = wrap_text(draw, label, font(14), max(210, W - (x1 + 65)))
            else:
                lines = [label]
            cur_y = y - 2
            for ln in lines:
                lw, lh = text_size(draw, ln, font(14))
                draw.rectangle([x1 + 56, cur_y, x1 + 62 + lw, cur_y + lh + 2], fill=WHITE)
                draw.text((x1 + 58, cur_y), ln, font=font(14), fill=BLACK)
                cur_y += lh + 2
        else:
            # Small activation bars
            draw.rectangle([x1 - 5, y - 8, x1 + 5, y + 18], fill=ACT_FILL, outline=BORDER, width=1)
            draw.rectangle([x2 - 5, y - 8, x2 + 5, y + 18], fill=ACT_FILL, outline=BORDER, width=1)
            sx = x1 + (5 if x2 > x1 else -5)
            ex = x2 - (5 if x2 > x1 else -5)
            if style == "reply":
                draw_dashed_line(draw, sx, y, ex, y, fill=BORDER, width=2, dash=7, gap=5)
                draw_arrow_head(draw, sx, y, ex, y, open_head=True)
            else:
                draw.line([(sx, y), (ex, y)], fill=BORDER, width=2)
                draw_arrow_head(draw, sx, y, ex, y, open_head=False)
            mx = (sx + ex) / 2
            lw, lh = text_size(draw, label, font(15))
            draw.rectangle([mx - lw / 2 - 4, y - 24, mx + lw / 2 + 4, y - 5], fill=WHITE)
            draw.text((mx - lw / 2, y - 24), label, font=font(15), fill=BLACK)

    img.save(os.path.join(OUT_DIR, filename))


SEQ_SPECS = [
    ("seq_01_add_film.png",
     [("actor", "Nhân viên quản lý"), ("boundary", "Web / Gateway\n: FilmView"), ("control", "catalog-service\n: FilmService"),
      ("control", "identity-service\n: AuthService"), ("entity", "catalog_db\n: FilmRepository")],
     [
         (0, 1, "1: Mở biểu mẫu thêm phim", "sync"),
         (1, 2, "2: GET /admin/catalog", "sync"),
         (2, 4, "3: SELECT genres, formats", "sync"),
         (4, 2, "4: genres, formats", "reply"),
         (2, 1, "5: Danh mục thể loại, định dạng", "reply"),
         (1, 0, "6: Hiển thị biểu mẫu", "reply"),
         (0, 1, "7: Nhập thông tin phim và Lưu", "sync"),
         (1, 2, "8: POST /admin/films(data)", "sync"),
         (2, 3, "9: POST /internal/v1/auth/introspect (films.manage)", "sync"),
         (3, 2, "10: Principal hợp lệ / từ chối", "reply"),
         (2, 1, "11: 401/403 Từ chối truy cập", "reply"),
         (1, 0, "12: Thông báo lỗi quyền", "reply"),
         (2, 4, "13: Kiểm tra genreIds, formatIds", "sync"),
         (4, 2, "14: referenceResult", "reply"),
         (2, 4, "15: INSERT films, film_genres, film_formats, outbox_events", "sync"),
         (4, 2, "16: filmId, catalog_version; COMMIT", "reply"),
         (2, 1, "17: 201 Created: phim mới", "reply"),
         (1, 0, "18: Hiển thị phim mới", "reply"),
         (2, 1, "19: 422 Dữ liệu hoặc danh mục không hợp lệ", "reply"),
         (1, 0, "20: Hiển thị lỗi và giữ biểu mẫu", "reply"),
     ],
     [("break", "[Phiên không hợp lệ / thiếu quyền films.manage]", 10, 11, None),
      ("alt", "[Dữ liệu và danh mục hợp lệ]", 14, 19, [(18, "[else: dữ liệu / danh mục không hợp lệ]")])]),

    ("seq_02_add_seat.png",
     [("actor", "Nhân viên quản lý"), ("boundary", "Web / Gateway\n: SeatView"), ("control", "cinema-service\n: SeatService"),
      ("control", "identity-service\n: AuthService"), ("control", "booking-service\n: SalesCheckAPI"), ("entity", "cinema_db\n: SeatRepository")],
     [
         (0, 1, "1: Nhập sơ đồ ghế mới và Lưu", "sync"),
         (1, 2, "2: POST /admin/rooms/{roomId}/seats", "sync"),
         (2, 3, "3: POST /internal/v1/auth/introspect (rooms.manage)", "sync"),
         (3, 2, "4: Principal hợp lệ / từ chối", "reply"),
         (2, 1, "5: 401/403 Từ chối truy cập", "reply"),
         (1, 0, "6: Thông báo lỗi phân quyền", "reply"),
         (2, 4, "7: Kiểm tra đồng bộ phòng chưa có ghế BOOKED", "sync"),
         (4, 2, "8: Trạng thái phòng hợp lệ / 409 xung đột", "reply"),
         (2, 5, "9: Kiểm tra trùng seat_name & sức chứa phòng", "sync"),
         (5, 2, "10: Kết quả kiểm tra", "reply"),
         (2, 5, "11: INSERT seats; COMMIT cinema_db", "sync"),
         (5, 2, "12: Danh sách ghế đã lưu", "reply"),
         (2, 1, "13: 201 Created: sơ đồ ghế mới", "reply"),
         (1, 0, "14: Cập nhật sơ đồ ghế hiển thị", "reply"),
         (2, 1, "15: 409/422 Lỗi xung đột hoặc vượt sức chứa", "reply"),
         (1, 0, "16: Hiển thị thông báo lỗi", "reply"),
     ],
     [("break", "[Không đủ quyền rooms.manage]", 4, 5, None),
      ("alt", "[Không xung đột và hợp lệ]", 10, 15, [(14, "[else: xung đột đơn đang mở bán / trùng ghế]")])]),

    ("seq_03_create_showtime.png",
     [("actor", "Nhân viên quản lý"), ("boundary", "Web / Gateway\n: ShowtimeView"), ("control", "cinema-service\n: ShowtimeService"),
      ("control", "catalog-service\n: CatalogAPI"), ("entity", "cinema_db\n: ShowtimeRepo"), ("control", "booking-service\n: SeatInitAPI")],
     [
         (0, 1, "1: Chọn phim, phòng, định dạng và khung giờ", "sync"),
         (1, 2, "2: POST /admin/showtimes", "sync"),
         (2, 2, "3: Xác thực quyền showtimes.manage qua identity-service", "self"),
         (2, 3, "4: POST /internal/v1/films/matches (film_id, format_id)", "sync"),
         (3, 2, "5: Thông tin phim, thời lượng, định dạng", "reply"),
         (2, 4, "6: Kiểm tra trùng lịch phòng & lưu showtimes", "sync"),
         (4, 2, "7: showtime_id; COMMIT cinema_db", "reply"),
         (2, 5, "8: Khởi tạo seat_status AVAILABLE cho suất chiếu", "sync"),
         (5, 2, "9: Xác nhận sẵn sàng mở bán", "reply"),
         (2, 1, "10: 201 Created: suất chiếu đã tạo", "reply"),
         (1, 0, "11: Hiển thị suất chiếu mới", "reply"),
         (2, 1, "12: 409/422 Lỗi trùng lịch hoặc sai định dạng", "reply"),
         (1, 0, "13: Hiển thị lỗi, không lưu suất chiếu", "reply"),
     ],
     [("alt", "[Phim, định dạng và khung giờ hợp lệ]", 5, 12, [(11, "[else: trùng lịch / định dạng không hợp lệ]")])]),

    ("seq_04_update_seat_price.png",
     [("actor", "Nhân viên quản lý"), ("boundary", "Web / Gateway\n: PriceView"), ("control", "cinema-service\n: SeatTypeService"),
      ("control", "booking-service\n: SalesCheckAPI"), ("entity", "cinema_db\n: SeatTypeRepo")],
     [
         (0, 1, "1: Nhập giá mới cho loại ghế", "sync"),
         (1, 2, "2: PUT /admin/prices/{id}", "sync"),
         (2, 2, "3: Xác thực seat_types.manage qua identity-service & giá >= 0", "self"),
         (2, 3, "4: Kiểm tra đồng bộ HTTP không có xung đột mở bán", "sync"),
         (3, 2, "5: Kết quả kiểm tra (OK / 409 Conflict)", "reply"),
         (2, 4, "6: UPDATE seat_types.base_price; COMMIT cinema_db", "sync"),
         (4, 2, "7: Giá loại ghế đã cập nhật", "reply"),
         (2, 1, "8: 200 OK: bảng giá đã cập nhật", "reply"),
         (1, 0, "9: Hiển thị giá mới (vé/đơn cũ giữ nguyên snapshot)", "reply"),
         (2, 1, "10: 403/409/422 Lỗi quyền, xung đột hoặc giá âm", "reply"),
         (1, 0, "11: Hiển thị lỗi, giữ nguyên giá cũ", "reply"),
     ],
     [("alt", "[Quyền, giá >= 0 và không xung đột]", 5, 10, [(9, "[else: từ chối cập nhật]")])]),

    ("seq_05_view_reports.png",
     [("actor", "Quản trị viên"), ("boundary", "Web\n: ReportView"), ("control", "API Gateway\n: ReportAggregator"),
      ("control", "identity-service\n: AuthService"), ("control", "Owner APIs\n(Booking/Cinema/Catalog/Review)")],
     [
         (0, 1, "1: Chọn khoảng ngày, phim, rạp cần thống kê", "sync"),
         (1, 2, "2: GET /admin/reports?from=...&to=...", "sync"),
         (2, 3, "3: POST /internal/v1/auth/introspect (reports.view)", "sync"),
         (3, 2, "4: Principal hợp lệ / từ chối", "reply"),
         (2, 1, "5: 401/403 Từ chối truy cập", "reply"),
         (1, 0, "6: Thông báo lỗi quyền", "reply"),
         (2, 4, "7: Gọi song song (asyncio.gather) API thống kê 4 miền", "sync"),
         (4, 2, "8: Doanh thu, vé bán, tỷ lệ ghế và cảm xúc", "reply"),
         (2, 2, "9: Hợp nhất JSON/CSV kèm mốc thời gian", "self"),
         (2, 1, "10: 200 OK: dữ liệu báo cáo tổng hợp", "reply"),
         (1, 0, "11: Hiển thị biểu đồ và bảng thống kê", "reply"),
     ],
     [("break", "[Không đủ quyền reports.view]", 4, 5, None)]),

    ("seq_06_staff_verify_checkin.png",
     [("actor", "Nhân viên bán vé"), ("boundary", "Web / Gateway\n: StaffOrderView"), ("control", "booking-service\n: BookingService"),
      ("control", "identity-service\n: AuthService"), ("entity", "booking_db\n: Booking & TicketRepo")],
     [
         (0, 1, "1: Nhập mã đơn hoặc mã vé của khách", "sync"),
         (1, 2, "2: GET /bookings/{id} hoặc GET /tickets/booking/{id}", "sync"),
         (2, 3, "3: POST /internal/v1/auth/introspect (tickets.check_in)", "sync"),
         (3, 2, "4: Principal hợp lệ / từ chối", "reply"),
         (2, 1, "5: 401/403 Từ chối truy cập", "reply"),
         (1, 0, "6: Thông báo lỗi quyền", "reply"),
         (2, 4, "7: Truy vấn đơn và vé snapshot từ booking_db", "sync"),
         (4, 2, "8: Thông tin đơn, ghế, mã vé, trạng thái", "reply"),
         (2, 1, "9: 200 OK: chi tiết đơn và trạng thái vé", "reply"),
         (1, 0, "10: Hiển thị thông tin đối chiếu với khách", "reply"),
         (0, 1, "11: Chọn Xác nhận vào rạp (Check-in)", "sync"),
         (1, 2, "12: POST /tickets/{ticket_code}/check-in", "sync"),
         (2, 4, "13: UPDATE tickets SET status='USED' WHERE status='ISSUED'", "sync"),
         (4, 2, "14: Vé đã check-in / 409 đã sử dụng trước đó", "reply"),
         (2, 1, "15: 200 OK hoặc 409 Conflict", "reply"),
         (1, 0, "16: Hiển thị kết quả check-in", "reply"),
     ],
     [("break", "[Không đủ quyền tickets.check_in]", 4, 5, None),
      ("alt", "[Đơn hợp lệ và khách check-in]", 10, 15, None)]),

    ("seq_07_staff_support_lookup.png",
     [("actor", "Nhân viên bán vé"), ("boundary", "Web / Gateway\n: SupportView"), ("control", "catalog-service\n: FilmAPI"),
      ("control", "cinema-service\n: CinemaAPI"), ("control", "booking-service\n: SeatAPI")],
     [
         (0, 1, "1: Nhận câu hỏi của khách và nhập từ khóa", "sync"),
         (1, 2, "2: GET /films/?search=keyword", "sync"),
         (2, 1, "3: Danh sách phim, thể loại, thời lượng", "reply"),
         (1, 3, "4: GET /showtimes?film_id=... & GET /seat-types/room/{roomId}", "sync"),
         (3, 1, "5: Suất chiếu, phòng chiếu và giá vé theo loại ghế", "reply"),
         (1, 4, "6: GET /seats/showtime/{showtimeId}/available-count", "sync"),
         (4, 1, "7: Số ghế còn trống hiện thời", "reply"),
         (1, 0, "8: Hiển thị thông tin đầy đủ để nhân viên giải đáp", "reply"),
     ],
     None),

    ("seq_08_customer_browse_movies.png",
     [("actor", "Khách vãng lai / Khách hàng"), ("boundary", "Web / Gateway\n: CatalogView"), ("control", "catalog-service\n: FilmAPI"),
      ("control", "review-service\n: ReviewAPI"), ("control", "cinema-service\n: CinemaAPI"), ("control", "booking-service\n: SeatAPI")],
     [
         (0, 1, "1: Nhập từ khóa hoặc lọc danh sách phim", "sync"),
         (1, 2, "2: GET /films/?search=keyword", "sync"),
         (2, 1, "3: Danh sách phim phù hợp", "reply"),
         (1, 0, "4: Hiển thị danh sách phim", "reply"),
         (0, 1, "5: Chọn xem chi tiết một phim", "sync"),
         (1, 2, "6: GET /films/{filmId}", "sync"),
         (2, 1, "7: Chi tiết phim, thể loại, định dạng", "reply"),
         (1, 3, "8: GET /films/{filmId}/reviews & /sentiment-summary", "sync"),
         (3, 1, "9: Đánh giá công khai và tổng hợp cảm xúc", "reply"),
         (1, 4, "10: GET /showtimes?film_id=...", "sync"),
         (4, 1, "11: Danh sách suất chiếu và giá vé", "reply"),
         (1, 5, "12: GET /seats/showtime/{showtimeId}", "sync"),
         (5, 1, "13: Sơ đồ ghế trống/đã giữ/đã bán (ẩn danh tính)", "reply"),
         (1, 0, "14: Hiển thị chi tiết phim, cảm xúc, suất và sơ đồ ghế", "reply"),
     ],
     [("alt", "[Có suất đang mở bán]", 11, 13, None)]),

    ("seq_09a_booking_hold_create.png",
     [("actor", "Khách hàng"), ("boundary", "Web / Gateway\n: BookingView"), ("control", "booking-service\n: BookingService"),
      ("entity", "booking-redis\n: LuaHoldStore"), ("control", "cinema & catalog\n: OwnerPriceAPI"), ("entity", "booking_db\n: BookingRepo")],
     [
         (0, 1, "1: Chọn suất chiếu và các ghế mong muốn", "sync"),
         (1, 2, "2: POST /seats/hold (showtime_id, seat_ids)", "sync"),
         (2, 5, "3: Kiểm tra seat_status chưa BOOKED trong booking_db", "sync"),
         (5, 2, "4: Các ghế đang AVAILABLE", "reply"),
         (2, 3, "5: Chạy Lua script giữ toàn bộ danh sách ghế (TTL 600s)", "sync"),
         (3, 2, "6: Giữ thành công cho user_id / 409 xung đột", "reply"),
         (2, 1, "7: 409 Conflict: Ghế đã có người giữ hoặc đặt", "reply"),
         (1, 0, "8: Yêu cầu chọn lại ghế", "reply"),
         (2, 1, "9: Trả trạng thái giữ ghế và thời hạn 600s", "reply"),
         (1, 0, "10: Hiển thị ghế đang giữ và đồng hồ đếm ngược", "reply"),
         (0, 1, "11: Xác nhận ghế, món (nếu có) và tạo đơn", "sync"),
         (1, 2, "12: POST /bookings (Idempotency-Key)", "sync"),
         (2, 3, "13: Kiểm tra khóa giữ trên Redis thuộc đúng user_id", "sync"),
         (3, 2, "14: Khóa giữ hợp lệ", "reply"),
         (2, 4, "15: Đọc giá ghế (cinema) và giá đồ ăn (catalog)", "sync"),
         (4, 2, "16: Giá hiện hành tại thời điểm tạo đơn", "reply"),
         (2, 5, "17: Lưu Booking (PENDING), Ticket, BookingFoodItem, outbox CheckoutCreated.v1", "sync"),
         (5, 2, "18: booking_id, total_amount, expires_at; COMMIT", "reply"),
         (2, 1, "19: 201 Created: thông tin đơn chờ thanh toán", "reply"),
         (1, 0, "20: Chuyển sang bước thanh toán VNPay", "reply"),
     ],
     [("break", "[Ghế xung đột / không còn trống]", 6, 7, None)]),

    ("seq_09b_booking_vnpay_issue.png",
     [("actor", "Khách hàng"), ("boundary", "Web / Gateway\n: PaymentView"), ("control", "payment-service\n: PaymentService"),
      ("boundary", "VNPay Sandbox\n: Gateway"), ("control", "RabbitMQ\n: /cinema-public"), ("control", "booking-service\n: PaymentWorker"), ("control", "notification-service\n: MailWorker")],
     [
         (0, 1, "1: Chọn thanh toán qua VNPay", "sync"),
         (1, 2, "2: POST /payment/vnpay-url (booking_id)", "sync"),
         (2, 5, "3: GET /internal/v1/checkouts/{booking_id}", "sync"),
         (5, 2, "4: booking_version, amount, deadline, user_id", "reply"),
         (2, 1, "5: URL VNPay đã ký HMAC-SHA512", "reply"),
         (1, 3, "6: Chuyển trình duyệt sang cổng VNPay", "sync"),
         (0, 3, "7: Nhập thông tin thẻ thử nghiệm và xác nhận", "sync"),
         (3, 2, "8: GET/POST /payment/vnpay-ipn (tham số + chữ ký)", "sync"),
         (2, 2, "9: Xác minh HMAC-SHA512, lưu bảng payments (PAID), outbox PaymentCaptured.v1", "self"),
         (2, 3, "10: Trả RspCode='00' cho IPN", "reply"),
         (2, 4, "11: Phát PaymentCaptured.v1 từ outbox", "sync"),
         (4, 5, "12: Giao PaymentCaptured.v1 tới booking.payment.v1", "sync"),
         (5, 5, "13: Chống lặp inbox; UPDATE seat_status='BOOKED' (optimistic version), CONFIRMED, ISSUED", "self"),
         (5, 4, "14: Phát PaymentBookingResult.v1 & BookingConfirmationEmailRequested.v1", "sync"),
         (4, 2, "15: Cập nhật payments.fulfillment_outcome (CONFIRMED/REJECTED)", "sync"),
         (4, 6, "16: Giao yêu cầu email (/cinema-private) và gửi SMTP", "sync"),
         (3, 1, "17: Return URL /payment-result và kiểm tra GET /payment/status/{id}", "sync"),
         (1, 0, "18: Hiển thị vé điện tử đã phát hành (ISSUED)", "reply"),
     ],
     [("par", "[Xử lý bất đồng bộ IPN và Return URL]", 7, 16, None)]),

    ("seq_10_food_combos.png",
     [("actor", "Khách hàng"), ("boundary", "Web / Gateway\n: FoodView"), ("control", "catalog-service\n: FoodCatalogAPI"),
      ("entity", "catalog_db\n: FoodRepo"), ("control", "booking-service\n: BookingService")],
     [
         (0, 1, "1: Mở bước chọn bỏng, nước và combo sau khi giữ ghế", "sync"),
         (1, 2, "2: GET /food-items", "sync"),
         (2, 3, "3: SELECT food_items, combo_items (is_active=true)", "sync"),
         (3, 2, "4: Danh sách món và thành phần combo", "reply"),
         (2, 1, "5: Thực đơn hiện hành", "reply"),
         (1, 0, "6: Hiển thị combo, bỏng và nước", "reply"),
         (0, 1, "7: Chọn món/số lượng và xác nhận tiếp tục", "sync"),
         (1, 2, "8: POST /food-items/quote (kiểm tra giá tham khảo)", "sync"),
         (2, 1, "9: Chi tiết món và tổng tiền đồ ăn", "reply"),
         (1, 4, "10: POST /bookings (kèm seat_ids và food_items)", "sync"),
         (4, 2, "11: GET /internal/v1/food-items/resolve (chốt giá server)", "sync"),
         (2, 4, "12: Giá và snapshot thành phần hợp lệ", "reply"),
         (4, 1, "13: 201 Created: đơn đã lưu snapshot vé và đồ ăn", "reply"),
         (1, 0, "14: Chuyển sang bước thanh toán", "reply"),
     ],
     None),

    ("seq_11_register.png",
     [("actor", "Khách vãng lai"), ("boundary", "Web / Gateway\n: RegisterView"), ("control", "identity-service\n: AuthService"),
      ("entity", "identity_db\n: UserRepository")],
     [
         (0, 1, "1: Nhập họ tên, email, tên đăng nhập, mật khẩu", "sync"),
         (1, 2, "2: POST /auth/register", "sync"),
         (2, 3, "3: Kiểm tra trùng username/email", "sync"),
         (3, 2, "4: Hợp lệ / đã tồn tại", "reply"),
         (2, 2, "5: Băm mật khẩu bằng bcrypt và gán vai trò USER", "self"),
         (2, 3, "6: INSERT users (is_active=true); COMMIT", "sync"),
         (3, 2, "7: Thông tin tài khoản mới", "reply"),
         (2, 1, "8: 201 Created: đăng ký thành công", "reply"),
         (1, 0, "9: Chuyển sang đăng nhập", "reply"),
         (2, 1, "10: 409/422 Tài khoản hoặc email đã tồn tại", "reply"),
         (1, 0, "11: Hiển thị lỗi nhập liệu", "reply"),
     ],
     [("alt", "[Thông tin định danh chưa tồn tại]", 4, 10, [(9, "[else: trùng tên đăng nhập hoặc email]")])]),

    ("seq_12_login.png",
     [("actor", "Người dùng"), ("boundary", "Web / Gateway\n: LoginView"), ("control", "identity-service\n: AuthService"),
      ("entity", "identity_db\n: SessionRepository")],
     [
         (0, 1, "1: Nhập tên đăng nhập/email và mật khẩu", "sync"),
         (1, 2, "2: POST /auth/login", "sync"),
         (2, 3, "3: Tìm tài khoản theo username/email", "sync"),
         (3, 2, "4: User + password_hash + is_active + role", "reply"),
         (2, 2, "5: Kiểm tra bcrypt & trạng thái hoạt động (is_active)", "self"),
         (2, 3, "6: Lưu login_sessions (SHA-256 refresh_digest)", "sync"),
         (3, 2, "7: Phiên đăng nhập đã lưu", "reply"),
         (2, 1, "8: Access token JWT (HS256, kid) + Set-Cookie refresh_token (HttpOnly)", "reply"),
         (1, 0, "9: Đăng nhập thành công", "reply"),
         (2, 1, "10: 401/403 Sai mật khẩu hoặc tài khoản bị khóa", "reply"),
         (1, 0, "11: Hiển thị thông báo lỗi đăng nhập", "reply"),
     ],
     [("alt", "[Xác thực hợp lệ và tài khoản đang hoạt động]", 5, 10, [(9, "[else: sai thông tin / bị khóa]")])]),

    ("seq_13_profile_password.png",
     [("actor", "Khách hàng"), ("boundary", "Web / Gateway\n: AccountView"), ("control", "identity-service\n: AccountService"),
      ("entity", "identity_db\n: User & SessionRepo")],
     [
         (0, 1, "1: Chọn cập nhật hồ sơ hoặc đổi mật khẩu (thiết kế mục tiêu)", "sync"),
         (1, 2, "2: PUT /auth/profile hoặc POST /auth/change-password", "sync"),
         (2, 3, "3: Xác thực phiên JWT & kiểm tra tài khoản hiện tại", "sync"),
         (3, 2, "4: User đang hoạt động", "reply"),
         (2, 2, "5: Kiểm tra mật khẩu cũ (nếu đổi mật khẩu) & dữ liệu hợp lệ", "self"),
         (2, 3, "6: UPDATE users (chỉ trường hồ sơ / password_hash) & thu hồi phiên cũ", "sync"),
         (3, 2, "7: Đã lưu; COMMIT identity_db", "reply"),
         (2, 1, "8: 200 OK: cập nhật thành công", "reply"),
         (1, 0, "9: Hiển thị thông báo thành công", "reply"),
         (2, 1, "10: 400/401 Mật khẩu cũ sai hoặc phiên hết hạn", "reply"),
         (1, 0, "11: Hiển thị thông báo lỗi", "reply"),
     ],
     [("alt", "[Phiên và dữ liệu hợp lệ]", 5, 10, [(9, "[else: sai mật khẩu cũ / dữ liệu lỗi]")])]),

    ("seq_14_booking_history.png",
     [("actor", "Khách hàng"), ("boundary", "Web / Gateway\n: HistoryView"), ("control", "booking-service\n: BookingService"),
      ("control", "identity-service\n: AuthService"), ("entity", "booking_db\n: Booking & TicketRepo")],
     [
         (0, 1, "1: Mở trang Thông tin & đơn vé", "sync"),
         (1, 2, "2: GET /bookings", "sync"),
         (2, 3, "3: POST /internal/v1/auth/introspect", "sync"),
         (3, 2, "4: user_id đã xác thực", "reply"),
         (2, 4, "5: SELECT bookings, tickets, booking_food_items WHERE user_id=?", "sync"),
         (4, 2, "6: Danh sách đơn và vé snapshot của khách", "reply"),
         (2, 1, "7: 200 OK: lịch sử đơn đặt vé", "reply"),
         (1, 0, "8: Hiển thị danh sách đơn và vé điện tử", "reply"),
         (0, 1, "9: Chọn xem chi tiết một đơn cụ thể", "sync"),
         (1, 2, "10: GET /bookings/{id} & GET /tickets/booking/{id}", "sync"),
         (2, 4, "11: Kiểm tra booking.user_id == principal.user_id", "sync"),
         (4, 2, "12: Chi tiết đơn & vé hoặc 403/404", "reply"),
         (2, 1, "13: Chi tiết đơn và mã QR vé điện tử", "reply"),
         (1, 0, "14: Hiển thị chi tiết đơn và vé", "reply"),
     ],
     [("alt", "[Đơn thuộc đúng tài khoản]", 11, 13, None)]),

    ("seq_15_chatbot_live_data.png",
     [("actor", "Khách hàng"), ("boundary", "Web / Gateway\n: ChatView"), ("control", "ai-service\n: ChatService"),
      ("entity", "ai-redis & ai_db\n: ChatStore"), ("control", "OpenAI GPT\n(Responses API)"), ("control", "Owner APIs\n(Catalog/Cinema/Booking/Review)")],
     [
         (0, 1, "1: Gửi câu hỏi về phim, suất chiếu, giá vé hoặc ghế trống", "sync"),
         (1, 2, "2: POST /ai/chat (conversation_id, message)", "sync"),
         (2, 2, "3: Xác thực phiên qua identity-service", "self"),
         (2, 3, "4: Kiểm tra rate limit (ai-redis) & đọc ai_conversations (ai_db)", "sync"),
         (3, 2, "5: Ngữ cảnh hội thoại gần nhất", "reply"),
         (2, 4, "6: Lập kế hoạch trích xuất nhu cầu / gọi tool (tối đa 3 bước)", "sync"),
         (4, 2, "7: Intent & tham số tra cứu", "reply"),
         (2, 5, "8: Gọi private read APIs (Catalog, Cinema, Booking, Review)", "sync"),
         (5, 2, "9: Dữ liệu suất, giá, ghế trống, đánh giá hiện thời", "reply"),
         (2, 4, "10: Tổng hợp câu trả lời bám sát dữ liệu đã lấy", "sync"),
         (4, 2, "11: Câu trả lời có căn cứ", "reply"),
         (2, 3, "12: Lưu lượt hỏi/đáp vào ai_messages (ai_db)", "sync"),
         (2, 1, "13: Trả câu trả lời và dữ liệu tra cứu", "reply"),
         (1, 0, "14: Hiển thị phản hồi trong khung chat", "reply"),
         (2, 3, "15: Lưu câu hỏi làm rõ hoặc thông báo giới hạn", "sync"),
         (2, 1, "16: Trả câu hỏi làm rõ (không tự chọn ghế/thanh toán)", "reply"),
         (1, 0, "17: Hiển thị hướng dẫn tiếp theo", "reply"),
     ],
     [("alt", "[Đủ dữ kiện và tra cứu thành công]", 7, 16, [(14, "[else: thiếu dữ kiện / ngoài phạm vi / lỗi]")])]),

    ("seq_16_chatbot_rag_docs.png",
     [("actor", "Khách hàng"), ("boundary", "Web / Gateway\n: ChatView"), ("control", "ai-service\n: ChatService"),
      ("entity", "ai_db\n: KnowledgeRepo"), ("control", "OpenAI GPT\n(Responses API)")],
     [
         (0, 1, "1: Gửi câu hỏi hướng dẫn đặt vé, chính sách hoặc điện ảnh", "sync"),
         (1, 2, "2: POST /ai/chat (conversation_id, message)", "sync"),
         (2, 2, "3: Xác thực qua identity-service & kiểm tra rate limit (ai-redis)", "self"),
         (2, 3, "4: Truy xuất ai_chunks (lọc approved=true, effective_at)", "sync"),
         (3, 2, "5: Top-k đoạn trích kèm nguồn & số trang PDF / rỗng", "reply"),
         (2, 4, "6: Chọn đoạn bằng chứng phù hợp & sinh câu trả lời kèm citation ID", "sync"),
         (4, 2, "7: GroundedAnswer (nội dung + citation IDs)", "reply"),
         (2, 2, "8: Kiểm tra lại citation ID & đối chiếu đoạn nguồn gốc", "self"),
         (2, 3, "9: Lưu lượt hỏi/đáp + metadata trích dẫn vào ai_messages", "sync"),
         (2, 1, "10: Trả câu trả lời kèm nguồn kiểm chứng", "reply"),
         (1, 0, "11: Hiển thị câu trả lời và trích dẫn nguồn", "reply"),
         (2, 3, "12: Lưu phản hồi từ chối do thiếu căn cứ", "sync"),
         (2, 1, "13: Thông báo thiếu căn cứ trong tài liệu đã duyệt", "reply"),
         (1, 0, "14: Hiển thị thông báo giới hạn", "reply"),
     ],
     [("alt", "[Có tài liệu approved & đủ căn cứ]", 5, 13, [(11, "[else: thiếu căn cứ / ngoài tài liệu]")])]),

    ("seq_17_review_sentiment.png",
     [("actor", "Khách hàng"), ("boundary", "Web / Gateway\n: ReviewView"), ("control", "review-service\n: ReviewAPI"),
      ("control", "booking-service\n: VerifiedCheck"), ("entity", "review_db\n: ReviewRepo"), ("control", "review-worker\n: SentimentWorker")],
     [
         (0, 1, "1: Gửi đánh giá phim (nội dung, số sao)", "sync"),
         (1, 2, "2: POST /films/{filmId}/reviews", "sync"),
         (2, 3, "3: POST /internal/v1/booking-read/verified (kiểm tra điều kiện)", "sync"),
         (3, 2, "4: Xác nhận đủ điều kiện đánh giá", "reply"),
         (2, 4, "5: Lưu reviews (content_version) & hàng đợi phân tích", "sync"),
         (4, 2, "6: review_id, moderation_status", "reply"),
         (2, 1, "7: 201 Created: đánh giá đã ghi nhận", "reply"),
         (1, 0, "8: Hiển thị đánh giá (đang chờ phân tích cảm xúc)", "reply"),
         (5, 4, "9: Poll hàng đợi (FOR UPDATE SKIP LOCKED + lease)", "sync"),
         (4, 5, "10: Bản ghi review cần phân tích", "reply"),
         (5, 5, "11: Chạy LR -> fallback ViSoBERT (nếu điểm < ngưỡng 0.65)", "self"),
         (5, 4, "12: Lưu review_sentiments (khớp content_version, model_version)", "sync"),
         (4, 5, "13: Hoàn tất tác vụ", "reply"),
     ],
     [("par", "[Xử lý suy luận cảm xúc bất đồng bộ bởi review-worker]", 8, 12, None)]),
]


# ==============================================================================
# 4. ARCHITECTURE, OUTBOX/INBOX, CI DIAGRAMS FOR 8 MICROSERVICES
# ==============================================================================
def draw_card(draw, x1, y1, x2, y2, header, body_lines, h_color=ARCH_BLUE, fill=ARCH_LIGHT_BLUE, outline=ARCH_BLUE):
    draw.rounded_rectangle([x1, y1, x2, y2], radius=10, fill=fill, outline=outline, width=2)
    hh = 36
    draw.rounded_rectangle([x1, y1, x2, y1 + hh], radius=10, fill=h_color, outline=outline, width=2)
    draw.rectangle([x1, y1 + hh - 10, x2, y1 + hh], fill=h_color)
    draw.line([(x1, y1 + hh), (x2, y1 + hh)], fill=outline, width=2)
    draw_centered_text(draw, (x1 + x2) / 2, y1 + hh / 2, header, font(17, bold=True), fill=WHITE)
    draw_centered_text(draw, (x1 + x2) / 2, (y1 + hh + y2) / 2, "\n".join(body_lines), font(15), fill=BLACK, line_gap=5)


def render_arch_8svc():
    W, H = 2200, 1320
    img = Image.new("RGB", (W, H), WHITE)
    draw = ImageDraw.Draw(img)
    draw_centered_text(draw, W / 2, 42, "KIẾN TRÚC TRIỂN KHAI HỆ THỐNG CINEMA BOOKING (8 MICROSERVICES)", font(26, bold=True), fill=ARCH_BLUE)

    # Left column: User -> Web -> Gateway
    draw_card(draw, 45, 290, 275, 445, "Người dùng", ["Khách hàng / Vãng lai", "Nhân viên / Quản trị"], ARCH_BLUE, WHITE, ARCH_BLUE)
    draw_card(draw, 325, 280, 585, 455, "Frontend (web)", ["React 19 + Vite 6", "Tailwind CSS 4", "Nginx (:5173 -> :80)"], ARCH_BLUE, ARCH_LIGHT_BLUE, ARCH_BLUE)
    draw_card(draw, 635, 270, 915, 465, "API Gateway", ["FastAPI Proxy (:8080)", "Định tuyến public API", "Tổng hợp /admin/reports", "Chặn /internal/*"], ARCH_BLUE, ARCH_LIGHT_BLUE, ARCH_BLUE)

    # Arrows between left cards
    for (x1, x2, lbl) in [(275, 325, "HTTP"), (585, 635, "/api"), (915, 975, "REST")]:
        draw.line([(x1, 368), (x2, 368)], fill=ARCH_BLUE, width=3)
        draw_arrow_head(draw, x1, 368, x2, 368, fill=ARCH_BLUE, open_head=False, size=12)
        draw_centered_text(draw, (x1 + x2) / 2, 344, lbl, font(15, bold=True), fill=ARCH_BLUE)

    # Backend container (8 microservices)
    bx1, by1, bx2, by2 = 975, 100, 1730, 920
    draw.rounded_rectangle([bx1, by1, bx2, by2], radius=14, fill=WHITE, outline=ARCH_BLUE, width=3)
    draw_centered_text(draw, (bx1 + bx2) / 2, by1 + 28, "BACKEND — 8 MICROSERVICES (FastAPI, 29 bảng nghiệp vụ chính)", font(19, bold=True), fill=ARCH_BLUE)

    svcs = [
        ("identity-service :8084", ["identity_db (5 bảng)", "JWT, RBAC, Sessions"]),
        ("catalog-service :8085", ["catalog_db (7 bảng)", "Phim, Thể loại, Đồ ăn"]),
        ("cinema-service :8086", ["cinema_db (6 bảng)", "Rạp, RoomType, Ghế, Suất"]),
        ("booking-service :8087", ["booking_db (4 bảng)", "Đơn, Ticket, SeatStatus"]),
        ("payment-service :8088", ["payment_db (1 bảng chính)", "VNPay & Fulfillment"]),
        ("review-service :8083", ["review_db (2 bảng)", "Đánh giá & Cảm xúc"]),
        ("ai-service :8082", ["ai_db (4 bảng) + ai-redis", "RAG, GPT, Graph (tùy chọn)"]),
        ("notification-service :8081", ["notification_db (1 bảng)", "Email SMTP Outbox/Inbox"]),
    ]
    cw, ch = 225, 155
    for idx, (hdr, lines) in enumerate(svcs):
        row, col = divmod(idx, 3)
        sx = bx1 + 25 + col * (cw + 18)
        sy = by1 + 65 + row * (ch + 20)
        draw_card(draw, sx, sy, sx + cw, sy + ch, hdr, lines)

    # Right column: RabbitMQ, Redis, 3rd party
    draw_card(draw, 1805, 125, 2155, 310, "RabbitMQ 4.1", ["vhost /cinema-public", "(Payment, Booking, Review)", "vhost /cinema-private", "(Email Outbox/Inbox)"], ARCH_RED, ARCH_LIGHT_RED, ARCH_RED)
    draw_card(draw, 1805, 355, 2155, 540, "Redis 7", ["booking-redis: Giữ ghế", "Lua TTL 600s (#115)", "ai-redis: Rate limit & cache"], ARCH_RED, ARCH_LIGHT_RED, ARCH_RED)
    draw_card(draw, 1805, 585, 2155, 780, "Dịch vụ bên thứ ba", ["VNPay Sandbox (IPN/Return)", "OpenAI API (Responses API)", "Mailpit (SMTP cục bộ :8025)"], ARCH_GREEN, ARCH_LIGHT_GREEN, ARCH_GREEN)

    # Connectors to right column
    for (cy, lbl, clr) in [(218, "AMQP", ARCH_RED), (448, "Redis", ARCH_RED), (682, "HTTPS", ARCH_GREEN)]:
        draw_dashed_line(draw, bx2, cy, 1805, cy, fill=clr, width=3)
        draw_arrow_head(draw, bx2, cy, 1805, cy, fill=clr, open_head=False, size=11)
        draw_centered_text(draw, (bx2 + 1805) / 2, cy - 20, lbl, font(15, bold=True), fill=clr)

    # Bottom summary boxes
    draw_card(
        draw, 45, 520, 915, 920,
        "Phân tách trách nhiệm chính (thiết kế mục tiêu #113–#120)",
        [
            "• Khách hàng: Xem phim, giữ ghế tạm bằng Redis Lua (TTL 600s),",
            "  chọn bỏng/nước, thanh toán VNPay, đánh giá phim & trợ lý AI.",
            "• Quản trị & Nhân viên: Quản lý danh mục, RoomType, phòng/ghế,",
            "  suất chiếu đồng bộ HTTP, duyệt đánh giá, tài liệu RAG & báo cáo.",
            "• Tổng hợp báo cáo tại Gateway: Kiểm tra quyền reports.view qua",
            "  Identity rồi gọi song song 4 dịch vụ nghiệp vụ (/admin/reports).",
            "• Tính nhất quán: Không JOIN xuyên CSDL; Outbox/Inbox qua RabbitMQ.",
        ],
        ARCH_DARK, ARCH_GRAY, ARCH_DARK
    )

    draw_card(
        draw, 45, 965, 2155, 1265,
        "Môi trường triển khai cục bộ — Docker Compose (Linux Containers)",
        [
            "• Mạng web-edge: kết nối container web (Nginx :5173) với API Gateway (:8080); tách biệt mạng nội bộ backend.",
            "• Mạng backend: 8 dịch vụ API độc lập, 8 cơ sở dữ liệu PostgreSQL 15 riêng, các worker bất đồng bộ, RabbitMQ 4.1, Redis 7 và Mailpit.",
            "• Giao tiếp đồng bộ sử dụng HTTP REST nội bộ kèm X-Service-Key; giao tiếp bất đồng bộ sử dụng Transactional Outbox + Inbox qua RabbitMQ.",
        ],
        ARCH_DARK, WHITE, ARCH_DARK
    )

    img.save(os.path.join(OUT_DIR, "arch_8_microservices.png"))


def render_outbox_inbox_8svc():
    W, H = 2200, 980
    img = Image.new("RGB", (W, H), WHITE)
    draw = ImageDraw.Draw(img)
    draw_centered_text(draw, W / 2, 42, "LUỒNG NHẤT QUÁN DỮ LIỆU: REDIS LUA HOLD & TRANSACTIONAL OUTBOX / INBOX", font(25, bold=True), fill=ARCH_BLUE)

    # Box 1: Payment Service
    draw.rounded_rectangle([40, 100, 560, 650], radius=12, fill=WHITE, outline=ARCH_BLUE, width=3)
    draw_centered_text(draw, 300, 130, "1. Xác minh thanh toán (payment-service)", font(18, bold=True), fill=ARCH_BLUE)
    draw_card(draw, 65, 165, 535, 285, "payment-service (IPN / Return VNPay)", ["Kiểm tra HMAC-SHA512, mã đơn & số tiền"])
    draw.line([(300, 285), (300, 330)], fill=ARCH_BLUE, width=3)
    draw_arrow_head(draw, 300, 285, 300, 330, fill=ARCH_BLUE, open_head=False)
    draw.rounded_rectangle([65, 330, 535, 625], radius=10, fill=ARCH_LIGHT_BLUE, outline=ARCH_BLUE, width=2)
    draw_centered_text(draw, 300, 355, "Cùng 1 giao dịch PostgreSQL (payment_db)", font(16, bold=True), fill=ARCH_BLUE)
    draw_card(draw, 85, 385, 290, 595, "Bảng payments", ["1 bảng duy nhất (#119)", "status = PAID", "fulfillment_outcome"], ARCH_BLUE, WHITE, ARCH_BLUE)
    draw_card(draw, 310, 385, 515, 595, "outbox_events", ["PaymentCaptured.v1", "status = PENDING"], ARCH_AMBER, ARCH_LIGHT_AMBER, ARCH_AMBER)

    # Box 2 & 3: Relay & RabbitMQ
    draw_card(draw, 640, 170, 970, 340, "2. payment-relay", ["Đọc outbox PENDING", "Phát sự kiện & chờ", "Publisher Confirm"])
    draw_card(draw, 640, 420, 970, 600, "3. RabbitMQ Broker", ["vhost /cinema-public", "& /cinema-private", "Định tuyến tin cậy"], ARCH_RED, ARCH_LIGHT_RED, ARCH_RED)

    draw.line([(515, 450), (640, 255)], fill=ARCH_AMBER, width=3)
    draw_arrow_head(draw, 515, 450, 640, 255, fill=ARCH_AMBER, open_head=False)
    draw.line([(805, 340), (805, 420)], fill=ARCH_RED, width=3)
    draw_arrow_head(draw, 805, 340, 805, 420, fill=ARCH_RED, open_head=False)

    # Box 4: Booking Worker
    draw.rounded_rectangle([1050, 100, 1730, 650], radius=12, fill=WHITE, outline=ARCH_GREEN, width=3)
    draw_centered_text(draw, 1390, 130, "4. Tiếp nhận & cấp vé (booking-service)", font(18, bold=True), fill=ARCH_GREEN)
    draw_card(draw, 1075, 165, 1705, 285, "booking-payment-consumer", ["Nhận PaymentCaptured.v1 -> Khóa Booking -> ACK"], ARCH_GREEN, ARCH_LIGHT_GREEN, ARCH_GREEN)
    draw.line([(970, 490), (1075, 230)], fill=ARCH_GREEN, width=3)
    draw_arrow_head(draw, 970, 490, 1075, 230, fill=ARCH_GREEN, open_head=False)

    draw.rounded_rectangle([1075, 330, 1705, 625], radius=10, fill=ARCH_LIGHT_GREEN, outline=ARCH_GREEN, width=2)
    draw_centered_text(draw, 1390, 355, "Cùng 1 giao dịch PostgreSQL (booking_db — Chống trùng lặp)", font(16, bold=True), fill=ARCH_GREEN)
    draw_card(draw, 1095, 385, 1280, 595, "inbox_events", ["Lưu event_id", "Chặn xử lý lặp"], ARCH_AMBER, ARCH_LIGHT_AMBER, ARCH_AMBER)
    draw_card(draw, 1295, 385, 1495, 595, "Đơn, Ghế, Vé", ["seat_status=BOOKED", "(optimistic version)", "CONFIRMED / ISSUED"], ARCH_GREEN, WHITE, ARCH_GREEN)
    draw_card(draw, 1510, 385, 1685, 595, "outbox_events", ["BookingResult.v1", "EmailRequested.v1"], ARCH_BLUE, ARCH_LIGHT_BLUE, ARCH_BLUE)

    # Right column: Notification, Payment Fulfillment, DLQ
    draw_card(draw, 1805, 130, 2155, 275, "notification-service", ["inbox_events -> delivery_jobs", "Gửi email xác nhận (SMTP)"])
    draw_card(draw, 1805, 310, 2155, 455, "payment-service (Fulfillment)", ["Nhận PaymentBookingResult.v1", "Cập nhật outcome CONFIRMED/REJECTED"])
    draw_card(draw, 1805, 495, 2155, 645, "Dead Letter Queue (DLQ)", ["Tiếp nhận sự kiện lỗi (poison)", "Hỗ trợ đối soát & replay có audit"], ARCH_RED, ARCH_LIGHT_RED, ARCH_RED)

    draw_dashed_line(draw, 1730, 200, 1805, 200, fill=ARCH_BLUE, width=3)
    draw_arrow_head(draw, 1730, 200, 1805, 200, fill=ARCH_BLUE, open_head=False)
    draw_dashed_line(draw, 1730, 380, 1805, 380, fill=ARCH_BLUE, width=3)
    draw_arrow_head(draw, 1730, 380, 1805, 380, fill=ARCH_BLUE, open_head=False)
    draw_dashed_line(draw, 970, 570, 1805, 570, fill=ARCH_RED, width=3)
    draw_arrow_head(draw, 970, 570, 1805, 570, fill=ARCH_RED, open_head=False)

    # Bottom explanation
    draw_card(
        draw, 40, 700, 2155, 925,
        "Cơ chế đảm bảo nhất quán trong luồng đặt vé & thanh toán (#114, #115, #118, #119)",
        [
            "• Giữ ghế tạm thời: Booking Service dùng Lua script nguyên tử trên booking-redis (TTL 600 giây) để giữ hoặc từ chối toàn bộ danh sách ghế.",
            "• Xác nhận ghế bền vững: Khi thanh toán thành công, seat_status cập nhật AVAILABLE -> BOOKED kèm kiểm tra version (optimistic locking) dưới UNIQUE (showtime_id, seat_id).",
            "• Chống cấp trùng vé: Bảng inbox_events bảo đảm cùng một giao dịch hợp lệ chỉ phát hành Ticket một lần duy nhất dù IPN hoặc thông điệp được gửi lại.",
        ],
        ARCH_DARK, ARCH_GRAY, ARCH_DARK
    )

    img.save(os.path.join(OUT_DIR, "outbox_inbox_8svc.png"))


def render_ci_pipeline_8svc():
    W, H = 2200, 880
    img = Image.new("RGB", (W, H), WHITE)
    draw = ImageDraw.Draw(img)
    draw_centered_text(draw, W / 2, 42, "QUY TRÌNH TÍCH HỢP VÀ KIỂM THỬ TỰ ĐỘNG (GITHUB ACTIONS CI)", font(25, bold=True), fill=ARCH_BLUE)

    draw_card(draw, 45, 270, 300, 440, "Lập trình viên", ["VS Code", "Git Commit / Push"], ARCH_DARK, WHITE, ARCH_DARK)
    draw_card(draw, 360, 250, 700, 460, "GitHub Repository", ["Sự kiện: push / pull_request", "Workflow: Cinema services", "(microservices-foundation.yml)"])
    draw.line([(300, 355), (360, 355)], fill=ARCH_BLUE, width=3)
    draw_arrow_head(draw, 300, 355, 360, 355, fill=ARCH_BLUE, open_head=False)

    # Runner container
    rx1, ry1, rx2, ry2 = 760, 100, 1690, 640
    draw.rounded_rectangle([rx1, ry1, rx2, ry2], radius=12, fill=WHITE, outline=ARCH_BLUE, width=3)
    draw_centered_text(draw, (rx1 + rx2) / 2, ry1 + 28, "GitHub Actions Runner (ubuntu-latest) — 3 Job kiểm thử độc lập", font(18, bold=True), fill=ARCH_BLUE)
    draw.line([(700, 355), (760, 355)], fill=ARCH_BLUE, width=3)
    draw_arrow_head(draw, 700, 355, 760, 355, fill=ARCH_BLUE, open_head=False)

    draw_card(draw, 795, 160, 1655, 295, "Job 1: gateway (Python 3.11)",
              ["pip install -r gateway/requirements-dev.txt  ->  python -m pytest gateway/tests -q",
               "Kiểm tra định tuyến gateway, giữ nguyên chữ ký VNPay và chặn /internal/*"])
    draw_card(draw, 795, 320, 1655, 455, "Job 2: frontend (Node.js 22 — apps/web)",
              ["npm ci  ->  npm test  ->  npm run lint  ->  npm run build",
               "Kiểm thử đơn vị, kiểm tra quy chuẩn mã nguồn và đóng gói bản dựng Vite"])
    draw_card(draw, 795, 480, 1655, 615, "Job 3: regression (Docker Compose)",
              ["1) prepare_messaging.py --test & chạy service-tests trong compose.migration-tests.yml",
               "2) git diff --exit-code xác minh contracts & schema sở hữu; 3) smoke test review-inference-smoke"],
              ARCH_GREEN, ARCH_LIGHT_GREEN, ARCH_GREEN)

    # Right outputs
    draw_card(draw, 1765, 160, 2155, 355, "Báo cáo kiểm thử (Artifact)",
              ["microservices-regression-report", "Định dạng JUnit XML", "(tmp/microservices-tests.xml:", "638 tests / 632 testcases, 0 lỗi)"],
              ARCH_AMBER, ARCH_LIGHT_AMBER, ARCH_AMBER)
    draw_card(draw, 1765, 415, 2155, 610, "Chạy thử cục bộ (Local)",
              ["Triển khai bằng Docker Compose", "(compose.yml) trên máy cục bộ", "Chưa cấu hình CD tự động lên", "máy chủ sản xuất bên ngoài"],
              ARCH_DARK, ARCH_GRAY, ARCH_DARK)

    draw_dashed_line(draw, 1690, 260, 1765, 260, fill=ARCH_AMBER, width=3)
    draw_arrow_head(draw, 1690, 260, 1765, 260, fill=ARCH_AMBER, open_head=False)
    draw_dashed_line(draw, 1690, 510, 1765, 510, fill=ARCH_DARK, width=3)
    draw_arrow_head(draw, 1690, 510, 1765, 510, fill=ARCH_DARK, open_head=False)

    draw_card(
        draw, 45, 690, 2155, 830,
        "Ghi chú phạm vi tự động hóa",
        [
            "Pipeline CI tự động kiểm tra chất lượng trước khi hợp nhất mã nguồn. Sau khi hợp nhất các thay đổi kiến trúc #115–#120,",
            "cấu hình compose.migration-tests.yml và bộ kiểm thử hồi quy sẽ được chạy lại để xác nhận tương thích hoàn chỉnh trên 8 dịch vụ.",
        ],
        ARCH_DARK, WHITE, ARCH_DARK
    )

    img.save(os.path.join(OUT_DIR, "ci_pipeline_8svc.png"))


def main():
    render_uc_overview()
    for spec in UC_SPECS:
        render_uc_detail(*spec)
    for spec in SEQ_SPECS:
        render_sequence(*spec)
    render_arch_8svc()
    render_outbox_inbox_8svc()
    render_ci_pipeline_8svc()
    print(f"Generated {1 + len(UC_SPECS) + len(SEQ_SPECS) + 3} clean diagrams in {OUT_DIR}")


if __name__ == "__main__":
    main()
