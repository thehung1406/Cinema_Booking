#!/usr/bin/env python3
"""Update d:\\Cinema_Booking\\docs\\Cinema Booking.docx from backup to match
8-microservice target architecture (#113-#120), drop UC08 counter sales,
add UC08 review moderation & UC16 film review, link UC13 to issue #124,
replace broken/watermark/outdated images, and normalize PTIT formatting."""

import copy
import os
import re
import zipfile
from lxml import etree
from PIL import Image

SRC_DOCX = r"d:\Cinema_Booking\docs\Cinema Booking.backup-2026-12-01.docx"
DST_DOCX = r"d:\Cinema_Booking\docs\Cinema Booking.docx"
IMG_DIR = r"d:\Cinema_Booking\docs\images\thesis"

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

W = f"{{{W_NS}}}"
R = f"{{{R_NS}}}"
WP = f"{{{WP_NS}}}"
A = f"{{{A_NS}}}"
PIC = f"{{{PIC_NS}}}"
EMU_PER_CM = 360000


def p_text(el):
    return "".join(t.text or "" for t in el.iter(f"{W}t"))


def p_style(el):
    st = el.find(f"{W}pPr/{W}pStyle")
    return st.get(f"{W}val") if st is not None else ""


def set_p_text(el, text, bold=None, italic=None, sz_half=None, style=None, align=None):
    """Replace runs inside paragraph <w:p> with a single clean run while keeping pPr."""
    pPr = el.find(f"{W}pPr")
    if pPr is None:
        pPr = etree.Element(f"{W}pPr")
        el.insert(0, pPr)
    if style is not None:
        ps = pPr.find(f"{W}pStyle")
        if ps is None:
            ps = etree.SubElement(pPr, f"{W}pStyle")
        ps.set(f"{W}val", style)
    if align is not None:
        jc = pPr.find(f"{W}jc")
        if jc is None:
            jc = etree.SubElement(pPr, f"{W}jc")
        jc.set(f"{W}val", align)
    for child in list(el):
        if child.tag != f"{W}pPr":
            el.remove(child)
    r = etree.SubElement(el, f"{W}r")
    rPr = etree.SubElement(r, f"{W}rPr")
    rf = etree.SubElement(rPr, f"{W}rFonts")
    rf.set(f"{W}ascii", "Times New Roman")
    rf.set(f"{W}hAnsi", "Times New Roman")
    rf.set(f"{W}cs", "Times New Roman")
    rf.set(f"{W}eastAsia", "Times New Roman")
    if bold:
        etree.SubElement(rPr, f"{W}b")
    elif bold is False:
        b = etree.SubElement(rPr, f"{W}b")
        b.set(f"{W}val", "0")
    if italic:
        etree.SubElement(rPr, f"{W}i")
    if sz_half is not None:
        sz = etree.SubElement(rPr, f"{W}sz")
        sz.set(f"{W}val", str(sz_half))
        szCs = etree.SubElement(rPr, f"{W}szCs")
        szCs.set(f"{W}val", str(sz_half))
    t = etree.SubElement(r, f"{W}t")
    if text.startswith(" ") or text.endswith(" "):
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t.text = text


def make_p(text, style="CinemaBody", bold=None, italic=None, sz_half=26, align=None,
           before=0, after=120, line=312, first_line=None, keep_next=False):
    p = etree.Element(f"{W}p")
    pPr = etree.SubElement(p, f"{W}pPr")
    if style:
        ps = etree.SubElement(pPr, f"{W}pStyle")
        ps.set(f"{W}val", style)
    if keep_next:
        etree.SubElement(pPr, f"{W}keepNext")
    sp = etree.SubElement(pPr, f"{W}spacing")
    sp.set(f"{W}before", str(before))
    sp.set(f"{W}after", str(after))
    sp.set(f"{W}line", str(line))
    sp.set(f"{W}lineRule", "auto")
    if first_line is not None:
        ind = etree.SubElement(pPr, f"{W}ind")
        ind.set(f"{W}firstLine", str(first_line))
    if align:
        jc = etree.SubElement(pPr, f"{W}jc")
        jc.set(f"{W}val", align)
    set_p_text(p, text, bold=bold, italic=italic, sz_half=sz_half, style=style, align=align)
    return p


def make_table(headers, rows, col_widths):
    tbl = etree.Element(f"{W}tbl")
    tblPr = etree.SubElement(tbl, f"{W}tblPr")
    ts = etree.SubElement(tblPr, f"{W}tblStyle")
    ts.set(f"{W}val", "LiBang")
    tw = etree.SubElement(tblPr, f"{W}tblW")
    tw.set(f"{W}w", str(sum(col_widths)))
    tw.set(f"{W}type", "dxa")
    tl = etree.SubElement(tblPr, f"{W}tblLayout")
    tl.set(f"{W}type", "fixed")
    # Borders fallback
    tb = etree.SubElement(tblPr, f"{W}tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        b = etree.SubElement(tb, f"{W}{side}")
        b.set(f"{W}val", "single")
        b.set(f"{W}sz", "4")
        b.set(f"{W}space", "0")
        b.set(f"{W}color", "999999")
    grid = etree.SubElement(tbl, f"{W}tblGrid")
    for cw in col_widths:
        gc = etree.SubElement(grid, f"{W}gridCol")
        gc.set(f"{W}w", str(cw))

    def add_row(cells, is_header=False):
        tr = etree.SubElement(tbl, f"{W}tr")
        for cw, val in zip(col_widths, cells):
            tc = etree.SubElement(tr, f"{W}tc")
            tcPr = etree.SubElement(tc, f"{W}tcPr")
            tcW = etree.SubElement(tcPr, f"{W}tcW")
            tcW.set(f"{W}w", str(cw))
            tcW.set(f"{W}type", "dxa")
            if is_header:
                shd = etree.SubElement(tcPr, f"{W}shd")
                shd.set(f"{W}val", "clear")
                shd.set(f"{W}color", "auto")
                shd.set(f"{W}fill", "EAF2F8")
            lines = str(val).split("\n")
            for li, ln in enumerate(lines):
                p = make_p(
                    ln,
                    style="Normal",
                    bold=True if is_header else None,
                    sz_half=24,
                    after=40,
                    line=276,
                    keep_next=is_header,
                )
                tc.append(p)

    add_row(headers, is_header=True)
    for row in rows:
        add_row(row, is_header=False)
    return tbl


def make_uc_table(uc_code, actor, purpose, pre, trigger, main_steps, alt_lines, post):
    rows = [
        ("Mã và tên use case", uc_code),
        ("Tác nhân chính", actor),
        ("Mục đích", purpose),
        ("Tiền điều kiện", pre),
        ("Sự kiện kích hoạt", trigger),
        ("Kịch bản chuẩn", "\n".join(main_steps)),
        ("Thay thế và ngoại lệ", "\n".join(alt_lines)),
        ("Hậu điều kiện", post),
    ]
    tbl = make_table(["Thuộc tính", "Nội dung đặc tả"], rows, [2100, 7200])
    # Bold first column cells
    for tr in tbl.findall(f"{W}tr")[1:]:
        tc0 = tr.findall(f"{W}tc")[0]
        for rPr in tc0.iter(f"{W}rPr"):
            if rPr.find(f"{W}b") is None:
                etree.SubElement(rPr, f"{W}b")
    return tbl


def make_image_p(rid, filename, max_w_cm=15.8):
    path = os.path.join(IMG_DIR, filename)
    with Image.open(path) as im:
        w_px, h_px = im.size
    # If portrait and very tall, bound height too (max 21.0 cm)
    w_cm = max_w_cm
    h_cm = w_cm * h_px / max(1, w_px)
    if h_cm > 20.5:
        h_cm = 20.5
        w_cm = h_cm * w_px / max(1, h_px)
    cx = int(round(w_cm * EMU_PER_CM))
    cy = int(round(h_cm * EMU_PER_CM))
    docPr_id = abs(hash(rid)) % 90000000 + 1000

    p = etree.Element(f"{W}p")
    pPr = etree.SubElement(p, f"{W}pPr")
    etree.SubElement(pPr, f"{W}keepNext")
    sp = etree.SubElement(pPr, f"{W}spacing")
    sp.set(f"{W}before", "120")
    sp.set(f"{W}after", "60")
    jc = etree.SubElement(pPr, f"{W}jc")
    jc.set(f"{W}val", "center")

    r = etree.SubElement(p, f"{W}r")
    drawing = etree.SubElement(r, f"{W}drawing")
    inline = etree.SubElement(drawing, f"{WP}inline", distT="0", distB="0", distL="0", distR="0")
    etree.SubElement(inline, f"{WP}extent", cx=str(cx), cy=str(cy))
    etree.SubElement(inline, f"{WP}effectExtent", l="0", t="0", r="0", b="0")
    etree.SubElement(inline, f"{WP}docPr", id=str(docPr_id), name=filename)
    cNv = etree.SubElement(inline, f"{WP}cNvGraphicFramePr")
    etree.SubElement(cNv, f"{A}graphicFrameLocks", noChangeAspect="1")
    graphic = etree.SubElement(inline, f"{A}graphic")
    gd = etree.SubElement(graphic, f"{A}graphicData", uri="http://schemas.openxmlformats.org/drawingml/2006/picture")
    pic = etree.SubElement(gd, f"{PIC}pic")
    nv = etree.SubElement(pic, f"{PIC}nvPicPr")
    etree.SubElement(nv, f"{PIC}cNvPr", id="0", name=filename)
    etree.SubElement(nv, f"{PIC}cNvPicPr")
    bf = etree.SubElement(pic, f"{PIC}blipFill")
    blip = etree.SubElement(bf, f"{A}blip")
    blip.set(f"{R}embed", rid)
    stretch = etree.SubElement(bf, f"{A}stretch")
    etree.SubElement(stretch, f"{A}fillRect")
    spPr = etree.SubElement(pic, f"{PIC}spPr")
    xfrm = etree.SubElement(spPr, f"{A}xfrm")
    etree.SubElement(xfrm, f"{A}off", x="0", y="0")
    etree.SubElement(xfrm, f"{A}ext", cx=str(cx), cy=str(cy))
    prst = etree.SubElement(spPr, f"{A}prstGeom", prst="rect")
    etree.SubElement(prst, f"{A}avLst")
    return p


def set_table_caption_p(text):
    return make_p(text, style="Normal", bold=False, italic=True, sz_half=24, align="center", before=120, after=60, line=276, keep_next=True)


def set_fig_caption_p(text):
    return make_p(text, style="Normal", bold=False, italic=True, sz_half=24, align="center", before=40, after=140, line=276)


def replace_drawing_in_p(p, rid, filename, max_w_cm=15.8):
    path = os.path.join(IMG_DIR, filename)
    with Image.open(path) as im:
        w_px, h_px = im.size
    w_cm = max_w_cm
    h_cm = w_cm * h_px / max(1, w_px)
    if h_cm > 20.5:
        h_cm = 20.5
        w_cm = h_cm * w_px / max(1, h_px)
    cx = int(round(w_cm * EMU_PER_CM))
    cy = int(round(h_cm * EMU_PER_CM))
    for ext in p.findall(f".//{WP}extent"):
        ext.set("cx", str(cx))
        ext.set("cy", str(cy))
    for ext in p.findall(f".//{A}ext"):
        ext.set("cx", str(cx))
        ext.set("cy", str(cy))
    for blip in p.findall(f".//{A}blip"):
        blip.set(f"{R}embed", rid)
    pPr = p.find(f"{W}pPr")
    if pPr is not None and pPr.find(f"{W}keepNext") is None:
        etree.SubElement(pPr, f"{W}keepNext")


def main():
    with zipfile.ZipFile(SRC_DOCX, "r") as zin:
        files = {name: zin.read(name) for name in zin.namelist()}

    doc_root = etree.fromstring(files["word/document.xml"])
    rels_root = etree.fromstring(files["word/_rels/document.xml.rels"])
    styles_root = etree.fromstring(files["word/styles.xml"])
    settings_root = etree.fromstring(files["word/settings.xml"])
    ct_root = etree.fromstring(files["[Content_Types].xml"])

    body = doc_root.find(f"{W}body")

    # Ensure png default extension in [Content_Types].xml
    has_png = any(el.attrib.get("Extension") == "png" for el in ct_root)
    if not has_png:
        d = etree.SubElement(ct_root, f"{{{CT_NS}}}Default")
        d.set("Extension", "png")
        d.set("ContentType", "image/png")

    # Force Word to prompt updating TOC/fields on open
    if settings_root.find(f"{W}updateFields") is None:
        uf = etree.SubElement(settings_root, f"{W}updateFields")
        uf.set(f"{W}val", "true")

    # Normalize docDefaults & Normal/CinemaBody style to Times New Roman 13pt, line 1.3 (312 twips)
    docDef = styles_root.find(f"{W}docDefaults")
    if docDef is not None:
        rPr = docDef.find(f".//{W}rPr")
        if rPr is not None:
            rf = rPr.find(f"{W}rFonts")
            if rf is not None:
                for attr in list(rf.attrib):
                    del rf.attrib[attr]
                rf.set(f"{W}ascii", "Times New Roman")
                rf.set(f"{W}hAnsi", "Times New Roman")
                rf.set(f"{W}cs", "Times New Roman")
                rf.set(f"{W}eastAsia", "Times New Roman")
            for tag in ("sz", "szCs"):
                el = rPr.find(f"{W}{tag}")
                if el is not None:
                    el.set(f"{W}val", "26")

    for st in styles_root.findall(f"{W}style"):
        sid = st.attrib.get(f"{W}styleId")
        if sid in ("Normal", "CinemaBody"):
            rPr = st.find(f"{W}rPr")
            if rPr is None:
                rPr = etree.SubElement(st, f"{W}rPr")
            rf = rPr.find(f"{W}rFonts")
            if rf is None:
                rf = etree.SubElement(rPr, f"{W}rFonts")
            for k in ("ascii", "hAnsi", "cs", "eastAsia"):
                rf.set(f"{W}{k}", "Times New Roman")
            for tag in ("sz", "szCs"):
                el = rPr.find(f"{W}{tag}")
                if el is None:
                    el = etree.SubElement(rPr, f"{W}{tag}")
                el.set(f"{W}val", "26")
            pPr = st.find(f"{W}pPr")
            if pPr is None:
                pPr = etree.SubElement(st, f"{W}pPr")
            sp = pPr.find(f"{W}spacing")
            if sp is None:
                sp = etree.SubElement(pPr, f"{W}spacing")
            sp.set(f"{W}line", "312")
            sp.set(f"{W}lineRule", "auto")
            sp.set(f"{W}after", "120")

    # Add new images into word/media/thesis_* and register in document.xml.rels
    existing_rids = {el.attrib["Id"] for el in rels_root}
    rid_counter = 100
    file_to_rid = {}
    for fname in sorted(os.listdir(IMG_DIR)):
        if not fname.lower().endswith((".png", ".jpg", ".jpeg")):
            continue
        while f"rId{rid_counter}" in existing_rids:
            rid_counter += 1
        rid = f"rId{rid_counter}"
        existing_rids.add(rid)
        media_rel = f"media/thesis_{fname}"
        with open(os.path.join(IMG_DIR, fname), "rb") as fh:
            files[f"word/{media_rel}"] = fh.read()
        rel_el = etree.SubElement(rels_root, f"{{{REL_NS}}}Relationship")
        rel_el.set("Id", rid)
        rel_el.set("Type", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image")
        rel_el.set("Target", media_rel)
        file_to_rid[fname] = rid

    # Normalize all section page margins to PTIT profile: A4, top 2.5cm (1417), bottom 3.0cm (1701), left 3.0cm (1701), right 2.0cm (1134)
    for sect in doc_root.iter(f"{W}sectPr"):
        pgSz = sect.find(f"{W}pgSz")
        if pgSz is not None:
            pgSz.set(f"{W}w", "11906")
            pgSz.set(f"{W}h", "16838")
        pgMar = sect.find(f"{W}pgMar")
        if pgMar is not None:
            pgMar.set(f"{W}top", "1417")
            pgMar.set(f"{W}bottom", "1701")
            pgMar.set(f"{W}left", "1701")
            pgMar.set(f"{W}right", "1134")

    # Helper to find first element matching predicate
    def find_idx(pred, start=0):
        for idx in range(start, len(body)):
            if pred(body[idx]):
                return idx
        raise RuntimeError("Element not found")

    # --------------------------------------------------------------------------
    # A. Cover & Front Matter fixes
    # --------------------------------------------------------------------------
    # Note department / student ID check near cover without altering real student IDs
    i_cov_tbl = 11
    # Check if cover text needs anything: keep cover clean, add Work Division table right after cover page (at index 17 before MỤC LỤC)
    # Also update MỤC LỤC, DANH MỤC BẢNG BIỂU, DANH MỤC HÌNH ẢNH, KÝ HIỆU VÀ THUẬT NGỮ

    # Replace lines 18..92 (TOC, LOT, LOF, Terms) cleanly
    i_toc = find_idx(lambda e: e.tag == f"{W}p" and p_text(e).strip() == "MỤC LỤC")
    i_loimodau = find_idx(lambda e: e.tag == f"{W}p" and p_style(e) == "u1" and p_text(e).strip() == "LỜI MỞ ĐẦU", start=i_toc)

    front_nodes = []
    # Page break + Work division table
    pb = etree.Element(f"{W}p")
    r_pb = etree.SubElement(pb, f"{W}r")
    etree.SubElement(r_pb, f"{W}br", **{f"{W}type": "page"})
    front_nodes.append(pb)
    front_nodes.append(make_p("BẢNG PHÂN CHIA CÔNG VIỆC", style="Normal", bold=True, sz_half=28, align="center", before=120, after=160))
    front_nodes.append(make_p("[MISSING: Sinh viên tự xác nhận và điền phân công công việc cụ thể giữa Phạm Thế Hùng và Nguyễn Quang Vũ theo quy định đồ án nhóm.]", style="CinemaBody", italic=True, after=120))
    front_nodes.append(make_table(
        ["Thành viên", "Mã sinh viên", "Nhiệm vụ đảm nhận"],
        [
            ["Phạm Thế Hùng", "B22DCVT229", "[MISSING: Ghi các hạng mục đảm nhận và xác nhận của thành viên]"],
            ["Nguyễn Quang Vũ", "B22DCVT559", "[MISSING: Ghi các hạng mục đảm nhận và xác nhận của thành viên]"],
        ],
        [2600, 1800, 4900],
    ))
    pb2 = etree.Element(f"{W}p")
    r_pb2 = etree.SubElement(pb2, f"{W}r")
    etree.SubElement(r_pb2, f"{W}br", **{f"{W}type": "page"})
    front_nodes.append(pb2)

    # MỤC LỤC
    front_nodes.append(make_p("MỤC LỤC", style="Normal", bold=True, sz_half=28, align="center", before=120, after=160))
    toc_entries = [
        ("Mucluc1", "LỜI MỞ ĐẦU"),
        ("Mucluc2", "1. Đặt vấn đề"),
        ("Mucluc2", "2. Giải pháp"),
        ("Mucluc2", "3. Cấu trúc đồ án"),
        ("Mucluc1", "CHƯƠNG 1. TỔNG QUAN VÀ CƠ SỞ LÝ THUYẾT CỦA HỆ THỐNG CINEMA BOOKING"),
        ("Mucluc2", "1.1. Công nghệ frontend"),
        ("Mucluc3", "1.1.1. React và tổ chức giao diện theo thành phần"),
        ("Mucluc3", "1.1.2. Định tuyến và trao đổi dữ liệu"),
        ("Mucluc3", "1.1.3. Vite, Axios và Tailwind CSS"),
        ("Mucluc2", "1.2. Công nghệ backend"),
        ("Mucluc3", "1.2.1. FastAPI và kiến trúc microservices"),
        ("Mucluc3", "1.2.2. SQLModel và Alembic"),
        ("Mucluc3", "1.2.3. RabbitMQ và xử lý thông điệp"),
        ("Mucluc2", "1.3. Hệ quản trị cơ sở dữ liệu"),
        ("Mucluc3", "1.3.1. PostgreSQL và dữ liệu giao dịch"),
        ("Mucluc3", "1.3.2. Redis và dữ liệu tạm thời"),
        ("Mucluc3", "1.3.3. Phối hợp dữ liệu bền vững và dữ liệu tạm"),
        ("Mucluc2", "1.4. Thanh toán và bảo mật"),
        ("Mucluc3", "1.4.1. Tích hợp VNPay"),
        ("Mucluc3", "1.4.2. Xác thực và phân quyền"),
        ("Mucluc2", "1.5. Tích hợp trí tuệ nhân tạo"),
        ("Mucluc3", "1.5.1. Phân tích cảm xúc đánh giá phim"),
        ("Mucluc3", "1.5.2. Cơ sở tri thức và trợ lý RAG"),
        ("Mucluc3", "1.5.3. Mô hình GPT của OpenAI và kiểm tra nguồn"),
        ("Mucluc2", "1.6. Hạ tầng triển khai"),
        ("Mucluc2", "1.7. Kết chương"),
        ("Mucluc1", "CHƯƠNG 2. PHÂN TÍCH YÊU CẦU VÀ THIẾT KẾ KIẾN TRÚC MICROSERVICES"),
        ("Mucluc2", "2.1. Mô tả hệ thống"),
        ("Mucluc3", "2.1.1. Các đối tượng chính trong hệ thống"),
        ("Mucluc3", "2.1.2. Lợi ích mang lại"),
        ("Mucluc3", "2.1.3. Yêu cầu phi chức năng"),
        ("Mucluc2", "2.2. Phân tích hệ thống"),
        ("Mucluc3", "2.2.1. Biểu đồ use case tổng quan"),
        ("Mucluc3", "2.2.2. Biểu đồ phân rã chức năng hệ thống (UC01 – UC16)"),
        ("Mucluc2", "2.3. Đặc tả hệ thống (Bảng 2.1 – Bảng 2.16)"),
        ("Mucluc2", "2.4. Thiết kế kiến trúc microservices và hệ thống"),
        ("Mucluc3", "2.4.1. Kiến trúc tổng thể 8 microservices"),
        ("Mucluc3", "2.4.2. Biểu đồ tuần tự các luồng nghiệp vụ"),
        ("Mucluc3", "2.4.3. Thiết kế biểu đồ lớp thực thể theo microservices"),
        ("Mucluc3", "2.4.4. Thiết kế cơ sở dữ liệu phân tách theo microservices"),
        ("Mucluc2", "2.5. Kết chương"),
        ("Mucluc1", "CHƯƠNG 3. THỰC NGHIỆM MÔ HÌNH HỌC SÂU CHO PHÂN TÍCH CẢM XÚC ĐÁNH GIÁ [ĐỢT SAU]"),
        ("Mucluc1", "CHƯƠNG 4. XÂY DỰNG CƠ SỞ TRI THỨC VÀ TRỢ LÝ AI SỬ DỤNG RAG [ĐỢT SAU]"),
        ("Mucluc1", "CHƯƠNG 5. CẤU TRÚC MÃ NGUỒN VÀ LUỒNG HOẠT ĐỘNG CỦA HỆ THỐNG [ĐỢT SAU]"),
        ("Mucluc1", "CHƯƠNG 6. CÀI ĐẶT, TRIỂN KHAI VÀ KIỂM THỬ HỆ THỐNG"),
        ("Mucluc2", "6.1. Cài đặt"),
        ("Mucluc2", "6.2. Môi trường triển khai"),
        ("Mucluc2", "6.3. Giao diện và chức năng"),
        ("Mucluc2", "6.4. Kiểm thử hệ thống"),
        ("Mucluc2", "6.5. Kết chương"),
        ("Mucluc1", "KẾT LUẬN VÀ HƯỚNG PHÁT TRIỂN [ĐỢT SAU]"),
        ("Mucluc1", "TÀI LIỆU THAM KHẢO"),
    ]
    for st, lbl in toc_entries:
        front_nodes.append(make_p(lbl, style=st, sz_half=24, after=40, line=260))
    front_nodes.append(make_p("[Ghi chú: Cập nhật lại Mục lục tự động trong Word bằng Update Field sau khi hoàn thiện Chương 3, 4, 5 và Kết luận.]", style="CinemaBody", italic=True, sz_half=22, after=120))

    # DANH MỤC BẢNG BIỂU
    front_nodes.append(make_p("DANH MỤC BẢNG BIỂU", style="Normal", bold=True, sz_half=28, align="center", before=160, after=120))
    lot_titles = [
        "Bảng 2.1. Đặc tả use case UC01 quản lý phim",
        "Bảng 2.2. Đặc tả use case UC02 quản lý phòng chiếu và ghế ngồi",
        "Bảng 2.3. Đặc tả use case UC03 quản lý lịch chiếu",
        "Bảng 2.4. Đặc tả use case UC04 quản lý giá vé",
        "Bảng 2.5. Đặc tả use case UC05 quản lý nhân viên và phân quyền",
        "Bảng 2.6. Đặc tả use case UC06 quản lý tài liệu chatbot",
        "Bảng 2.7. Đặc tả use case UC07 xem báo cáo thống kê",
        "Bảng 2.8. Đặc tả use case UC08 kiểm duyệt đánh giá phim",
        "Bảng 2.9. Đặc tả use case UC09 tra cứu đơn đặt vé trực tuyến",
        "Bảng 2.10. Đặc tả use case UC10 hỗ trợ khách hàng",
        "Bảng 2.11. Đặc tả use case UC11 tra cứu phim và suất chiếu",
        "Bảng 2.12. Đặc tả use case UC12 đặt vé trực tuyến",
        "Bảng 2.13. Đặc tả use case UC13 quản lý tài khoản cá nhân",
        "Bảng 2.14. Đặc tả use case UC14 xem lịch sử đặt vé",
        "Bảng 2.15. Đặc tả use case UC15 sử dụng chatbot",
        "Bảng 2.16. Đặc tả use case UC16 đánh giá phim",
        "Bảng 2.17. Tổng hợp 8 dịch vụ trong kiến trúc microservices Cinema Booking",
        "Bảng 2.18. Mô tả các nhóm lớp thực thể theo 8 microservices (29 thực thể chính)",
        "Bảng 2.19. Từ điển dữ liệu phân tách theo 8 microservices",
        "Bảng 2.20. Các ràng buộc dữ liệu quan trọng theo dịch vụ",
        "Bảng 2.21. Trạng thái nghiệp vụ và điều kiện chuyển đổi",
        "Bảng 2.22. Đánh giá mức độ hoàn thiện và hướng mở rộng kiến trúc",
        "Bảng 6.1. Tổng hợp kết quả kiểm thử tự động hiện có của hệ thống",
    ]
    for t in lot_titles:
        front_nodes.append(make_p(t, style="Normal", sz_half=24, after=40, line=260))

    # DANH MỤC HÌNH ẢNH
    front_nodes.append(make_p("DANH MỤC HÌNH ẢNH", style="Normal", bold=True, sz_half=28, align="center", before=160, after=120))
    lof_titles = [
        "Hình 1.1. Biểu tượng thư viện React",
        "Hình 1.2. Biểu tượng framework FastAPI",
        "Hình 1.3. Biểu tượng hệ thống hàng đợi thông điệp RabbitMQ",
        "Hình 1.4. Biểu tượng hệ quản trị cơ sở dữ liệu PostgreSQL",
        "Hình 1.5. Biểu tượng hệ thống lưu trữ bộ nhớ Redis",
        "Hình 1.6. Biểu tượng cổng thanh toán VNPay",
        "Hình 1.7. Biểu tượng mô hình ngôn ngữ OpenAI",
        "Hình 1.8. Biểu tượng nền tảng container Docker",
        "Hình 2.1. Biểu đồ use case tổng quan hệ thống đặt vé xem phim",
        "Hình 2.2. Biểu đồ use case chi tiết quản lý phim (UC01)",
        "Hình 2.3. Biểu đồ use case chi tiết quản lý phòng chiếu và ghế ngồi (UC02)",
        "Hình 2.4. Biểu đồ use case chi tiết quản lý lịch chiếu (UC03)",
        "Hình 2.5. Biểu đồ use case chi tiết quản lý giá vé (UC04)",
        "Hình 2.6. Biểu đồ use case chi tiết quản lý nhân viên và phân quyền (UC05)",
        "Hình 2.7. Biểu đồ use case chi tiết quản lý tài liệu chatbot (UC06)",
        "Hình 2.8. Biểu đồ use case chi tiết xem báo cáo thống kê (UC07)",
        "Hình 2.9. Biểu đồ use case chi tiết kiểm duyệt đánh giá phim (UC08)",
        "Hình 2.10. Biểu đồ use case chi tiết tra cứu đơn đặt vé trực tuyến (UC09)",
        "Hình 2.11. Biểu đồ use case chi tiết hỗ trợ khách hàng (UC10)",
        "Hình 2.12. Biểu đồ use case chi tiết tra cứu phim và suất chiếu (UC11)",
        "Hình 2.13. Biểu đồ use case chi tiết đặt vé trực tuyến (UC12)",
        "Hình 2.14. Biểu đồ use case chi tiết quản lý tài khoản cá nhân (UC13)",
        "Hình 2.15. Biểu đồ use case chi tiết xem lịch sử đặt vé (UC14)",
        "Hình 2.16. Biểu đồ use case chi tiết sử dụng chatbot (UC15)",
        "Hình 2.17. Biểu đồ use case chi tiết đánh giá phim (UC16)",
        "Hình 2.18. Kiến trúc tổng thể 8 microservices hệ thống Cinema Booking",
        "Hình 2.19. Biểu đồ tuần tự chức năng thêm phim",
        "Hình 2.20. Biểu đồ tuần tự chức năng thêm ghế vào phòng chiếu",
        "Hình 2.21. Biểu đồ tuần tự chức năng tạo suất chiếu",
        "Hình 2.22. Biểu đồ tuần tự chức năng cập nhật giá loại ghế",
        "Hình 2.23. Biểu đồ tuần tự chức năng xem báo cáo theo bộ lọc (Gateway)",
        "Hình 2.24. Biểu đồ tuần tự chức năng tra cứu và check-in vé trực tuyến",
        "Hình 2.25. Biểu đồ tuần tự chức năng tra cứu thông tin hỗ trợ khách",
        "Hình 2.26. Biểu đồ tuần tự chức năng tra cứu phim, suất chiếu và ghế trống",
        "Hình 2.27. Biểu đồ tuần tự luồng đặt vé trực tuyến – Giai đoạn 1: Giữ ghế và tạo đơn",
        "Hình 2.28. Biểu đồ tuần tự luồng đặt vé trực tuyến – Giai đoạn 2: Thanh toán VNPay và cấp vé",
        "Hình 2.29. Biểu đồ tuần tự chức năng chọn bỏng, nước và combo",
        "Hình 2.30. Biểu đồ tuần tự chức năng đăng ký tài khoản khách hàng",
        "Hình 2.31. Biểu đồ tuần tự chức năng đăng nhập",
        "Hình 2.32. Biểu đồ tuần tự chức năng cập nhật hồ sơ hoặc đổi mật khẩu",
        "Hình 2.33. Biểu đồ tuần tự chức năng xem lịch sử và chi tiết đơn đặt vé",
        "Hình 2.34. Biểu đồ tuần tự chức năng chatbot tra cứu dữ liệu nghiệp vụ",
        "Hình 2.35. Biểu đồ tuần tự chức năng chatbot trả lời từ tài liệu đã duyệt",
        "Hình 2.36. Biểu đồ tuần tự chức năng đánh giá phim và phân tích cảm xúc",
        "Hình 2.37. Biểu đồ lớp thực thể tổng thể hệ thống (8 microservices – 29 thực thể chính)",
        "Hình 2.38. Biểu đồ ERD phân tách theo 8 microservices (29 bảng nghiệp vụ chính)",
        "Hình 6.1. Sơ đồ kiến trúc triển khai hệ thống (8 microservices)",
        "Hình 6.2. Sơ đồ luồng nhất quán dữ liệu với Redis Lua và Transactional Outbox/Inbox",
        "Hình 6.3. Quy trình tích hợp và kiểm thử tự động (CI)",
        "Hình 6.4. Giao diện module đăng nhập",
        "Hình 6.5. Giao diện module đăng ký",
        "Hình 6.6. Giao diện module đặt vé xem phim (1) – Danh sách phim tại rạp",
        "Hình 6.7. Giao diện module đặt vé xem phim (2) – Chọn ghế ngồi",
        "Hình 6.8. Giao diện module đặt vé xem phim (3) – Chọn bỏng, nước và combo",
        "Hình 6.9. Giao diện module đặt vé xem phim (4) – Xác nhận đơn và thanh toán qua VNPay",
        "Hình 6.10. Giao diện module đặt vé xem phim (5) – Kết quả thanh toán thành công và vé điện tử",
        "Hình 6.11. Giao diện module quản lý phim",
        "Hình 6.12. Giao diện module quản lý phòng chiếu và ghế ngồi",
        "Hình 6.13. Giao diện module quản lý suất chiếu (1)",
        "Hình 6.14. Giao diện module quản lý suất chiếu (2)",
        "Hình 6.15. Giao diện module quản lý nhân viên (1)",
        "Hình 6.16. Giao diện module quản lý nhân viên và phân quyền (2)",
        "Hình 6.17. Giao diện module đánh giá phim (khu vực cảm nhận của khán giả)",
        "Hình 6.18. Giao diện module kiểm duyệt đánh giá và cảm xúc",
        "Hình 6.19. Giao diện module trợ lý AI (Chatbot)",
        "Hình 6.20. Giao diện module thông tin cá nhân và lịch sử đặt vé",
        "Hình 6.21. Giao diện module quản lý tài liệu RAG",
        "Hình 6.22. Giao diện module báo cáo thống kê",
        "Hình 6.23. Giao diện module đối soát thanh toán",
    ]
    for t in lof_titles:
        front_nodes.append(make_p(t, style="Normal", sz_half=24, after=40, line=260))

    # KÝ HIỆU VÀ THUẬT NGỮ (A-Z)
    front_nodes.append(make_p("KÝ HIỆU VÀ THUẬT NGỮ", style="Normal", bold=True, sz_half=28, align="center", before=160, after=120))
    terms_rows = [
        ["ACID", "Atomicity, Consistency, Isolation, Durability", "Bốn tính chất bảo đảm toàn vẹn giao dịch trong cơ sở dữ liệu quan hệ."],
        ["AI", "Artificial Intelligence", "Trí tuệ nhân tạo."],
        ["AMQP", "Advanced Message Queuing Protocol", "Giao thức chuẩn mở cho hàng đợi thông điệp bất đồng bộ (dùng trên RabbitMQ)."],
        ["API", "Application Programming Interface", "Giao diện lập trình ứng dụng cho phép các thành phần phần mềm trao đổi dữ liệu."],
        ["CORS", "Cross-Origin Resource Sharing", "Cơ chế trình duyệt kiểm soát yêu cầu tài nguyên liên nguồn."],
        ["CSS", "Cascading Style Sheets", "Ngôn ngữ định kiểu trình bày giao diện web."],
        ["ERD", "Entity-Relationship Diagram", "Biểu đồ thực thể – kết hợp mô tả cấu trúc cơ sở dữ liệu quan hệ."],
        ["F1 / Macro-F1", "Macro-averaged F1-Score", "Trung bình điều hòa của Precision và Recall tính đều trọng số giữa các lớp."],
        ["HMAC-SHA512", "Hash-based Message Authentication Code (SHA-512)", "Mã xác thực toàn vẹn dữ liệu và chữ ký giao dịch VNPay."],
        ["HTTP", "Hypertext Transfer Protocol", "Giao thức truyền tải siêu văn bản giữa trình duyệt và máy chủ."],
        ["IPN", "Instant Payment Notification", "Kênh thông báo kết quả thanh toán tự động từ cổng VNPay về máy chủ."],
        ["JSON", "JavaScript Object Notation", "Định dạng trao đổi dữ liệu có cấu trúc nhẹ."],
        ["JWT", "JSON Web Token", "Chuỗi token có chữ ký dùng xác thực phiên người dùng."],
        ["LLM", "Large Language Model", "Mô hình ngôn ngữ lớn phục vụ hiểu và sinh văn bản tự nhiên."],
        ["MVCC", "Multi-Version Concurrency Control", "Cơ chế kiểm soát truy cập đồng thời đa phiên bản trong PostgreSQL."],
        ["Outbox / Inbox", "Transactional Outbox & Inbox Pattern", "Mẫu thiết kế bảo đảm phát/nhận sự kiện tin cậy và chống xử lý trùng lặp."],
        ["PDF", "Portable Document Format", "Định dạng tài liệu di động lưu trữ văn bản tri thức đầu vào."],
        ["RAG", "Retrieval-Augmented Generation", "Kiến trúc kết hợp truy xuất tài liệu tri thức với mô hình sinh ngôn ngữ."],
        ["RBAC", "Role-Based Access Control", "Kiểm soát truy cập dựa trên vai trò và quyền chức năng."],
        ["REST", "Representational State Transfer", "Kiểu kiến trúc thiết kế API dựa trên tài nguyên và các phương thức HTTP."],
        ["SMTP", "Simple Mail Transfer Protocol", "Giao thức truyền tải thư điện tử dùng để gửi email xác nhận vé."],
        ["TF-IDF", "Term Frequency – Inverse Document Frequency", "Phương pháp biểu diễn trọng số từ ngữ làm đặc trưng cho mô hình đối chứng."],
        ["TTL", "Time To Live", "Thời gian sống tối đa của khóa dữ liệu tạm trên Redis (600 giây với giữ ghế)."],
        ["UC", "Use Case", "Ca sử dụng mô tả tương tác giữa tác nhân và hệ thống."],
        ["UI", "User Interface", "Giao diện người dùng của ứng dụng web."],
        ["URL", "Uniform Resource Locator", "Địa chỉ định vị tài nguyên trên mạng."],
    ]
    front_nodes.append(make_table(["Thuật ngữ", "Ý nghĩa", "Chú thích"], terms_rows, [1900, 3200, 4200]))
    pb3 = etree.Element(f"{W}p")
    r_pb3 = etree.SubElement(pb3, f"{W}r")
    etree.SubElement(r_pb3, f"{W}br", **{f"{W}type": "page"})
    front_nodes.append(pb3)

    # Replace body[i_toc:i_loimodau]
    for idx in range(i_loimodau - 1, i_toc - 1, -1):
        body.remove(body[idx])
    for offset, node in enumerate(front_nodes):
        body.insert(i_toc + offset, node)

    # --------------------------------------------------------------------------
    # B. Lời mở đầu & Chương 1 updates (8 microservices + Redis Lua + citation markers + figure mentions)
    # --------------------------------------------------------------------------
    for ch in list(body):
        if ch.tag != f"{W}p":
            continue
        txt = p_text(ch).strip()
        if "Trang web của Trung tâm Chiếu phim Quốc gia" in txt:
            set_p_text(ch, txt + " [MISSING: trích dẫn nguồn báo chí sự kiện tháng 2/2024]")
        elif "Bên cạnh bài toán chịu tải" in txt:
            set_p_text(ch, "Bên cạnh bài toán chịu tải và đảm bảo tính nhất quán dữ liệu ghế — đặc biệt là tránh tình trạng nhiều người đặt trùng một ghế hoặc hệ thống cấp trùng vé khi nhận lại thông báo thanh toán — trải nghiệm người dùng hiện nay vẫn còn hai khoảng trống đáng chú ý. Thứ nhất, số lượng bình luận phim ngày càng nhiều và dài, khiến khán giả khó nắm bắt nhanh đánh giá chung của cộng đồng trước khi chọn phim. Thứ hai, khi cần hỏi về suất chiếu, giá vé, ghế trống hoặc quy trình đặt vé, người dùng thường phải tự tìm kiếm qua nhiều trang hoặc chờ nhân viên hỗ trợ. Từ những vấn đề trên, nhóm thực hiện đề tài “Hệ thống đặt vé xem phim tích hợp phân tích cảm xúc đánh giá và trợ lý AI (Cinema Booking)”.")
        elif "Đối với luồng đặt vé và thanh toán" in txt:
            set_p_text(ch, "Đối với luồng đặt vé và thanh toán, hệ thống áp dụng cơ chế giữ ghế tạm thời có thời hạn kết hợp kiểm tra phiên bản trên cơ sở dữ liệu nhằm ngăn xung đột khi nhiều người chọn cùng một chỗ ngồi. Quá trình xác nhận thanh toán được tích hợp thử nghiệm qua cổng VNPay (môi trường sandbox) và xử lý bất đồng bộ qua hàng đợi thông điệp cùng bảng chống trùng lặp, hướng tới mục tiêu mỗi giao dịch hợp lệ chỉ xác nhận ghế và phát hành vé một lần khi thông báo thanh toán bị gửi lặp.")
        elif "Mọi câu trả lời từ tài liệu đều được ghi nhận kèm nguồn trích dẫn" in txt:
            set_p_text(ch, "- Trợ lý AI hội thoại: Sử dụng mô hình GPT của OpenAI kết hợp kỹ thuật truy xuất tăng cường (RAG) từ cơ sở tri thức tài liệu đã duyệt và gọi API tra cứu trực tiếp dữ liệu suất chiếu, giá vé, ghế trống theo thời gian thực. Các câu trả lời từ tài liệu được thiết kế ghi nhận kèm nguồn trích dẫn để người dùng dễ kiểm chứng, hoặc từ chối khi thiếu căn cứ.")
        elif "Cinema Booking phục vụ khách đặt vé trên website" in txt:
            set_p_text(ch, "Cinema Booking phục vụ khách đặt vé trực tuyến trên website và các vai trò vận hành rạp gồm nhân viên hỗ trợ/kiểm vé tại rạp, nhân viên quản lý và quản trị viên. Chương này giới thiệu các công nghệ và nguyên lý nền tảng được sử dụng trong ba phần của hệ thống: đặt vé, phân tích cảm xúc đánh giá và trợ lý AI.")
        elif txt.startswith("Các dịch vụ backend được xây dựng bằng Python và FastAPI"):
            set_p_text(ch, "Các dịch vụ backend được xây dựng bằng Python và FastAPI [MISSING: trích dẫn tài liệu FastAPI] theo kiến trúc microservices, gồm tám dịch vụ độc lập giao tiếp qua API Gateway. Mỗi dịch vụ phụ trách một miền nghiệp vụ và sở hữu cơ sở dữ liệu riêng, gồm Identity, Catalog, Cinema, Booking, Payment, Review, AI và Notification; báo cáo quản trị được Gateway tổng hợp trực tiếp từ các dịch vụ miền. Cách chia này giúp tách bạch trách nhiệm và xác định rõ nơi cập nhật từng loại dữ liệu khi một giao dịch đi qua nhiều dịch vụ.")
        elif txt.startswith("PostgreSQL lưu dữ liệu bền vững"):
            set_p_text(ch, "PostgreSQL lưu dữ liệu bền vững theo phạm vi của từng dịch vụ [MISSING: trích dẫn PostgreSQL]. Booking lưu trạng thái ghế bền vững (AVAILABLE hoặc BOOKED kèm cột version), đơn và vé trong cơ sở dữ liệu của mình. Khi xác nhận thanh toán, dịch vụ kiểm tra trạng thái và cập nhật theo khóa lạc quan (optimistic locking) dưới ràng buộc duy nhất theo cặp suất chiếu và ghế.")
        elif txt.startswith("Redis cung cấp bộ nhớ đệm"):
            set_p_text(ch, "Redis cung cấp kho lưu trữ trong bộ nhớ có thời hạn tồn tại (TTL) cho dữ liệu tạm thời [MISSING: trích dẫn Redis]. Trong Booking Service, Redis (booking-redis) đảm nhiệm giữ ghế tạm thời trong 600 giây thông qua Lua script nguyên tử để giữ hoặc từ chối trọn vẹn danh sách ghế khách chọn. Trong AI Service, Redis (ai-redis) hỗ trợ giới hạn tần suất yêu cầu và lưu đệm ngữ cảnh hội thoại.")
        elif txt.startswith("Giao dịch PostgreSQL nhóm các thay đổi"):
            set_p_text(ch, "Việc tách giữ ghế tạm trên Redis và trạng thái bán bền vững trên PostgreSQL giúp giảm khóa hàng kéo dài trên cơ sở dữ liệu chính. Khi hết 600 giây mà đơn chưa thanh toán, khóa giữ ghế tự động hết hạn theo TTL của Redis; khi thanh toán thành công, giao dịch PostgreSQL xác nhận chuyển trạng thái ghế từ AVAILABLE sang BOOKED và phát hành vé (Hình 1.4 và Hình 1.5).")
        elif txt.startswith("React được dùng để xây dựng giao diện"):
            set_p_text(ch, txt + " (Hình 1.1) [MISSING: trích dẫn tài liệu React].")
        elif txt.startswith("SQLModel ánh xạ lớp Python"):
            set_p_text(ch, txt + " (Hình 1.2) [MISSING: trích dẫn SQLModel/Alembic].")
        elif txt.startswith("Khi thông điệp được gửi lại sau lỗi"):
            set_p_text(ch, txt + " (Hình 1.3) [MISSING: trích dẫn RabbitMQ].")
        elif txt.startswith("Return URL đưa người dùng trở lại"):
            set_p_text(ch, txt + " (Hình 1.6) [MISSING: trích dẫn tài liệu tích hợp VNPay].")
        elif txt.startswith("TF-IDF kết hợp Logistic Regression"):
            set_p_text(ch, txt + " [MISSING: trích dẫn các mô hình PhoBERT, ViSoBERT, ViDeBERTa, mBERT, XLM-R].")
        elif txt.startswith("Trợ lý sử dụng mô hình GPT của OpenAI"):
            set_p_text(ch, txt + " (Hình 1.7) [MISSING: trích dẫn OpenAI Responses API & kỹ thuật RAG].")
        elif txt.startswith("Docker Compose tổ chức mạng nội bộ"):
            set_p_text(ch, txt + " (Hình 1.8) [MISSING: trích dẫn tài liệu Docker].")

    # --------------------------------------------------------------------------
    # C. Chương 2.1 - 2.3 (Remove UC08 counter sales, add UC08 moderation & UC16 review, 8 services)
    # --------------------------------------------------------------------------
    i_21 = find_idx(lambda e: e.tag == f"{W}p" and p_style(e) == "u2" and p_text(e).strip() == "2.1. Mô tả hệ thống")
    i_24 = find_idx(lambda e: e.tag == f"{W}p" and p_style(e) == "u2" and p_text(e).strip() == "2.4. Thiết kế kiến trúc microservices và hệ thống", start=i_21)

    ch2_1_to_2_3 = []
    ch2_1_to_2_3.append(make_p("2.1. Mô tả hệ thống", style="u2", bold=True, sz_half=28, before=160, after=100))
    ch2_1_to_2_3.append(make_p(
        "Cinema Booking phục vụ khách hàng tra cứu và đặt vé xem phim trực tuyến qua website, đồng thời hỗ trợ nhân viên rạp tra cứu đơn, kiểm vé (check-in) và giải đáp thông tin tại quầy. Dữ liệu phim, rạp, loại phòng, phòng chiếu, ghế, suất chiếu và giá vé được quản lý tập trung theo từng dịch vụ miền.",
        style="CinemaBody", first_line=567
    ))
    ch2_1_to_2_3.append(make_p(
        "Bên cạnh nghiệp vụ bán vé trực tuyến, hệ thống cho phép khách hàng đã sử dụng dịch vụ gửi đánh giá phim và tự động phân tích nội dung thành các nhóm cảm xúc tích cực, trung lập và tiêu cực; quản trị viên hoặc nhân viên quản lý có thể theo dõi và kiểm duyệt các đánh giá công khai. Trợ lý AI hỗ trợ tra cứu phim, lịch chiếu, giá vé, tình trạng ghế và hướng dẫn sử dụng từ kho tri thức đã duyệt.",
        style="CinemaBody", first_line=567
    ))
    ch2_1_to_2_3.append(make_p(
        "Quy trình vận hành bắt đầu từ cấu hình rạp: khai báo phim, thể loại, định dạng, rạp, loại phòng (RoomType), phòng chiếu, ghế và giá theo loại ghế, sau đó tạo các suất chiếu hợp lệ. Khi chọn ghế trực tuyến, Booking Service giữ ghế tạm thời trong 600 giây bằng Lua script trên booking-redis; việc giữ ghế chỉ là cam kết tạm thời, chưa tương đương vé đã bán.",
        style="CinemaBody", first_line=567
    ))
    ch2_1_to_2_3.append(make_p(
        "Sau khi xác nhận ghế và tùy chọn đồ ăn/combo, Booking Service chốt giá hiện hành của vé và đồ ăn thành bản ghi đơn (Booking, Ticket, BookingFoodItem). Với thanh toán qua VNPay sandbox, Payment Service xác minh chữ ký HMAC-SHA512, lưu kết quả trên bảng payments và phát sự kiện PaymentCaptured.v1 qua RabbitMQ để worker của Booking Service chuyển trạng thái seat_status sang BOOKED bằng khóa lạc quan (optimistic locking), cấp vé ISSUED một lần và gửi yêu cầu tới Notification Service phát email xác nhận.",
        style="CinemaBody", first_line=567
    ))
    ch2_1_to_2_3.append(make_p(
        "Khách hàng có thể xem lịch sử đơn và vé điện tử sau khi xác thực. Nhân viên bán vé tra cứu đơn để hỗ trợ kiểm tra thông tin và check-in vé tại rạp. Tài liệu hướng dẫn được quản trị viên kiểm tra, phê duyệt trước khi đưa vào kho tri thức RAG của trợ lý AI. Báo cáo quản trị được API Gateway tổng hợp trực tiếp từ bốn dịch vụ miền (Booking, Cinema, Catalog và Review) trong phạm vi thời gian đã chọn.",
        style="CinemaBody", first_line=567
    ))

    # 2.1.1
    ch2_1_to_2_3.append(make_p("2.1.1. Các đối tượng chính trong hệ thống", style="u3", bold=True, sz_half=26, before=120, after=80))
    ch2_1_to_2_3.append(make_p(
        "Hệ thống có bốn tác nhân chính gồm Quản trị viên, Nhân viên quản lý, Nhân viên bán vé và Khách hàng, cùng hai tác nhân tổng quát/mở rộng trong mô hình UML là Nhân viên (cha của Quản trị viên, Nhân viên quản lý và Nhân viên bán vé) và Khách vãng lai (cha của Khách hàng đối với các chức năng công khai):",
        style="CinemaBody", first_line=567
    ))
    ch2_1_to_2_3.append(make_p(
        "Tác nhân thứ nhất – Quản trị viên: Kế thừa các quyền vận hành nội bộ của Nhân viên quản lý (quản lý phim, phòng chiếu, ghế ngồi, lịch chiếu, giá vé và kiểm duyệt đánh giá), đồng thời có quyền quản lý nhân viên, phân quyền RBAC, quản lý tài liệu tri thức chatbot và xem báo cáo thống kê tổng hợp cùng đối soát thanh toán.",
        style="CinemaBody", first_line=567
    ))
    ch2_1_to_2_3.append(make_p(
        "Tác nhân thứ hai – Nhân viên quản lý: Chịu trách nhiệm vận hành danh mục và cấu hình rạp (phim, rạp, loại phòng, phòng chiếu, ghế, lịch chiếu, giá vé) và kiểm duyệt đánh giá phim của người dùng trong phạm vi quyền được cấp; không quản lý tài khoản nhân viên, phân quyền hay kho tài liệu chatbot.",
        style="CinemaBody", first_line=567
    ))
    ch2_1_to_2_3.append(make_p(
        "Tác nhân thứ ba – Nhân viên bán vé: Trực tiếp hỗ trợ khách hàng tại rạp thông qua việc tra cứu đơn đặt vé trực tuyến, kiểm tra trạng thái thanh toán, đối chiếu thông tin, xác nhận vào rạp (check-in vé điện tử) và tra cứu phim, suất chiếu, giá vé để giải đáp thắc mắc. Chức năng bán vé trực tiếp và in vé giấy tại quầy không nằm trong phạm vi hệ thống.",
        style="CinemaBody", first_line=567
    ))
    ch2_1_to_2_3.append(make_p(
        "Tác nhân thứ tư – Khách hàng và Khách vãng lai: Khách vãng lai (chưa đăng nhập) có thể tra cứu phim, suất chiếu, đánh giá công khai, đăng ký và đăng nhập. Khách hàng (đã xác thực) kế thừa các quyền tra cứu của Khách vãng lai và thực hiện đặt vé trực tuyến, chọn đồ ăn/combo, xem lịch sử đặt vé, quản lý tài khoản cá nhân, gửi đánh giá phim và sử dụng chatbot.",
        style="CinemaBody", first_line=567
    ))

    # 2.1.2
    ch2_1_to_2_3.append(make_p("2.1.2. Lợi ích mang lại", style="u3", bold=True, sz_half=26, before=120, after=80))
    ch2_1_to_2_3.append(make_p(
        "Khách hàng chủ động tra cứu phim, lịch chiếu, sơ đồ ghế, giá vé và đánh giá cộng đồng trước khi đặt vé trực tuyến. Nhân viên tra cứu cùng nguồn dữ liệu để đối chiếu đơn, check-in vé và hỗ trợ khách hàng. Quản trị viên theo dõi tập trung cấu hình rạp, nhân sự, tài liệu chatbot và số liệu tổng hợp theo thời gian.",
        style="CinemaBody", first_line=567
    ))
    ch2_1_to_2_3.append(make_p(
        "Các chức năng hoàn tiền, xử lý khiếu nại phức tạp, khuyến mại, chương trình khách hàng thân thiết và bán vé tại quầy nằm ngoài phạm vi cài đặt của đề tài.",
        style="CinemaBody", first_line=567
    ))

    # 2.1.3
    ch2_1_to_2_3.append(make_p("2.1.3. Yêu cầu phi chức năng", style="u3", bold=True, sz_half=26, before=120, after=80))
    ch2_1_to_2_3.append(make_p(
        "Về bảo mật và phân quyền: Hệ thống áp dụng mô hình RBAC với bốn vai trò chính (Quản trị viên, Nhân viên quản lý, Nhân viên bán vé, Khách hàng). Identity Service cấp phát JWT (HS256 kèm định danh khóa kid), băm mật khẩu bằng bcrypt, cấp rotating refresh cookie (HttpOnly) và lưu phiên đăng nhập có khả năng thu hồi (login_sessions) trong PostgreSQL; các dịch vụ khác kiểm tra quyền và trạng thái tài khoản tức thời qua API introspect nội bộ, kết hợp CORS và khóa X-Service-Key cho giao tiếp liên dịch vụ.",
        style="CinemaBody", first_line=567
    ))
    ch2_1_to_2_3.append(make_p(
        "Về hiệu năng và tính nhất quán: Giao diện React/Vite gọi API qua API Gateway (cổng 8080); tám microservice hoạt động độc lập với cơ sở dữ liệu PostgreSQL riêng bảo đảm tính chất ACID/MVCC. Giữ ghế tạm dùng Lua script nguyên tử trên booking-redis (TTL 600 giây); xác nhận ghế bền vững dùng cập nhật có kiểm tra phiên bản (optimistic locking) trên seat_status; luồng thanh toán và gửi email dùng mẫu Transactional Outbox, Inbox chống trùng lặp và hàng đợi RabbitMQ.",
        style="CinemaBody", first_line=567
    ))

    # 2.2
    ch2_1_to_2_3.append(make_p("2.2. Phân tích hệ thống", style="u2", bold=True, sz_half=28, before=160, after=100))
    ch2_1_to_2_3.append(make_p(
        "Phân tích chức năng sử dụng biểu đồ use case tổng quan (16 use case chính từ UC01 đến UC16) để xác định phạm vi tương tác và các biểu đồ phân rã chi tiết để thể hiện các chức năng thành phần.",
        style="CinemaBody", first_line=567
    ))
    ch2_1_to_2_3.append(make_p("2.2.1. Biểu đồ use case tổng quan", style="u3", bold=True, sz_half=26, before=120, after=80))
    ch2_1_to_2_3.append(make_p(
        "Biểu đồ tổng quan (Hình 2.1) thể hiện sáu tác nhân bên ngoài khung Hệ thống đặt vé xem phim cùng 16 use case chính. Quan hệ kế thừa được chuẩn hóa theo đúng chiều chuyên biệt hóa: Quản trị viên kế thừa Nhân viên quản lý, các vai trò nhân viên kế thừa tác nhân Nhân viên, và Khách hàng kế thừa Khách vãng lai.",
        style="CinemaBody", first_line=567
    ))
    ch2_1_to_2_3.append(make_image_p(file_to_rid["uc_00_overview.png"], "uc_00_overview.png", max_w_cm=15.8))
    ch2_1_to_2_3.append(set_fig_caption_p("Hình 2.1. Biểu đồ use case tổng quan hệ thống đặt vé xem phim"))

    # 2.2.2 (UC01 - UC16)
    ch2_1_to_2_3.append(make_p("2.2.2. Biểu đồ phân rã chức năng hệ thống", style="u3", bold=True, sz_half=26, before=120, after=80))
    ch2_1_to_2_3.append(make_p(
        "Mỗi biểu đồ chi tiết từ Hình 2.2 đến Hình 2.17 biểu diễn một use case chính gắn với tác nhân và các use case con bên trong khung hệ thống. Quan hệ «include» dùng đường nét đứt với mũi tên hướng từ use case chính sang phần xử lý bắt buộc; quan hệ «extend» có mũi tên hướng từ use case mở rộng về use case chính tại điểm mở rộng tương ứng.",
        style="CinemaBody", first_line=567
    ))

    uc_sections_meta = [
        ("2.2.2.1. Quản lý phim", "uc_01.png", "Hình 2.2. Biểu đồ use case chi tiết quản lý phim (UC01)",
         "Quản trị viên, Nhân viên quản lý", "Quản lý thông tin phim, thể loại và định dạng phục vụ tra cứu và lập lịch chiếu.",
         "Use case chính Quản lý phim: Hiển thị danh sách phim sau khi kiểm tra quyền; người quản lý chọn thêm, sửa, xóa hoặc tìm kiếm phim.",
         "Điểm mở rộng “Lựa chọn thao tác quản lý” được kích hoạt khi người thực hiện chọn chức năng tương ứng.",
         [
             "Xem danh sách phim: Hiển thị danh sách phim hiện có thuộc phạm vi quản lý.",
             "Kiểm tra quyền quản lý: Xác minh phiên đăng nhập và quyền quản lý phim trước khi thao tác.",
             "Thêm phim: Tạo phim mới với tên, thời lượng, thể loại, định dạng, ngày phát hành, mô tả và hình ảnh.",
             "Sửa thông tin phim: Cập nhật thông tin phim đã tồn tại mà không làm sai lệch lịch chiếu liên quan.",
             "Xóa phim: Xóa mềm hoặc ngừng hiển thị phim theo ràng buộc lịch chiếu và giao dịch.",
             "Tìm kiếm phim: Tra cứu phim theo tên hoặc tiêu chí lọc để lựa chọn bản ghi cần xử lý.",
         ],
         "Người thực hiện đã đăng nhập và có quyền quản lý phim."),
        ("2.2.2.2. Quản lý phòng chiếu và ghế ngồi", "uc_02.png", "Hình 2.3. Biểu đồ use case chi tiết quản lý phòng chiếu và ghế ngồi (UC02)",
         "Quản trị viên, Nhân viên quản lý", "Quản lý rạp, loại phòng (RoomType), phòng chiếu và sơ đồ ghế dùng trong lập lịch và bán vé.",
         "Use case chính Quản lý phòng chiếu và ghế ngồi: Hiển thị danh sách phòng chiếu và sơ đồ ghế sau khi kiểm tra quyền; người quản lý thao tác với phòng hoặc ghế.",
         "Điểm mở rộng “Lựa chọn thao tác quản lý” được kích hoạt khi người thực hiện chọn chức năng tương ứng.",
         [
             "Xem phòng chiếu và sơ đồ ghế: Hiển thị phòng thuộc rạp, loại phòng và sơ đồ ghế hiện có.",
             "Kiểm tra quyền quản lý: Xác minh quyền và kiểm tra đồng bộ trạng thái bán với booking-service trước khi sửa cấu hình đang bán.",
             "Thêm / Sửa / Xóa / Tìm kiếm phòng chiếu: Quản lý thông tin phòng, loại phòng, sức chứa và trạng thái hoạt động.",
             "Thêm / Sửa / Xóa / Tìm kiếm ghế ngồi: Khai báo hàng, số ghế và loại ghế, bảo đảm không trùng tên ghế trong cùng phòng.",
         ],
         "Người thực hiện đã đăng nhập và có quyền quản lý phòng chiếu, ghế ngồi."),
        ("2.2.2.3. Quản lý lịch chiếu", "uc_03.png", "Hình 2.4. Biểu đồ use case chi tiết quản lý lịch chiếu (UC03)",
         "Quản trị viên, Nhân viên quản lý", "Tổ chức các suất chiếu theo phim, định dạng, phòng chiếu và khung giờ.",
         "Use case chính Quản lý lịch chiếu: Hiển thị danh sách suất chiếu sau khi kiểm tra quyền; người quản lý lựa chọn thêm, sửa, xóa hoặc tìm kiếm lịch chiếu.",
         "Điểm mở rộng “Lựa chọn thao tác quản lý” được kích hoạt khi người thực hiện chọn chức năng tương ứng.",
         [
             "Xem danh sách lịch chiếu: Hiển thị các suất chiếu hiện hành.",
             "Kiểm tra quyền quản lý: Xác minh quyền quản lý lịch chiếu trước khi cung cấp hoặc ghi dữ liệu.",
             "Thêm lịch chiếu: Chọn phim, định dạng, phòng và khung giờ; kiểm tra trùng lịch trong cùng phòng.",
             "Sửa / Xóa lịch chiếu: Cập nhật hoặc hủy suất chiếu kèm kiểm tra đồng bộ không có ghế đã bán trên booking-service.",
             "Tìm kiếm lịch chiếu: Tra cứu suất chiếu theo phim, phòng, ngày hoặc khung giờ.",
         ],
         "Người thực hiện có quyền quản lý lịch chiếu; phim và phòng chiếu đã tồn tại."),
        ("2.2.2.4. Quản lý giá vé", "uc_04.png", "Hình 2.5. Biểu đồ use case chi tiết quản lý giá vé (UC04)",
         "Quản trị viên, Nhân viên quản lý", "Quản lý mức giá cơ sở theo phòng và loại ghế để tính tiền vé.",
         "Use case chính Quản lý giá vé: Hiển thị danh sách mức giá hiện hành sau khi kiểm tra quyền; người quản lý cập nhật hoặc tra cứu giá vé.",
         "Điểm mở rộng “Lựa chọn thao tác quản lý” được kích hoạt khi người thực hiện chọn chức năng tương ứng.",
         [
             "Xem danh sách mức giá vé: Hiển thị bảng giá theo phòng và loại ghế.",
             "Kiểm tra quyền quản lý: Xác minh quyền và kiểm tra trạng thái mở bán đồng bộ với booking-service.",
             "Thêm / Sửa / Xóa / Tra cứu giá vé: Tạo, điều chỉnh hoặc tra cứu mức giá hợp lệ; thay đổi không ảnh hưởng giá đã chốt trên đơn cũ.",
         ],
         "Người thực hiện đã đăng nhập và có quyền quản lý giá vé."),
        ("2.2.2.5. Quản lý nhân viên và phân quyền", "uc_05.png", "Hình 2.6. Biểu đồ use case chi tiết quản lý nhân viên và phân quyền (UC05)",
         "Quản trị viên", "Quản lý tài khoản nhân viên, trạng thái hoạt động và quyền sử dụng theo RBAC.",
         "Use case chính Quản lý nhân viên và phân quyền: Hiển thị danh sách nhân viên sau khi kiểm tra quyền quản trị; quản trị viên thực hiện quản lý hồ sơ, trạng thái hoặc vai trò.",
         "Điểm mở rộng “Lựa chọn thao tác quản lý” được kích hoạt khi người thực hiện chọn chức năng tương ứng.",
         [
             "Xem danh sách nhân viên: Hiển thị tài khoản nhân viên và vai trò hiện hành.",
             "Kiểm tra quyền quản lý: Xác minh quyền quản trị trước khi thao tác.",
             "Thêm / Cập nhật nhân viên: Tạo tài khoản mới hoặc sửa thông tin nhân viên.",
             "Khóa hoặc mở tài khoản: Thay đổi trạng thái hoạt động và thu hồi phiên đăng nhập khi khóa.",
             "Phân quyền / Tra cứu nhân viên: Gán vai trò/quyền RBAC và tìm kiếm theo định danh hoặc vai trò.",
         ],
         "Người thực hiện đã đăng nhập với quyền quản trị viên."),
        ("2.2.2.6. Quản lý tài liệu chatbot", "uc_06.png", "Hình 2.7. Biểu đồ use case chi tiết quản lý tài liệu chatbot (UC06)",
         "Quản trị viên", "Quản lý nguồn tài liệu hướng dẫn và điện ảnh phục vụ RAG cho trợ lý AI.",
         "Use case chính Quản lý tài liệu chatbot: Hiển thị danh sách tài liệu và trạng thái phê duyệt sau khi kiểm tra quyền; quản trị viên tải lên, xem, cập nhật, xóa hoặc duyệt tài liệu.",
         "Điểm mở rộng “Lựa chọn thao tác quản lý” được kích hoạt khi người thực hiện chọn chức năng tương ứng.",
         [
             "Xem danh sách tài liệu chatbot: Hiển thị danh sách tài liệu và trạng thái xử lý/duyệt.",
             "Kiểm tra quyền quản lý: Xác minh quyền quản trị kho tri thức.",
             "Thêm / Xem / Cập nhật / Xóa / Tìm kiếm tài liệu chatbot: Quản lý nội dung và phiên bản tài liệu.",
             "Cập nhật kho tri thức: Phân đoạn, lập chỉ mục tìm kiếm và phê duyệt nguồn hợp lệ để chatbot truy xuất.",
         ],
         "Người thực hiện đã đăng nhập với quyền quản trị viên; tài liệu đúng định dạng hỗ trợ."),
        ("2.2.2.7. Xem báo cáo thống kê", "uc_07.png", "Hình 2.8. Biểu đồ use case chi tiết xem báo cáo thống kê (UC07)",
         "Quản trị viên", "Theo dõi doanh thu, số vé bán ra, tỷ lệ sử dụng ghế và thống kê cảm xúc đánh giá.",
         "Use case chính Xem báo cáo thống kê: Kiểm tra quyền reports.view, lọc phạm vi và tổng hợp số liệu từ API Gateway; các nhóm thống kê chi tiết hiển thị theo lựa chọn.",
         "Điểm mở rộng “Chọn nhóm thống kê chi tiết” được kích hoạt khi người thực hiện chọn nhóm chỉ tiêu.",
         [
             "Kiểm tra quyền xem báo cáo: Xác minh quyền reports.view qua Identity Service.",
             "Lọc phạm vi báo cáo: Chọn khoảng ngày, phim và rạp cần thống kê.",
             "Xem thống kê doanh thu / vé bán / tỷ lệ sử dụng ghế / cảm xúc đánh giá: Tổng hợp song song từ bốn dịch vụ miền và xuất CSV khi cần.",
         ],
         "Người thực hiện đã đăng nhập với quyền xem báo cáo."),
        ("2.2.2.8. Kiểm duyệt đánh giá phim", "uc_08.png", "Hình 2.9. Biểu đồ use case chi tiết kiểm duyệt đánh giá phim (UC08)",
         "Quản trị viên, Nhân viên quản lý", "Theo dõi phản hồi khán giả, xử lý bình luận vi phạm và kích hoạt phân tích lại cảm xúc khi cần.",
         "Use case chính Kiểm duyệt đánh giá phim: Hiển thị danh sách đánh giá kèm nhãn và điểm tin cậy cảm xúc sau khi kiểm tra quyền; người quản lý lọc, ẩn/xóa hoặc chạy lại phân tích cảm xúc.",
         "Điểm mở rộng “Lựa chọn thao tác kiểm duyệt” được kích hoạt khi người thực hiện chọn chức năng tương ứng.",
         [
             "Xem danh sách đánh giá: Hiển thị nội dung đánh giá, trạng thái công khai và nhãn cảm xúc đã phân tích.",
             "Kiểm tra quyền kiểm duyệt: Xác minh quyền reviews.moderate trước khi hiển thị hoặc thay đổi dữ liệu.",
             "Lọc theo trạng thái và cảm xúc: Lọc theo phim, nhãn cảm xúc hoặc trạng thái xử lý.",
             "Ẩn hoặc xóa đánh giá vi phạm: Cập nhật trạng thái kiểm duyệt/xóa nội dung không phù hợp.",
             "Chạy lại phân tích cảm xúc: Yêu cầu tác vụ suy luận tính lại nhãn cảm xúc cho đánh giá được chọn.",
         ],
         "Người thực hiện đã đăng nhập và có quyền kiểm duyệt đánh giá."),
        ("2.2.2.9. Tra cứu đơn đặt vé trực tuyến", "uc_09.png", "Hình 2.10. Biểu đồ use case chi tiết tra cứu đơn đặt vé trực tuyến (UC09)",
         "Nhân viên bán vé", "Kiểm tra đơn đặt vé trực tuyến để đối chiếu thông tin và xác nhận check-in vé tại rạp.",
         "Use case chính Tra cứu đơn đặt vé trực tuyến: Nhân viên tìm kiếm đơn, xem chi tiết, kiểm tra trạng thái thanh toán và đối chiếu thông tin; việc check-in vé thực hiện khi khách đến rạp.",
         "Điểm mở rộng “Khách đến rạp check-in vé” được kích hoạt khi đơn đã thanh toán hợp lệ và vé ở trạng thái ISSUED.",
         [
             "Tìm kiếm / Xem chi tiết đơn trực tuyến: Tra cứu đơn theo mã đặt vé hoặc thông tin khách cung cấp.",
             "Kiểm tra trạng thái thanh toán: Xác nhận trạng thái đơn và thanh toán do máy chủ ghi nhận.",
             "Đối chiếu thông tin đặt vé: Kiểm tra khớp thông tin trước khi hỗ trợ.",
             "Check-in vé tại rạp: Chuyển trạng thái vé điện tử từ ISSUED sang USED.",
         ],
         "Nhân viên bán vé đã đăng nhập và có quyền tra cứu, check-in vé."),
        ("2.2.2.10. Hỗ trợ khách hàng", "uc_10.png", "Hình 2.11. Biểu đồ use case chi tiết hỗ trợ khách hàng (UC10)",
         "Nhân viên bán vé", "Cung cấp thông tin phim, suất chiếu, giá vé và giải đáp vướng mắc cho khách hàng.",
         "Use case chính Hỗ trợ khách hàng: Tiếp nhận yêu cầu và lựa chọn nội dung tra cứu, hướng dẫn phù hợp.",
         "Điểm mở rộng “Xác định nội dung cần hỗ trợ” được kích hoạt khi nhân viên chọn nhánh hỗ trợ tương ứng.",
         [
             "Tiếp nhận yêu cầu hỗ trợ: Ghi nhận câu hỏi hoặc vướng mắc của khách.",
             "Tra cứu thông tin phim / suất chiếu và giá vé: Kiểm tra dữ liệu hiện hành của rạp.",
             "Hướng dẫn đặt và nhận vé / Hỗ trợ kiểm tra đơn đặt vé: Giải thích quy trình hoặc kiểm tra trạng thái đơn trong phạm vi quyền.",
         ],
         "Nhân viên bán vé đã đăng nhập và có quyền tra cứu thông tin hỗ trợ."),
        ("2.2.2.11. Tra cứu phim và suất chiếu", "uc_11.png", "Hình 2.12. Biểu đồ use case chi tiết tra cứu phim và suất chiếu (UC11)",
         "Khách vãng lai, Khách hàng", "Cung cấp thông tin công khai để người xem chọn phim, suất chiếu và ghế phù hợp.",
         "Use case chính Tra cứu phim và suất chiếu: Hiển thị danh sách phim công khai; người dùng mở rộng để tìm kiếm, xem chi tiết phim, lịch chiếu, ghế trống, giá vé và đánh giá cảm xúc.",
         "Điểm mở rộng “Lựa chọn thông tin cần xem” được kích hoạt khi người dùng chọn mục tương ứng.",
         [
             "Xem danh sách phim: Hiển thị phim đang chiếu và sắp chiếu công khai.",
             "Tìm kiếm / Xem chi tiết phim / Xem lịch và phòng chiếu: Lọc phim và xem các suất chiếu hiện hành.",
             "Xem ghế trống và giá vé: Xem trạng thái ghế (ẩn danh tính người giữ) và bảng giá theo loại ghế.",
             "Xem đánh giá và cảm xúc tổng hợp: Xem các nhận xét công khai và tỷ lệ cảm xúc của phim.",
         ],
         "Người dùng truy cập website (không bắt buộc đăng nhập)."),
        ("2.2.2.12. Đặt vé trực tuyến", "uc_12.png", "Hình 2.13. Biểu đồ use case chi tiết đặt vé trực tuyến (UC12)",
         "Khách hàng", "Đặt vé, chọn đồ ăn/combo (tùy chọn) và thanh toán trực tuyến qua website.",
         "Use case chính Đặt vé trực tuyến: Khách hàng thực hiện tuần tự các bước chọn suất, chọn ghế, tùy chọn bỏng/nước, xác nhận đơn, thanh toán VNPay và nhận vé điện tử.",
         "Điểm mở rộng “Tùy chọn thêm bỏng, nước” được kích hoạt khi khách chọn thêm đồ ăn/combo sau bước giữ ghế.",
         [
             "Chọn phim và suất chiếu: Chọn phim, rạp và khung giờ còn mở bán.",
             "Chọn ghế trực tuyến: Giữ ghế tạm thời trong 600 giây qua Lua script trên booking-redis.",
             "Chọn bỏng, nước và combo (tùy chọn): Bổ sung thực đơn từ catalog-service vào đơn.",
             "Xác nhận thông tin đặt vé / Thanh toán trực tuyến: Tạo đơn và thanh toán qua VNPay Sandbox.",
             "Nhận vé điện tử: Nhận mã vé điện tử sau khi IPN/Return và worker xác nhận thành công.",
         ],
         "Khách hàng đã đăng nhập; suất chiếu còn mở bán và ghế còn khả dụng."),
        ("2.2.2.13. Quản lý tài khoản cá nhân", "uc_13.png", "Hình 2.14. Biểu đồ use case chi tiết quản lý tài khoản cá nhân (UC13)",
         "Khách vãng lai, Khách hàng", "Đăng ký, đăng nhập, xem/cập nhật thông tin cá nhân, đổi mật khẩu và đăng xuất.",
         "Use case chính Quản lý tài khoản cá nhân: Xác định trạng thái xác thực để cung cấp đăng ký/đăng nhập (Khách vãng lai) hoặc thao tác tài khoản đã xác thực (Khách hàng).",
         "Điểm mở rộng “Chọn chức năng tài khoản” được kích hoạt khi người dùng chọn chức năng tương ứng.",
         [
             "Xem trạng thái tài khoản: Kiểm tra phiên đăng nhập hiện tại.",
             "Đăng ký tài khoản / Đăng nhập: Tạo tài khoản khách hàng mới hoặc xác thực lấy JWT + refresh cookie.",
             "Cập nhật thông tin cá nhân / Đổi mật khẩu: Thiết kế mục tiêu theo dõi triển khai API tại GitHub issue #124 (giao diện khách hàng đã có tại trang tài khoản).",
             "Đăng xuất: Kết thúc phiên hiện tại và thu hồi refresh token.",
         ],
         "Đăng ký/đăng nhập không cần phiên; các thao tác cập nhật, đổi mật khẩu và đăng xuất yêu cầu đã đăng nhập."),
        ("2.2.2.14. Xem lịch sử đặt vé", "uc_14.png", "Hình 2.15. Biểu đồ use case chi tiết xem lịch sử đặt vé (UC14)",
         "Khách hàng", "Theo dõi danh sách đơn đặt vé và vé điện tử thuộc tài khoản của mình.",
         "Use case chính Xem lịch sử đặt vé: Kiểm tra quyền sở hữu và hiển thị danh sách đơn; khách hàng có thể xem chi tiết đơn hoặc vé điện tử.",
         "Điểm mở rộng “Lựa chọn đơn hoặc vé cần xem” được kích hoạt khi khách chọn một đơn cụ thể.",
         [
             "Xem danh sách đơn đặt vé / Kiểm tra quyền sở hữu đơn: Chỉ trả về các đơn thuộc đúng user_id đã xác thực.",
             "Xem chi tiết đơn đặt vé / Xem hoặc tải vé điện tử: Hiển thị thông tin suất, ghế, đồ ăn và mã QR vé đã phát hành.",
         ],
         "Khách hàng đã đăng nhập."),
        ("2.2.2.15. Sử dụng chatbot", "uc_15.png", "Hình 2.16. Biểu đồ use case chi tiết sử dụng chatbot (UC15)",
         "Khách hàng", "Hỏi đáp quy trình đặt vé từ tài liệu đã duyệt và tra cứu phim, suất chiếu, ghế trống qua trợ lý AI.",
         "Use case chính Sử dụng chatbot: Khách gửi câu hỏi và nhận câu trả lời kèm nguồn trích dẫn hoặc dữ liệu tra cứu hiện thời.",
         "Điểm mở rộng “Xử lý ý định câu hỏi” được kích hoạt theo loại nhu cầu (tra cứu nghiệp vụ hay gợi ý phim).",
         [
             "Gửi câu hỏi cho chatbot / Xem câu trả lời và nguồn: Nhập câu hỏi và đọc phản hồi có trích dẫn kiểm chứng.",
             "Tra cứu thông tin qua chatbot / Nhận gợi ý phim: Gọi private APIs của các dịch vụ miền hoặc truy xuất ai_chunks đã duyệt.",
         ],
         "Khách hàng đã đăng nhập và trong giới hạn tần suất (rate limit) trên ai-redis."),
        ("2.2.2.16. Đánh giá phim", "uc_16.png", "Hình 2.17. Biểu đồ use case chi tiết đánh giá phim (UC16)",
         "Khách hàng", "Gửi, chỉnh sửa hoặc xóa nhận xét cá nhân về phim để phục vụ cộng đồng và phân tích cảm xúc.",
         "Use case chính Đánh giá phim: Kiểm tra điều kiện đánh giá hợp lệ trước khi cho phép khách hàng viết mới, chỉnh sửa hoặc xóa đánh giá của mình.",
         "Điểm mở rộng “Lựa chọn thao tác đánh giá” được kích hoạt khi khách chọn viết mới, sửa hoặc xóa.",
         [
             "Kiểm tra điều kiện đánh giá: Xác thực tài khoản và kiểm tra tính hợp lệ của lượt đánh giá theo phim.",
             "Viết đánh giá mới / Chỉnh sửa đánh giá: Lưu nội dung theo content_version và đẩy vào hàng đợi suy luận cảm xúc.",
             "Xóa đánh giá của mình: Đánh dấu xóa mềm đánh giá thuộc đúng tài khoản sở hữu.",
         ],
         "Khách hàng đã đăng nhập."),
    ]

    for sec_title, img_name, fig_cap, act, purp, main_desc, ext_desc, sub_items, cond in uc_sections_meta:
        ch2_1_to_2_3.append(make_p(sec_title, style="u42", bold=True, sz_half=26, before=120, after=60))
        ch2_1_to_2_3.append(make_p(f"Tác nhân: {act}.", style="CinemaBody"))
        ch2_1_to_2_3.append(make_p(f"Mục đích: {purp}", style="CinemaBody"))
        fig_num = fig_cap.split(".")[0]
        ch2_1_to_2_3.append(make_p(f"Cấu trúc chi tiết của chức năng được thể hiện tại {fig_num}.", style="CinemaBody"))
        ch2_1_to_2_3.append(make_image_p(file_to_rid[img_name], img_name, max_w_cm=15.8))
        ch2_1_to_2_3.append(set_fig_caption_p(fig_cap))
        ch2_1_to_2_3.append(make_p("Mô tả use case:", style="CinemaBody", bold=True))
        ch2_1_to_2_3.append(make_p(main_desc, style="CinemaBody"))
        ch2_1_to_2_3.append(make_p(f"Điều kiện mở rộng: {ext_desc}", style="CinemaBody"))
        for it in sub_items:
            ch2_1_to_2_3.append(make_p(it, style="CinemaBody"))
        ch2_1_to_2_3.append(make_p(f"Điều kiện thực hiện: {cond}", style="CinemaBody"))

    # 2.3. Đặc tả hệ thống (Bảng 2.1 - Bảng 2.16, caption ABOVE table)
    ch2_1_to_2_3.append(make_p("2.3. Đặc tả hệ thống", style="u2", bold=True, sz_half=28, before=160, after=100))
    ch2_1_to_2_3.append(make_p(
        "Mỗi đặc tả từ Bảng 2.1 đến Bảng 2.16 xác định tác nhân, tiền điều kiện, kịch bản chuẩn, nhánh thay thế/ngoại lệ và hậu điều kiện ở mức nghiệp vụ, tách biệt với chi tiết triển khai cơ sở dữ liệu ở mục 2.4.",
        style="CinemaBody", first_line=567
    ))

    uc_tables_data = [
        ("2.3.1. Chức năng Quản lý phim", "Bảng 2.1. Đặc tả use case UC01 quản lý phim",
         "UC01 - Quản lý phim", "Quản trị viên, Nhân viên quản lý",
         "Quản lý thông tin phim phục vụ tra cứu và lập lịch chiếu.",
         "Người thực hiện đã đăng nhập và được cấp quyền quản lý phim.",
         "Tác nhân lựa chọn chức năng quản lý phim trên giao diện quản trị.",
         ["1. Người quản lý mở danh sách phim và chọn thêm phim.",
          "2. Hệ thống hiển thị biểu mẫu gồm tên, thời lượng, ngày phát hành, mô tả, thể loại và định dạng.",
          "3. Người quản lý nhập thông tin và gửi yêu cầu lưu.",
          "4. Hệ thống kiểm tra quyền, dữ liệu bắt buộc và các danh mục được tham chiếu.",
          "5. Hệ thống lưu phim cùng các liên kết thể loại, định dạng và cập nhật danh sách."],
         ["A1. Tìm kiếm, sửa hoặc xóa (xóa mềm) thay cho thêm mới; hệ thống áp dụng kiểm tra tương ứng.",
          "A2. Dữ liệu không hợp lệ: chỉ ra trường cần sửa và giữ nội dung đã nhập.",
          "A3. Phim đã có lịch chiếu hoặc đơn liên quan: áp dụng ngừng hiển thị theo ràng buộc."],
         "Thông tin phim và liên kết phân loại được lưu nhất quán; thao tác lỗi không tạo dữ liệu dở dang."),

        ("2.3.2. Chức năng Quản lý phòng chiếu và ghế ngồi", "Bảng 2.2. Đặc tả use case UC02 quản lý phòng chiếu và ghế ngồi",
         "UC02 - Quản lý phòng chiếu và ghế ngồi", "Quản trị viên, Nhân viên quản lý",
         "Quản lý rạp, loại phòng (RoomType), phòng chiếu và sơ đồ ghế dùng trong lập lịch và bán vé.",
         "Người thực hiện đã đăng nhập và có quyền quản lý phòng chiếu, ghế ngồi.",
         "Tác nhân lựa chọn chức năng quản lý phòng chiếu và ghế ngồi trên giao diện.",
         ["1. Người quản lý chọn rạp và phòng chiếu cần quản lý.",
          "2. Hệ thống tải thông tin phòng, loại phòng, loại ghế và sơ đồ ghế.",
          "3. Người quản lý chọn thêm, sửa hoặc xóa phòng/ghế và nhập dữ liệu.",
          "4. Hệ thống kiểm tra vị trí ghế, sức chứa và kiểm tra đồng bộ không xung đột với suất đang có vé đặt.",
          "5. Hệ thống lưu thay đổi hợp lệ và hiển thị sơ đồ ghế mới."],
         ["A1. Tìm kiếm phòng hoặc ghế: trả về bản ghi phù hợp, không thay đổi dữ liệu.",
          "A2. Tên ghế trùng hoặc loại ghế không thuộc phòng: từ chối lưu.",
          "A3. Phòng/ghế đang có ghế đã bán hoặc đơn hoạt động: từ chối thao tác làm sai lệch vé đã bán."],
         "Phòng và ghế có quan hệ hợp lệ; dữ liệu vé đã phát hành được bảo toàn."),

        ("2.3.3. Chức năng Quản lý lịch chiếu", "Bảng 2.3. Đặc tả use case UC03 quản lý lịch chiếu",
         "UC03 - Quản lý lịch chiếu", "Quản trị viên, Nhân viên quản lý",
         "Tổ chức các suất chiếu theo phim, phòng chiếu và thời gian.",
         "Người thực hiện có quyền quản lý lịch chiếu; phim và phòng chiếu cần sử dụng đã tồn tại.",
         "Tác nhân lựa chọn chức năng quản lý lịch chiếu trên giao diện.",
         ["1. Người quản lý chọn thêm suất chiếu.",
          "2. Hệ thống cung cấp danh sách phim, định dạng và phòng có thể sử dụng.",
          "3. Người quản lý chọn phim, phòng, ngày chiếu và thời gian bắt đầu/kết thúc.",
          "4. Hệ thống kiểm tra thời lượng, trạng thái phòng, định dạng của phim và xung đột thời gian.",
          "5. Hệ thống lưu lịch chiếu và khởi tạo trạng thái ghế sẵn sàng mở bán."],
         ["A1. Chọn tìm kiếm, sửa hoặc xóa thay cho thêm mới; hệ thống áp dụng kiểm tra tương ứng.",
          "A2. Trùng lịch trong cùng phòng hoặc định dạng không thuộc phim: từ chối lưu.",
          "A3. Suất đã có vé đặt: không xóa hoặc đổi thông tin làm sai vé; trả thông báo xung đột."],
         "Suất chiếu được lưu với phim, phòng và định dạng đúng; không tạo lịch chồng trong cùng phòng."),

        ("2.3.4. Chức năng Quản lý giá vé", "Bảng 2.4. Đặc tả use case UC04 quản lý giá vé",
         "UC04 - Quản lý giá vé", "Quản trị viên, Nhân viên quản lý",
         "Quản lý mức giá cơ sở theo phòng và loại ghế để tính tiền vé.",
         "Người thực hiện đã đăng nhập và có quyền quản lý giá vé.",
         "Tác nhân lựa chọn chức năng quản lý giá vé trên giao diện.",
         ["1. Người quản lý mở danh sách giá theo phòng và loại ghế.",
          "2. Hệ thống hiển thị mức giá đang áp dụng.",
          "3. Người quản lý nhập mức giá mới hoặc điều chỉnh giá của loại ghế.",
          "4. Hệ thống kiểm tra quyền, giá trị tiền hợp lệ và trạng thái đồng bộ mở bán.",
          "5. Hệ thống lưu giá và áp dụng cho các đơn tạo mới tiếp theo."],
         ["A1. Tra cứu giá không làm thay đổi dữ liệu.",
          "A2. Mức giá âm hoặc loại ghế không tồn tại: từ chối lưu.",
          "A3. Giá đã được chốt trên vé của đơn đã tạo: vẫn giữ nguyên khi bảng giá thay đổi."],
         "Giá hiện hành được cập nhật; giá và tổng tiền của đơn đã tạo không bị tính lại."),

        ("2.3.5. Chức năng Quản lý nhân viên và phân quyền", "Bảng 2.5. Đặc tả use case UC05 quản lý nhân viên và phân quyền",
         "UC05 - Quản lý nhân viên và phân quyền", "Quản trị viên",
         "Quản lý hồ sơ nhân viên, trạng thái tài khoản và phân quyền RBAC.",
         "Người thực hiện đã đăng nhập với quyền quản trị viên.",
         "Tác nhân lựa chọn chức năng quản lý nhân viên và phân quyền trên giao diện.",
         ["1. Quản trị viên mở danh sách nhân viên.",
          "2. Quản trị viên chọn tạo hồ sơ hoặc chọn tài khoản cần cập nhật vai trò/quyền.",
          "3. Hệ thống hiển thị thông tin tài khoản, vai trò và danh sách quyền liên quan.",
          "4. Quản trị viên nhập thông tin và lựa chọn vai trò hoặc quyền phù hợp.",
          "5. Hệ thống kiểm tra thông tin định danh, quyền quản trị và lưu thay đổi.",
          "6. Các yêu cầu nghiệp vụ tiếp theo được kiểm tra theo quyền mới."],
         ["A1. Tìm kiếm nhân viên theo tên, email hoặc vai trò: trả về danh sách khớp tiêu chí.",
          "A2. Email/tên đăng nhập trùng hoặc sửa quyền của vai trò đang được tài khoản hiện tại sử dụng: từ chối và giữ nguyên cấu hình cũ.",
          "A3. Khóa hoặc mở khóa tài khoản: cập nhật trạng thái hoạt động và thu hồi các phiên đăng nhập đang hiệu lực khi khóa."],
         "Hồ sơ và quyền nhân viên được lưu hợp lệ; tài khoản bị khóa bị chặn ngay ở yêu cầu tiếp theo."),

        ("2.3.6. Chức năng Quản lý tài liệu chatbot", "Bảng 2.6. Đặc tả use case UC06 quản lý tài liệu chatbot",
         "UC06 - Quản lý tài liệu chatbot", "Quản trị viên",
         "Quản lý nguồn kiến thức dùng để hỗ trợ câu trả lời của chatbot.",
         "Người thực hiện đã đăng nhập với quyền quản trị viên; tài liệu đúng định dạng hỗ trợ.",
         "Tác nhân lựa chọn chức năng quản lý tài liệu chatbot trên giao diện.",
         ["1. Quản trị viên chọn thêm hoặc cập nhật tài liệu chatbot.",
          "2. Quản trị viên nhập tiêu đề, nguồn, phiên bản, thời điểm hiệu lực và nội dung.",
          "3. Hệ thống kiểm tra dữ liệu và ghi nhận tài liệu để xử lý.",
          "4. Hệ thống chia nội dung thành đoạn, tạo biểu diễn tìm kiếm và gắn phiên bản xử lý.",
          "5. Quản trị viên kiểm tra và phê duyệt nguồn đủ điều kiện sử dụng.",
          "6. Hệ thống chỉ truy xuất nguồn đã duyệt và đang có hiệu lực."],
         ["A1. Tìm kiếm hoặc xem tài liệu: trả về nội dung và trạng thái xử lý/duyệt.",
          "A2. Dữ liệu nguồn không hợp lệ hoặc xử lý lỗi: thông báo lỗi, không đưa vào truy xuất.",
          "A3. Xóa hoặc thay thế tài liệu: loại bỏ đoạn cũ khỏi phạm vi truy xuất."],
         "Tài liệu và đoạn tri thức nhất quán; nguồn chưa duyệt không được dùng làm căn cứ trả lời."),

        ("2.3.7. Chức năng Xem báo cáo thống kê", "Bảng 2.7. Đặc tả use case UC07 xem báo cáo thống kê",
         "UC07 - Xem báo cáo thống kê", "Quản trị viên",
         "Theo dõi doanh thu, số vé bán ra, tỷ lệ sử dụng ghế và kết quả tổng hợp đánh giá phim.",
         "Người thực hiện đã đăng nhập với quyền xem báo cáo; chọn phạm vi thời gian hợp lệ.",
         "Tác nhân lựa chọn chức năng xem báo cáo thống kê trên giao diện.",
         ["1. Quản trị viên mở chức năng báo cáo.",
          "2. Quản trị viên chọn khoảng thời gian và bộ lọc phim hoặc rạp.",
          "3. API Gateway kiểm tra quyền xem báo cáo và điều kiện lọc.",
          "4. Hệ thống gọi song song các dịch vụ miền (đặt vé, rạp, danh mục và đánh giá) để tổng hợp số liệu.",
          "5. Hệ thống hiển thị số liệu, biểu đồ kèm thời điểm tổng hợp và hỗ trợ xuất tệp CSV."],
         ["A1. Không có dữ liệu trong phạm vi chọn: hiển thị kết quả rỗng hoặc giá trị 0 theo chỉ tiêu.",
          "A2. Khoảng thời gian không hợp lệ: yêu cầu chọn lại.",
          "A3. Một dịch vụ thành phần không phản hồi hoặc quá hạn: thông báo rõ tình trạng tổng hợp thay vì suy đoán số liệu."],
         "Báo cáo được hiển thị đúng theo bộ lọc, không làm thay đổi dữ liệu giao dịch gốc."),

        ("2.3.8. Chức năng Kiểm duyệt đánh giá phim", "Bảng 2.8. Đặc tả use case UC08 kiểm duyệt đánh giá phim",
         "UC08 - Kiểm duyệt đánh giá phim", "Quản trị viên, Nhân viên quản lý",
         "Theo dõi nội dung đánh giá phim, nhãn cảm xúc và xử lý các bình luận không phù hợp.",
         "Người thực hiện đã đăng nhập và có quyền kiểm duyệt đánh giá.",
         "Tác nhân lựa chọn chức năng Nhận xét người dùng trên giao diện quản trị.",
         ["1. Người quản lý mở danh sách đánh giá phim.",
          "2. Hệ thống hiển thị nội dung bình luận, phim, trạng thái công khai và nhãn cảm xúc kèm điểm tin cậy.",
          "3. Người quản lý lọc theo phim, nhãn cảm xúc hoặc trạng thái xử lý.",
          "4. Người quản lý chọn ẩn hoặc xóa đánh giá vi phạm quy định.",
          "5. Hệ thống cập nhật trạng thái kiểm duyệt và loại đánh giá vi phạm khỏi hiển thị công khai."],
         ["A1. Chọn chạy lại phân tích cảm xúc cho đánh giá đang chờ hoặc lỗi: hệ thống đưa đánh giá vào hàng đợi xử lý mới mà không trùng lặp bộ đếm.",
          "A2. Không đủ quyền kiểm duyệt: từ chối thao tác và giữ nguyên trạng thái đánh giá."],
         "Đánh giá vi phạm được ẩn/xóa kịp thời; số liệu tổng hợp cảm xúc phản ánh đúng các đánh giá hợp lệ."),

        ("2.3.9. Chức năng Tra cứu đơn đặt vé trực tuyến", "Bảng 2.9. Đặc tả use case UC09 tra cứu đơn đặt vé trực tuyến",
         "UC09 - Tra cứu đơn đặt vé trực tuyến", "Nhân viên bán vé",
         "Kiểm tra đơn đặt vé trực tuyến để đối chiếu thông tin và hỗ trợ check-in vé tại rạp.",
         "Nhân viên bán vé đã đăng nhập và có quyền tra cứu đơn, check-in vé.",
         "Tác nhân lựa chọn chức năng tra cứu đơn đặt vé trực tuyến trên giao diện.",
         ["1. Nhân viên nhận mã đặt vé hoặc mã vé từ khách hàng.",
          "2. Nhân viên nhập điều kiện tìm kiếm.",
          "3. Hệ thống kiểm tra quyền tra cứu và tải thông tin đơn, vé.",
          "4. Hệ thống hiển thị phim, suất, phòng, ghế, tổng tiền, trạng thái thanh toán và trạng thái vé.",
          "5. Nhân viên đối chiếu thông tin của khách với đơn.",
          "6. Khi khách vào rạp và vé đang ở trạng thái hợp lệ, nhân viên thực hiện check-in vé."],
         ["A1. Không tìm thấy đơn hoặc mã vé: yêu cầu kiểm tra lại thông tin tra cứu.",
          "A2. Đơn chưa thanh toán, hết hạn hoặc vé đã sử dụng: thông báo trạng thái, từ chối check-in lặp.",
          "A3. Thông tin đối chiếu không khớp: từ chối cung cấp chi tiết đơn."],
         "Nhân viên tra cứu đúng đơn và xác nhận check-in vé một lần duy nhất; thao tác tra cứu không đổi trạng thái thanh toán."),

        ("2.3.10. Chức năng Hỗ trợ khách hàng", "Bảng 2.10. Đặc tả use case UC10 hỗ trợ khách hàng",
         "UC10 - Hỗ trợ khách hàng", "Nhân viên bán vé",
         "Cung cấp thông tin phim, suất chiếu, giá vé và giải đáp vướng mắc tại rạp.",
         "Nhân viên bán vé đã đăng nhập và có quyền tra cứu thông tin phục vụ hỗ trợ.",
         "Tác nhân lựa chọn chức năng hỗ trợ khách hàng trên giao diện.",
         ["1. Khách nêu yêu cầu hỗ trợ với nhân viên bán vé.",
          "2. Nhân viên xác định nhóm câu hỏi về phim, suất chiếu, giá vé hoặc trạng thái đơn.",
          "3. Nhân viên nhập thông tin tra cứu tương ứng.",
          "4. Hệ thống cung cấp dữ liệu được phép xem.",
          "5. Nhân viên giải đáp cho khách hoặc hướng dẫn thao tác tiếp theo."],
         ["A1. Thiếu thông tin phim, ngày hoặc mã đơn: đề nghị khách bổ sung.",
          "A2. Vướng mắc ngoài phạm vi quyền (như đối soát giao dịch thanh toán): chuyển quản trị viên xử lý."],
         "Khách nhận thông tin dựa trên dữ liệu hiện hành; dữ liệu cá nhân được bảo vệ theo quyền."),

        ("2.3.11. Chức năng Tra cứu phim và suất chiếu", "Bảng 2.11. Đặc tả use case UC11 tra cứu phim và suất chiếu",
         "UC11 - Tra cứu phim và suất chiếu", "Khách vãng lai, Khách hàng",
         "Cung cấp thông tin công khai để người xem lựa chọn phim và suất chiếu phù hợp.",
         "Người dùng truy cập website (không cần đăng nhập).",
         "Tác nhân mở trang phim hoặc tìm kiếm phim trên giao diện.",
         ["1. Người dùng mở danh sách phim hoặc nhập từ khóa tìm kiếm.",
          "2. Hệ thống trả về phim phù hợp và thông tin công khai.",
          "3. Người dùng chọn phim, rạp và ngày cần xem.",
          "4. Hệ thống tải lịch chiếu, phòng, sơ đồ ghế trống và bảng giá của suất được chọn.",
          "5. Người dùng xem đánh giá công khai và tỷ lệ cảm xúc tổng hợp để tham khảo.",
          "6. Người dùng chuyển sang đặt vé nếu muốn tiếp tục."],
         ["A1. Không có phim hoặc suất phù hợp: hiển thị danh sách rỗng và cho phép đổi bộ lọc.",
          "A2. Suất đã ngừng bán hoặc đã bắt đầu: không hiển thị như suất đang mở bán.",
          "A3. Trạng thái ghế và giá được kiểm tra lại ở bước giữ ghế và tạo đơn."],
         "Thông tin phim, suất chiếu, ghế và cảm xúc được hiển thị công khai; chưa phát sinh giữ ghế hay đơn."),

        ("2.3.12. Chức năng Đặt vé trực tuyến", "Bảng 2.12. Đặc tả use case UC12 đặt vé trực tuyến",
         "UC12 - Đặt vé trực tuyến", "Khách hàng",
         "Đặt vé, tùy chọn bỏng/nước/combo và thanh toán trực tuyến qua website.",
         "Khách hàng đã đăng nhập; suất chiếu còn mở bán và ghế được chọn còn trống.",
         "Tác nhân chọn suất chiếu và mở sơ đồ chọn ghế.",
         ["1. Khách hàng chọn phim và suất chiếu còn mở bán.",
          "2. Khách hàng chọn ghế trên sơ đồ; hệ thống kiểm tra và giữ trọn vẹn danh sách ghế trong thời hạn 600 giây.",
          "3. Khách hàng có thể chọn thêm bỏng, nước hoặc combo (tùy chọn) và xác nhận tạo đơn.",
          "4. Hệ thống tạo giao dịch thanh toán và chuyển khách hàng sang cổng VNPay Sandbox.",
          "5. Sau khi cổng thanh toán gửi thông báo kết quả (IPN/Return), hệ thống xác minh chữ ký và số tiền.",
          "6. Hệ thống xác nhận đơn, chuyển ghế sang trạng thái đã đặt và phát hành vé điện tử một lần duy nhất.",
          "7. Hệ thống gửi email xác nhận và hiển thị vé điện tử cho khách hàng."],
         ["A1. Ghế bị người khác giữ hoặc đặt trước: từ chối toàn bộ lượt giữ ghế và yêu cầu chọn lại.",
          "A2. Quá thời hạn giữ ghế hoặc thanh toán lỗi/sai chữ ký: không xác nhận đơn hay phát hành vé.",
          "A3. Thông báo thanh toán gửi lặp: trả về kết quả đã xử lý, không cấp thêm vé.",
          "A4. Tiền thanh toán đến sau khi đơn hết hạn hoặc xung đột ghế: chuyển sang hồ sơ đối soát thanh toán, không tự cấp vé."],
         "Nhánh thành công: đơn xác nhận, ghế đã đặt và mỗi ghế có một vé điện tử hợp lệ; nhánh lỗi: không phát hành vé trùng hoặc sai."),

        ("2.3.13. Chức năng Quản lý tài khoản cá nhân", "Bảng 2.13. Đặc tả use case UC13 quản lý tài khoản cá nhân",
         "UC13 - Quản lý tài khoản cá nhân", "Khách vãng lai, Khách hàng",
         "Tạo tài khoản, xác thực phiên làm việc, xem/cập nhật thông tin cá nhân và đăng xuất.",
         "Đăng ký/đăng nhập dành cho Khách vãng lai; xem, cập nhật, đổi mật khẩu và đăng xuất yêu cầu đã đăng nhập.",
         "Tác nhân chọn chức năng Đăng ký, Đăng nhập hoặc trang Tài khoản cá nhân.",
         ["1. Khách vãng lai chọn đăng ký và nhập thông tin tài khoản mới.",
          "2. Hệ thống kiểm tra trùng tên đăng nhập/email, băm mật khẩu và gán vai trò khách hàng.",
          "3. Người dùng đăng nhập để nhận access token và refresh cookie phiên làm việc.",
          "4. Khách hàng xem thông tin tài khoản và chọn cập nhật hồ sơ hoặc đổi mật khẩu (phần API backend + gateway đang theo dõi hoàn thiện tại GitHub issue #124).",
          "5. Hệ thống kiểm tra phiên sở hữu và lưu thay đổi hợp lệ.",
          "6. Khi khách đăng xuất, hệ thống thu hồi phiên làm việc hiện tại."],
         ["A1. Tên đăng nhập hoặc email đã tồn tại: từ chối đăng ký.",
          "A2. Sai thông tin đăng nhập hoặc tài khoản bị khóa: từ chối cấp phiên.",
          "A3. Dữ liệu cập nhật không hợp lệ hoặc mật khẩu cũ không đúng: từ chối lưu và giữ nguyên thông tin cũ."],
         "Tài khoản được xác thực đúng vai trò; không cho phép người dùng tự nâng quyền khi đăng ký hoặc cập nhật hồ sơ."),

        ("2.3.14. Chức năng Xem lịch sử đặt vé", "Bảng 2.14. Đặc tả use case UC14 xem lịch sử đặt vé",
         "UC14 - Xem lịch sử đặt vé", "Khách hàng",
         "Theo dõi danh sách đơn đặt vé và vé điện tử thuộc tài khoản của khách hàng.",
         "Khách hàng đã đăng nhập.",
         "Tác nhân mở trang Thông tin & đơn vé trên giao diện.",
         ["1. Khách hàng mở mục lịch sử đặt vé sau khi đăng nhập.",
          "2. Hệ thống lọc các đơn thuộc đúng tài khoản đang đăng nhập theo thứ tự thời gian.",
          "3. Khách hàng chọn một đơn cần xem chi tiết.",
          "4. Hệ thống kiểm tra quyền sở hữu và hiển thị thông tin phim, suất, ghế, đồ ăn và trạng thái thanh toán.",
          "5. Với đơn đã xác nhận thành công, khách hàng xem mã QR vé điện tử."],
         ["A1. Chưa có đơn nào: hiển thị danh sách rỗng.",
          "A2. Truy cập đơn không thuộc tài khoản đang đăng nhập: từ chối trả dữ liệu."],
         "Khách hàng xem đúng lịch sử đơn và vé của mình, không làm thay đổi trạng thái đơn."),

        ("2.3.15. Chức năng Sử dụng chatbot", "Bảng 2.15. Đặc tả use case UC15 sử dụng chatbot",
         "UC15 - Sử dụng chatbot", "Khách hàng",
         "Tra cứu thông tin phim, suất chiếu, giá vé, ghế trống và hướng dẫn đặt vé thông qua trợ lý AI.",
         "Khách hàng đã đăng nhập; câu trả lời chỉ dựa trên dữ liệu sống hoặc tài liệu đã duyệt.",
         "Tác nhân mở khung hội thoại trợ lý AI và gửi câu hỏi.",
         ["1. Khách hàng gửi câu hỏi kèm ngữ cảnh phim, rạp hoặc ngày nếu có.",
          "2. Hệ thống xác thực phiên, kiểm tra giới hạn tần suất và quyền sở hữu hội thoại.",
          "3. Hệ thống phân tích ý định câu hỏi, hỏi làm rõ nếu thiếu dữ kiện.",
          "4. Với câu hỏi nghiệp vụ, trợ lý gọi API chỉ đọc của các dịch vụ miền; với câu hỏi hướng dẫn, trợ lý truy xuất tài liệu đã duyệt.",
          "5. Hệ thống kiểm tra tính hợp lệ của mã trích dẫn trước khi trả lời.",
          "6. Hệ thống lưu lượt hỏi/đáp vào lịch sử hội thoại và hiển thị cho khách hàng."],
         ["A1. Thiếu dữ kiện phim/ngày/rạp: trả câu hỏi làm rõ thay vì tự suy đoán.",
          "A2. Thiếu căn cứ trong tài liệu hoặc dịch vụ tra cứu lỗi: thông báo giới hạn và hướng dẫn tra cứu trực tiếp.",
          "A3. Yêu cầu tự động đặt vé hoàn toàn từ hội thoại: chỉ cung cấp thông tin hoặc chuyển xác nhận rõ ràng qua thao tác trên giao diện."],
         "Câu trả lời có căn cứ và lịch sử hội thoại được lưu đúng tài khoản; không tự ý tạo đơn hay giữ ghế khi chưa xác nhận."),

        ("2.3.16. Chức năng Đánh giá phim", "Bảng 2.16. Đặc tả use case UC16 đánh giá phim",
         "UC16 - Đánh giá phim", "Khách hàng",
         "Cho phép khách hàng gửi, chỉnh sửa hoặc xóa đánh giá về phim đã xem.",
         "Khách hàng đã đăng nhập và đáp ứng điều kiện đánh giá phim.",
         "Tác nhân mở mục Đánh giá trên trang chi tiết phim.",
         ["1. Khách hàng mở trang chi tiết phim và chuyển tới khu vực đánh giá.",
          "2. Khách hàng nhập nội dung nhận xét và gửi đánh giá.",
          "3. Hệ thống kiểm tra quyền sở hữu và điều kiện hợp lệ của lượt đánh giá.",
          "4. Hệ thống lưu đánh giá với phiên bản nội dung mới và đưa vào hàng đợi phân tích cảm xúc.",
          "5. Hệ thống hiển thị đánh giá và cập nhật lại sau khi phân tích cảm xúc hoàn tất."],
         ["A1. Khách hàng sửa hoặc xóa đánh giá trước đó của chính mình: hệ thống cập nhật phiên bản nội dung (hoặc xóa mềm) và tính lại cảm xúc tương ứng.",
          "A2. Nội dung rỗng, không đáp ứng điều kiện hoặc sửa đánh giá của người khác: từ chối thực hiện."],
         "Đánh giá được lưu đúng tác giả và phiên bản; trạng thái phân tích cảm xúc được đồng bộ không trùng lặp."),
    ]

    for idx_t, (sub_h, cap_t, uc_nm, act, purp, pre, trig, steps, alts, post) in enumerate(uc_tables_data, 1):
        ch2_1_to_2_3.append(make_p(sub_h, style="u3", bold=True, sz_half=26, before=120, after=60))
        ch2_1_to_2_3.append(make_p(f"Chi tiết đặc tả nghiệp vụ của chức năng được trình bày trong Bảng 2.{idx_t}.", style="CinemaBody"))
        ch2_1_to_2_3.append(set_table_caption_p(cap_t))
        ch2_1_to_2_3.append(make_uc_table(uc_nm, act, purp, pre, trig, steps, alts, post))

    # Replace body[i_21:i_24]
    for idx in range(i_24 - 1, i_21 - 1, -1):
        body.remove(body[idx])
    for offset, node in enumerate(ch2_1_to_2_3):
        body.insert(i_21 + offset, node)

    # --------------------------------------------------------------------------
    # D. Chương 2.4 - 2.5 (8 microservices / 29 entities #113-#120)
    # --------------------------------------------------------------------------
    i_24_new = find_idx(lambda e: e.tag == f"{W}p" and p_style(e) == "u2" and p_text(e).strip() == "2.4. Thiết kế kiến trúc microservices và hệ thống")
    i_chx = find_idx(lambda e: e.tag == f"{W}p" and not p_style(e).startswith("Mucluc") and p_text(e).strip().startswith("CHƯƠNG X"), start=i_24_new)

    ch2_4_to_2_5 = []
    ch2_4_to_2_5.append(make_p("2.4. Thiết kế kiến trúc microservices và hệ thống", style="u2", bold=True, sz_half=28, before=160, after=100))
    ch2_4_to_2_5.append(make_p(
        "Phần thiết kế trình bày bốn nội dung theo mô hình mục tiêu 8 microservices (29 thực thể nghiệp vụ chính): (1) kiến trúc tổng thể và cơ chế giao tiếp, (2) 18 biểu đồ tuần tự các luồng nghiệp vụ trọng tâm, (3) biểu đồ lớp thực thể theo 8 dịch vụ, và (4) thiết kế cơ sở dữ liệu phân tách theo từng dịch vụ (database-per-service).",
        style="CinemaBody", first_line=567
    ))

    # 2.4.1
    ch2_4_to_2_5.append(make_p("2.4.1. Kiến trúc tổng thể 8 microservices", style="u3", bold=True, sz_half=26, before=120, after=80))
    ch2_4_to_2_5.append(make_p(
        "Hệ thống gồm ứng dụng web (React/Vite), API Gateway (cổng 8080) và 8 dịch vụ backend độc lập (Hình 2.18). Giao tiếp đồng bộ sử dụng HTTP REST qua API Gateway hoặc các tuyến nội bộ cố định (kèm khóa X-Service-Key); báo cáo quản trị /admin/reports được Gateway kiểm tra quyền qua Identity rồi tổng hợp song song từ Booking, Cinema, Catalog và Review. Giao tiếp bất đồng bộ sử dụng RabbitMQ tách hai virtual host là /cinema-public và /cinema-private kết hợp mẫu Transactional Outbox và Inbox.",
        style="CinemaBody", first_line=567
    ))
    ch2_4_to_2_5.append(make_image_p(file_to_rid["arch_8_microservices.png"], "arch_8_microservices.png", max_w_cm=15.8))
    ch2_4_to_2_5.append(set_fig_caption_p("Hình 2.18. Kiến trúc tổng thể 8 microservices hệ thống Cinema Booking"))
    ch2_4_to_2_5.append(make_p("Bảng 2.17 tóm tắt cổng dịch vụ, cơ sở dữ liệu sở hữu và trách nhiệm chính của 8 microservices.", style="CinemaBody"))
    ch2_4_to_2_5.append(set_table_caption_p("Bảng 2.17. Tổng hợp 8 dịch vụ trong kiến trúc microservices Cinema Booking"))
    ch2_4_to_2_5.append(make_table(
        ["Dịch vụ", "Cổng & CSDL", "Trách nhiệm chính"],
        [
            ["identity-service", "8084 · identity_db (5 bảng)", "Quản lý tài khoản (users), RBAC (roles, permissions, role_permissions), JWT (kid), rotating refresh cookie và login_sessions."],
            ["catalog-service", "8085 · catalog_db (7 bảng chính)", "Quản lý phim, thể loại, định dạng chiếu, xóa mềm phim và thực đơn đồ ăn/combo (food_items, combo_items)."],
            ["cinema-service", "8086 · cinema_db (6 bảng chính)", "Quản lý rạp, loại phòng (room_types), phòng chiếu, loại ghế/giá cơ sở, ghế vật lý và suất chiếu; kiểm tra đồng bộ HTTP với Booking."],
            ["booking-service", "8087 · booking_db (4 bảng chính) + booking-redis", "Giữ ghế tạm 600 giây trên Redis (Lua script), quản lý trạng thái seat_status (AVAILABLE/BOOKED + version), đơn, vé (tickets) và check-in."],
            ["payment-service", "8088 · payment_db (1 bảng chính + outbox/inbox)", "Tạo URL VNPay, xác minh IPN/Return (HMAC-SHA512), lưu sổ cái giao dịch và kết quả fulfillment trên một bảng payments duy nhất."],
            ["review-service", "8083 · review_db (2 bảng chính)", "Quản lý đánh giá phim theo content_version, kiểm duyệt và worker hàng đợi DB chạy phân tích cảm xúc."],
            ["ai-service", "8082 · ai_db (4 bảng chính) + ai-redis", "Quản lý hội thoại, kho tri thức RAG (ai_documents, ai_chunks), gọi OpenAI Responses API và private read APIs."],
            ["notification-service", "8081 · notification_db (1 bảng chính + inbox)", "Nhận yêu cầu gửi email qua vhost /cinema-private của RabbitMQ, lưu delivery_jobs và gửi SMTP."],
        ],
        [2000, 2500, 4800],
    ))

    # 2.4.2 (18 sequence diagrams)
    ch2_4_to_2_5.append(make_p("2.4.2. Biểu đồ tuần tự các luồng nghiệp vụ", style="u3", bold=True, sz_half=26, before=120, after=80))
    ch2_4_to_2_5.append(make_p(
        "Mục này trình bày 18 biểu đồ tuần tự (từ Hình 2.19 đến Hình 2.36) mô tả thứ tự tương tác giữa tác nhân, giao diện web/API Gateway, 8 microservices, Redis và RabbitMQ theo kiến trúc mục tiêu.",
        style="CinemaBody", first_line=567
    ))

    seq_sections = [
        ("2.4.2.1. Thêm phim", "seq_01_add_film.png", "Hình 2.19. Biểu đồ tuần tự chức năng thêm phim",
         "Web gửi yêu cầu qua API Gateway tới catalog-service (POST /admin/films). Dịch vụ xác thực quyền films.manage qua identity-service trước khi kiểm tra danh mục thể loại/định dạng và lưu vào catalog_db (Hình 2.19)."),
        ("2.4.2.2. Thêm ghế vào phòng chiếu", "seq_02_add_seat.png", "Hình 2.20. Biểu đồ tuần tự chức năng thêm ghế vào phòng chiếu",
         "cinema-service xác thực quyền qua identity-service, kiểm tra đồng bộ với booking-service bảo đảm không có ghế đã bán xung đột, sau đó kiểm tra trùng tên ghế, sức chứa phòng và lưu vào cinema_db (Hình 2.20)."),
        ("2.4.2.3. Tạo suất chiếu", "seq_03_create_showtime.png", "Hình 2.21. Biểu đồ tuần tự chức năng tạo suất chiếu",
         "cinema-service đọc thông tin phim/định dạng từ catalog-service qua API nội bộ, kiểm tra xung đột khung giờ trong cùng phòng, lưu showtimes vào cinema_db và khởi tạo trạng thái ghế AVAILABLE sang booking-service (Hình 2.21)."),
        ("2.4.2.4. Cập nhật giá loại ghế", "seq_04_update_seat_price.png", "Hình 2.22. Biểu đồ tuần tự chức năng cập nhật giá loại ghế",
         "cinema-service kiểm tra đồng bộ HTTP với booking-service để bảo đảm không làm sai lệch giao dịch đang mở bán rồi cập nhật seat_types.base_price trong cinema_db; giá đã chốt trên bảng tickets của đơn cũ giữ nguyên (Hình 2.22)."),
        ("2.4.2.5. Xem báo cáo theo bộ lọc", "seq_05_view_reports.png", "Hình 2.23. Biểu đồ tuần tự chức năng xem báo cáo theo bộ lọc (Gateway)",
         "Thay cho dịch vụ báo cáo tách rời, API Gateway xác thực quyền reports.view qua identity-service rồi gọi song song (asyncio.gather) các API thống kê nội bộ trên booking-service, cinema-service, catalog-service và review-service để hợp nhất kết quả JSON/CSV (Hình 2.23)."),
        ("2.4.2.6. Tra cứu và check-in vé trực tuyến", "seq_06_staff_verify_checkin.png", "Hình 2.24. Biểu đồ tuần tự chức năng tra cứu và check-in vé trực tuyến",
         "Nhân viên bán vé tra cứu đơn và vé từ snapshot bất biến trong booking_db, đối chiếu thông tin với khách và thực hiện POST /tickets/{ticket_code}/check-in để chuyển vé từ ISSUED sang USED (Hình 2.24)."),
        ("2.4.2.7. Tra cứu thông tin để hỗ trợ khách", "seq_07_staff_support_lookup.png", "Hình 2.25. Biểu đồ tuần tự chức năng tra cứu thông tin hỗ trợ khách",
         "Giao diện hỗ trợ gọi qua API Gateway tới đúng dịch vụ sở hữu dữ liệu gồm catalog-service (phim), cinema-service (suất, giá ghế) và booking-service (số ghế còn trống) như minh họa ở Hình 2.25."),
        ("2.4.2.8. Tra cứu phim, suất và ghế trống", "seq_08_customer_browse_movies.png", "Hình 2.26. Biểu đồ tuần tự chức năng tra cứu phim, suất chiếu và ghế trống",
         "API Gateway định tuyến yêu cầu công khai tới từng dịch vụ miền tương ứng: catalog-service (danh sách và chi tiết phim), review-service (đánh giá và tổng hợp cảm xúc), cinema-service (suất chiếu) và booking-service (sơ đồ ghế trống, ẩn danh tính người giữ ghế) (Hình 2.26)."),
        ("2.4.2.9. Luồng đặt vé trực tuyến – Giai đoạn 1: Giữ ghế và tạo đơn", "seq_09a_booking_hold_create.png", "Hình 2.27. Biểu đồ tuần tự luồng đặt vé trực tuyến – Giai đoạn 1: Giữ ghế và tạo đơn",
         "Booking Service kiểm tra seat_status chưa BOOKED rồi chạy Lua script nguyên tử trên booking-redis để giữ trọn danh sách ghế trong 600 giây; khi tạo đơn (POST /bookings), dịch vụ xác minh khóa giữ của đúng tài khoản, đọc giá hiện hành từ Cinema và Catalog rồi lưu đơn PENDING cùng vé snapshot (Hình 2.27)."),
        ("2.4.2.10. Luồng đặt vé trực tuyến – Giai đoạn 2: Thanh toán VNPay và cấp vé", "seq_09b_booking_vnpay_issue.png", "Hình 2.28. Biểu đồ tuần tự luồng đặt vé trực tuyến – Giai đoạn 2: Thanh toán VNPay và cấp vé",
         "Payment Service ký URL VNPay từ dữ liệu checkout của Booking, xác minh IPN (HMAC-SHA512), lưu bảng payments và phát PaymentCaptured.v1; Booking Worker chống lặp qua inbox_events, cập nhật seat_status sang BOOKED theo version, xác nhận đơn và gửi yêu cầu tới Notification Service phát email (Hình 2.28)."),
        ("2.4.2.11. Chọn bỏng, nước và combo", "seq_10_food_combos.png", "Hình 2.29. Biểu đồ tuần tự chức năng chọn bỏng, nước và combo",
         "Sau khi giữ ghế, khách hàng xem thực đơn từ catalog-service (GET /food-items, POST /food-items/quote tham khảo); khi tạo đơn, booking-service đối chiếu giá gốc qua API nội bộ của catalog-service và lưu snapshot vào booking_food_items (Hình 2.29)."),
        ("2.4.2.12. Đăng ký tài khoản khách hàng", "seq_11_register.png", "Hình 2.30. Biểu đồ tuần tự chức năng đăng ký tài khoản khách hàng",
         "Identity Service kiểm tra trùng username/email, băm mật khẩu bằng bcrypt rồi lưu tài khoản hoạt động với vai trò khách hàng vào identity_db (Hình 2.30)."),
        ("2.4.2.13. Đăng nhập", "seq_12_login.png", "Hình 2.31. Biểu đồ tuần tự chức năng đăng nhập",
         "Identity Service xác minh mật khẩu và trạng thái is_active, lưu login_sessions theo SHA-256 refresh_digest, trả về JWT access token (HS256, kid) và đặt refresh_token qua cookie HttpOnly (Hình 2.31)."),
        ("2.4.2.14. Cập nhật hồ sơ hoặc đổi mật khẩu", "seq_13_profile_password.png", "Hình 2.32. Biểu đồ tuần tự chức năng cập nhật hồ sơ hoặc đổi mật khẩu",
         "Hình 2.32 mô tả thiết kế mục tiêu cho chức năng cập nhật hồ sơ và đổi mật khẩu của khách hàng (đang được theo dõi hoàn thiện endpoint ở identity-service và định tuyến gateway tại GitHub issue #124)."),
        ("2.4.2.15. Xem lịch sử và chi tiết đơn của mình", "seq_14_booking_history.png", "Hình 2.33. Biểu đồ tuần tự chức năng xem lịch sử và chi tiết đơn đặt vé",
         "booking-service xác thực phiên qua identity-service, kiểm tra quyền sở hữu booking.user_id và trả về chi tiết ghế, món/combo cùng mã vé từ snapshot bất biến trong booking_db (Hình 2.33)."),
        ("2.4.2.16. Chatbot tra cứu dữ liệu nghiệp vụ", "seq_15_chatbot_live_data.png", "Hình 2.34. Biểu đồ tuần tự chức năng chatbot tra cứu dữ liệu nghiệp vụ",
         "AI Service xác thực phiên, kiểm tra rate limit trên ai-redis, gọi OpenAI Responses API để lập kế hoạch tối đa 3 bước chỉ đọc tới các API nội bộ của Catalog, Cinema, Booking và Review rồi tổng hợp câu trả lời bám sát dữ liệu sống (Hình 2.34)."),
        ("2.4.2.17. Chatbot trả lời từ tài liệu đã duyệt", "seq_16_chatbot_rag_docs.png", "Hình 2.35. Biểu đồ tuần tự chức năng chatbot trả lời từ tài liệu đã duyệt",
         "AI Service truy xuất các đoạn trích từ ai_chunks thỏa điều kiện approved=true và hiệu lực, để mô hình sinh câu trả lời kèm citation ID, đối chiếu lại với đoạn nguồn rồi mới lưu vào ai_messages (Hình 2.35)."),
        ("2.4.2.18. Đánh giá phim và phân tích cảm xúc", "seq_17_review_sentiment.png", "Hình 2.36. Biểu đồ tuần tự chức năng đánh giá phim và phân tích cảm xúc",
         "review-service kiểm tra điều kiện đánh giá hợp lệ, lưu reviews theo content_version và đẩy vào hàng đợi để review-worker poll (FOR UPDATE SKIP LOCKED), chạy suy luận hai tầng (Logistic Regression -> fallback ViSoBERT) và lưu kết quả vào review_sentiments (Hình 2.36)."),
    ]
    for s_h, s_img, s_cap, s_txt in seq_sections:
        ch2_4_to_2_5.append(make_p(s_h, style="u42", bold=True, sz_half=26, before=120, after=60))
        ch2_4_to_2_5.append(make_p(s_txt, style="CinemaBody"))
        ch2_4_to_2_5.append(make_image_p(file_to_rid[s_img], s_img, max_w_cm=15.8))
        ch2_4_to_2_5.append(set_fig_caption_p(s_cap))

    # 2.4.3 Entity Class Diagram (29 entities)
    ch2_4_to_2_5.append(make_p("2.4.3. Thiết kế biểu đồ lớp thực thể theo microservices", style="u3", bold=True, sz_half=26, before=140, after=80))
    ch2_4_to_2_5.append(make_p(
        "Trong kiến trúc 8 microservices, toàn hệ thống gồm 29 lớp thực thể nghiệp vụ chính phân tách theo từng dịch vụ sở hữu (Hình 2.37). Các lớp bên trong cùng miền sử dụng quan hệ kết hợp chặt (Composition) hoặc tập hợp (Aggregation); giữa các dịch vụ chỉ tham chiếu gián tiếp qua định danh hoặc snapshot bất biến, không tạo khóa ngoại hay liên kết ORM xuyên dịch vụ.",
        style="CinemaBody", first_line=567
    ))
    ch2_4_to_2_5.append(make_image_p(file_to_rid["class_8svc_29entities.png"], "class_8svc_29entities.png", max_w_cm=15.8))
    ch2_4_to_2_5.append(set_fig_caption_p("Hình 2.37. Biểu đồ lớp thực thể tổng thể hệ thống (8 microservices – 29 thực thể chính)"))

    ch2_4_to_2_5.append(make_p("2.4.3.1. Mô tả các lớp thực thể theo 8 dịch vụ", style="u42", bold=True, sz_half=26, before=120, after=60))
    ch2_4_to_2_5.append(make_p("Bảng 2.18 tóm tắt 29 thực thể nghiệp vụ chính được phân bổ về 8 microservices.", style="CinemaBody"))
    ch2_4_to_2_5.append(set_table_caption_p("Bảng 2.18. Mô tả các nhóm lớp thực thể theo 8 microservices (29 thực thể chính)"))
    ch2_4_to_2_5.append(make_table(
        ["STT", "Nhóm lớp thực thể (Dịch vụ)", "Mô tả trách nhiệm"],
        [
            ["1", "User, Role, Permission, RolePermission (Identity)", "Quản lý tài khoản (is_active), vai trò (ADMIN, MANAGER, STAFF, USER) và phân quyền RBAC; phiên đăng nhập quản lý qua bảng hạ tầng login_sessions."],
            ["2", "Film, Genre, FilmGenre, Format, FilmFormat (Catalog)", "Quản lý danh mục phim, thời lượng, xóa mềm (deleted_at), thể loại, định dạng chiếu và catalog_version."],
            ["3", "FoodItem, ComboItem (Catalog)", "Quản lý thực đơn bỏng, nước, combo và cấu phần món kèm theo."],
            ["4", "Theater, RoomType, CinemaRoom, SeatType, Seat, Showtime (Cinema)", "Quản lý rạp, loại phòng chuẩn hóa (RoomType), phòng chiếu, loại ghế/giá cơ sở, ghế vật lý và suất chiếu."],
            ["5", "SeatStatus, Booking, Ticket, BookingFoodItem (Booking)", "Quản lý trạng thái ghế bền vững (AVAILABLE/BOOKED + version), đơn đặt vé, vé check-in (gộp thông tin chi tiết đơn) và snapshot đồ ăn."],
            ["6", "Payment (Payment)", "Bảng thanh toán duy nhất lưu giao dịch VNPay (merchant_ref, transaction_ref), số tiền, trạng thái PAID và kết quả fulfillment_outcome."],
            ["7", "Review, ReviewSentiment (Review)", "Lưu đánh giá phim theo content_version, trạng thái kiểm duyệt và kết quả phân tích cảm xúc (nhãn, điểm, model_version)."],
            ["8", "KnowledgeDocument, KnowledgeChunk, AIConversation, AIMessage (AI)", "Lưu tài liệu tri thức RAG, đoạn trích embedding, hội thoại thuộc tài khoản và lượt hỏi/đáp kèm nguồn trích dẫn."],
            ["9", "DeliveryJob (Notification)", "Lưu tác vụ gửi email xác nhận đặt vé từ hàng đợi /cinema-private và trạng thái gửi qua SMTP."],
        ],
        [750, 3150, 5400],
    ))

    # 2.4.4 Database design (8 DBs, 29 main tables + outbox/inbox/sessions)
    ch2_4_to_2_5.append(make_p("2.4.4. Thiết kế cơ sở dữ liệu phân tách theo microservices", style="u3", bold=True, sz_half=26, before=140, after=80))
    ch2_4_to_2_5.append(make_p(
        "Hệ thống áp dụng mô hình database-per-service với 8 cơ sở dữ liệu PostgreSQL độc lập (29 bảng nghiệp vụ chính kèm các bảng hạ tầng phiên/outbox/inbox, Hình 2.38). Không có khóa ngoại (FK) hay truy vấn JOIN xuyên cơ sở dữ liệu; 20 liên kết khóa ngoại chỉ tồn tại nội bộ trong phạm vi từng cơ sở dữ liệu miền.",
        style="CinemaBody", first_line=567
    ))
    ch2_4_to_2_5.append(make_image_p(file_to_rid["erd_8svc_29tables.png"], "erd_8svc_29tables.png", max_w_cm=15.8))
    ch2_4_to_2_5.append(set_fig_caption_p("Hình 2.38. Biểu đồ ERD phân tách theo 8 microservices (29 bảng nghiệp vụ chính)"))

    ch2_4_to_2_5.append(make_p("2.4.4.1. Từ điển dữ liệu theo 8 dịch vụ", style="u42", bold=True, sz_half=26, before=120, after=60))
    ch2_4_to_2_5.append(make_p("Bảng 2.19 tổng hợp các bảng dữ liệu nghiệp vụ chính và thành phần hạ tầng lưu trữ của 8 microservices.", style="CinemaBody"))
    ch2_4_to_2_5.append(set_table_caption_p("Bảng 2.19. Từ điển dữ liệu phân tách theo 8 microservices"))
    ch2_4_to_2_5.append(make_table(
        ["Dịch vụ", "Bảng nghiệp vụ chính & hạ tầng", "Ý nghĩa lưu trữ"],
        [
            ["identity-service", "users, roles, permissions, role_permissions (+ login_sessions)", "Lưu tài khoản (is_active), vai trò RBAC, quyền chức năng và phiên đăng nhập/thu hồi refresh_digest."],
            ["catalog-service", "films, genres, film_genres, formats, film_formats, food_items, combo_items (+ outbox/inbox)", "Lưu danh mục phim, thể loại, định dạng, thực đơn đồ ăn/combo và bảng kỹ thuật sự kiện."],
            ["cinema-service", "theaters, room_types, cinema_rooms, seat_types, seats, showtimes (+ outbox/inbox)", "Lưu thông tin rạp, loại phòng, phòng chiếu, loại ghế/giá cơ sở, ghế vật lý và suất chiếu."],
            ["booking-service", "seat_status, bookings, tickets, booking_food_items (+ booking-redis, outbox/inbox)", "Lưu trạng thái ghế bền vững (AVAILABLE/BOOKED + version), đơn đặt vé, vé điện tử/check-in và snapshot đồ ăn; giữ ghế tạm dùng booking-redis."],
            ["payment-service", "payments (+ outbox/inbox)", "Bảng duy nhất lưu giao dịch thanh toán VNPay, tham chiếu đối soát và trạng thái fulfillment."],
            ["review-service", "reviews, review_sentiments (+ outbox/inbox)", "Lưu bình luận theo content_version, hàng đợi phân tích và kết quả cảm xúc kèm model_version."],
            ["ai-service", "ai_documents, ai_chunks, ai_conversations, ai_messages (+ ai-redis)", "Lưu tài liệu RAG, đoạn trích embedding, hội thoại và tin nhắn kèm metadata trích dẫn."],
            ["notification-service", "delivery_jobs (+ inbox_events)", "Lưu hàng đợi gửi email xác nhận đặt vé nhận từ /cinema-private và trạng thái gửi SMTP."],
        ],
        [2000, 3400, 3900],
    ))

    ch2_4_to_2_5.append(make_p("2.4.4.2. Ràng buộc dữ liệu và chỉ mục", style="u42", bold=True, sz_half=26, before=120, after=60))
    ch2_4_to_2_5.append(make_p("Dữ liệu tiền tệ sử dụng kiểu NUMERIC(12,2) để bảo đảm độ chính xác số học; các mốc thời gian giao dịch lưu kèm múi giờ. Bảng 2.20 tổng hợp các ràng buộc toàn vẹn chính theo từng miền dịch vụ.", style="CinemaBody"))
    ch2_4_to_2_5.append(set_table_caption_p("Bảng 2.20. Các ràng buộc dữ liệu quan trọng theo dịch vụ"))
    ch2_4_to_2_5.append(make_table(
        ["Nhóm ràng buộc", "Thiết kế và ý nghĩa"],
        [
            ["Định danh & phiên (Identity)", "username và email duy nhất; users.role_id tham chiếu roles; login_sessions quản lý SHA-256 refresh_digest và revoked_at."],
            ["Danh mục (Catalog)", "(film_id, genre_id) và (film_id, format_id) duy nhất; food_items và combo_items lưu giá gốc làm căn cứ snapshot khi tạo đơn."],
            ["Phòng, ghế & lịch (Cinema)", "Tên ghế duy nhất trong phòng; room_type_id tham chiếu room_types; ràng buộc chống trùng khung giờ suất chiếu trong cùng phòng."],
            ["Giữ ghế, đơn & vé (Booking)", "Khóa giữ ghế tạm theo cặp (showtime_id, seat_id) trên Redis với TTL 600 giây; UNIQUE (showtime_id, seat_id) và version trên seat_status; ticket_code duy nhất."],
            ["Thanh toán (Payment)", "merchant_ref duy nhất; (provider, transaction_ref) duy nhất trên bảng payments; trạng thái PAID không lùi về FAILED/CANCELLED."],
            ["Đánh giá & tri thức (Review & AI)", "(user_id, film_id) duy nhất trong reviews; ai_chunks gắn document_id; ai_messages xóa cascade theo hội thoại."],
            ["Nhất quán sự kiện (Outbox/Inbox)", "inbox_events lưu event_id tại dịch vụ nhận để chặn xử lý lặp trên cùng sự kiện."],
        ],
        [2800, 6500],
    ))

    ch2_4_to_2_5.append(make_p("2.4.4.3. Trạng thái ghế, đơn, thanh toán và vé", style="u42", bold=True, sz_half=26, before=120, after=60))
    ch2_4_to_2_5.append(make_p("Bảng 2.21 trình bày các trạng thái nghiệp vụ và điều kiện chuyển đổi giữa Booking Service và Payment Service.", style="CinemaBody"))
    ch2_4_to_2_5.append(set_table_caption_p("Bảng 2.21. Trạng thái nghiệp vụ và điều kiện chuyển đổi"))
    ch2_4_to_2_5.append(make_table(
        ["Đối tượng", "Trạng thái và chuyển đổi", "Điều kiện chính"],
        [
            ["Giữ ghế tạm (Redis)", "Không có khóa -> Giữ cho user_id (TTL 600 giây); hết hạn tự giải phóng", "Lua script kiểm tra nguyên tử toàn bộ danh sách ghế của lượt chọn; xung đột một ghế trả 409."],
            ["Ghế bền vững (seat_status)", "AVAILABLE -> BOOKED", "Chỉ chuyển sang BOOKED khi đơn hợp lệ được xác nhận thanh toán với kiểm tra version khớp (optimistic locking)."],
            ["Đơn đặt vé (bookings)", "PENDING -> CONFIRMED; PENDING -> EXPIRED/CANCELLED", "Đơn còn hạn (expires_at) và tất cả ghế cập nhật BOOKED thành công."],
            ["Thanh toán (payments)", "PENDING -> PAID hoặc FAILED/CANCELLED; fulfillment_outcome: PENDING -> CONFIRMED | REJECTED", "Xác minh chữ ký HMAC-SHA512, mã tham chiếu và số tiền từ VNPay; PAID không lùi trạng thái."],
            ["Vé điện tử (tickets)", "ISSUED -> USED hoặc CANCELLED", "Cấp mỗi ghế một vé duy nhất khi đơn CONFIRMED; chuyển USED khi check-in tại rạp."],
        ],
        [2200, 3200, 3900],
    ))
    ch2_4_to_2_5.append(make_p(
        "Cơ chế giữ ghế tạm thời sử dụng Lua script nguyên tử trên booking-redis (TTL cố định 600 giây), tách biệt với trạng thái bền vững AVAILABLE/BOOKED và khóa lạc quan version trong bảng seat_status của booking_db. Khi hết hạn giữ ghế, Redis tự động giải phóng khóa mà không cần tiến trình quét bảng trên PostgreSQL.",
        style="CinemaBody", first_line=567
    ))
    ch2_4_to_2_5.append(make_p(
        "Luồng xác nhận thanh toán vận hành theo mô hình Saga bất đồng bộ: Payment Service xác minh IPN/Return từ VNPay, cập nhật payments (status='PAID', outcome='PENDING') và ghi sự kiện PaymentCaptured.v1 vào outbox_events trong cùng giao dịch. Worker của Booking Service ghi inbox_events chống trùng lặp, kiểm tra đơn chưa hết hạn, cập nhật seat_status sang BOOKED theo version, chuyển bookings sang CONFIRMED, cấp vé ISSUED và phát PaymentBookingResult.v1 cùng BookingConfirmationEmailRequested.v1. Nếu đơn hết hạn hoặc xung đột ghế, giao dịch vẫn giữ trong bảng payments ở trạng thái cần đối soát (REJECTED/REQUIRES_REVIEW), tránh cấp vé sai.",
        style="CinemaBody", first_line=567
    ))

    ch2_4_to_2_5.append(make_p("2.4.4.4. Luồng phân tích cảm xúc đánh giá (Review Service)", style="u42", bold=True, sz_half=26, before=120, after=60))
    ch2_4_to_2_5.append(make_p(
        "Khi khách tạo hoặc sửa đánh giá, review-service lưu nội dung kèm content_version. Worker review-worker đọc hàng đợi từ review_db (FOR UPDATE SKIP LOCKED kèm lease), tiền xử lý văn bản và chạy chuỗi suy luận hai tầng (TF-IDF + Logistic Regression làm tầng chính; gọi fallback ViSoBERT khi xác suất lớn nhất nhỏ hơn ngưỡng 0,65), rồi lưu nhãn, điểm số và model_version khớp với content_version vào review_sentiments.",
        style="CinemaBody", first_line=567
    ))

    ch2_4_to_2_5.append(make_p("2.4.4.5. Luồng tri thức và trợ lý AI (AI Service)", style="u42", bold=True, sz_half=26, before=120, after=60))
    ch2_4_to_2_5.append(make_p(
        "Tài liệu tri thức được quản lý trong ai_documents theo phiên bản, cờ phê duyệt (approved) và thời điểm hiệu lực (effective_at), sau đó chia đoạn lưu trong ai_chunks. Dữ liệu động (phim, suất chiếu, giá vé, ghế trống) được ai-service truy vấn trực tiếp qua private HTTP APIs của các dịch vụ sở hữu. Khi sinh câu trả lời từ mô hình ngôn ngữ qua OpenAI Responses API, hệ thống kiểm tra danh sách mã đoạn trích (citation ID) hợp lệ và từ chối nếu thiếu căn cứ; hội thoại lưu tại ai_conversations/ai_messages và giới hạn tần suất lưu trên ai-redis.",
        style="CinemaBody", first_line=567
    ))

    ch2_4_to_2_5.append(make_p("2.4.4.6. Mức độ hoàn thiện thiết kế microservices và lộ trình đồng bộ", style="u42", bold=True, sz_half=26, before=120, after=60))
    ch2_4_to_2_5.append(make_p("Bảng 2.22 đối chiếu các hạng mục chính của kiến trúc mục tiêu 8 microservices với hiện trạng mã nguồn đang cập nhật từ nền trước đó.", style="CinemaBody"))
    ch2_4_to_2_5.append(set_table_caption_p("Bảng 2.22. Đánh giá mức độ hoàn thiện và hướng mở rộng kiến trúc"))
    ch2_4_to_2_5.append(make_table(
        ["Hạng mục", "Trạng thái trong thiết kế mục tiêu 8 microservices"],
        [
            ["Chuẩn hóa loại phòng & gộp bảng vé (#113, #114)", "Đã hoàn tất trong mã nguồn: bảng room_types, API /admin/room-types và bảng tickets gộp thông tin chi tiết đơn."],
            ["Giữ ghế Redis Lua & dọn bảng di sản (#115–#118)", "Đang chuyển tiếp từ nền M10 sang Redis Lua TTL 600s + optimistic lock seat_status và đồng bộ HTTP trực tiếp Cinema–Booking."],
            ["Đơn giản hóa Payment & Gateway Reports (#119, #120)", "Đang gom Payment về một bảng payments duy nhất và chuyển tổng hợp báo cáo /admin/reports về API Gateway."],
            ["Cập nhật hồ sơ & đổi mật khẩu khách hàng (UC13)", "Giao diện tài khoản đã có thao tác cập nhật; API backend identity-service và định tuyến gateway đang theo dõi tại GitHub issue #124."],
            ["Phân tích cảm xúc & Trợ lý AI RAG", "Đã có service, giao diện và pipeline thực nghiệm/tri thức; chi tiết đánh giá thực nghiệm trình bày ở Chương 3 và Chương 4."],
            ["Độ sẵn sàng cao (HA) & triển khai thực tế", "Hiện chạy thử cục bộ bằng Docker Compose; môi trường vận hành thực tế cần bổ sung cluster, TLS/mTLS và giám sát DLQ tập trung."],
        ],
        [3200, 6100],
    ))

    # 2.5 Kết chương
    ch2_4_to_2_5.append(make_p("2.5. Kết chương", style="u2", bold=True, sz_half=28, before=160, after=100))
    ch2_4_to_2_5.append(make_p(
        "Chương 2 đã trình bày bài toán nghiệp vụ, các tác nhân tham gia, biểu đồ use case tổng quan, 16 biểu đồ phân rã chức năng và 16 bảng đặc tả chi tiết (loại bỏ bán vé tại quầy, bổ sung kiểm duyệt đánh giá UC08 và đánh giá phim UC16). Ở phần thiết kế, chương đã làm rõ kiến trúc 8 microservices giao tiếp qua API Gateway, HTTP nội bộ và RabbitMQ, 18 biểu đồ tuần tự, biểu đồ lớp thực thể và 8 cơ sở dữ liệu PostgreSQL phân tách (29 thực thể/bảng nghiệp vụ chính) cùng cơ chế giữ ghế bằng Redis Lua kết hợp khóa lạc quan trên seat_status.",
        style="CinemaBody", first_line=567
    ))
    ch2_4_to_2_5.append(make_p(
        "Trên nền tảng kiến trúc và mô hình dữ liệu này, các chương tiếp theo sẽ trình bày thực nghiệm phân tích cảm xúc, xây dựng trợ lý RAG, cấu trúc mã nguồn và quá trình cài đặt, kiểm thử hệ thống.",
        style="CinemaBody", first_line=567
    ))

    for idx in range(i_chx - 1, i_24_new - 1, -1):
        body.remove(body[idx])
    for offset, node in enumerate(ch2_4_to_2_5):
        body.insert(i_24_new + offset, node)

    # --------------------------------------------------------------------------
    # E. Chương X -> CHƯƠNG 6. CÀI ĐẶT, TRIỂN KHAI VÀ KIỂM THỬ HỆ THỐNG
    # --------------------------------------------------------------------------
    i_chx_new = find_idx(lambda e: e.tag == f"{W}p" and not p_style(e).startswith("Mucluc") and p_text(e).strip().startswith("CHƯƠNG X"))
    # Remove any trailing paragraphs from i_chx_new to sectPr (preserve final sectPr!)
    i_sect = len(body) - 1
    assert body[i_sect].tag == f"{W}sectPr"

    # Extract clean reusable UI image paragraphs from backup indices 634..690 before deleting
    # Wait: indices shifted after body mutations; let's pull UI drawings from backup_root directly!
    bak_root = etree.fromstring(files["word/document.xml"])  # note: original document.xml before backup? No, files["word/document.xml"] is original!
    bak_body = bak_root.find(f"{W}body")

    def clone_img_p_from_bak(bak_idx):
        el = copy.deepcopy(bak_body[bak_idx])
        # normalize width to max 15.6 cm if wider
        for ext in el.findall(f".//{WP}extent"):
            cx = int(ext.attrib["cx"])
            cy = int(ext.attrib["cy"])
            max_cx = int(15.5 * EMU_PER_CM)
            if cx > max_cx:
                scale = max_cx / cx
                ext.set("cx", str(max_cx))
                ext.set("cy", str(int(cy * scale)))
                for aext in el.findall(f".//{A}ext"):
                    aext.set("cx", str(max_cx))
                    aext.set("cy", str(int(cy * scale)))
        pPr = el.find(f"{W}pPr")
        if pPr is not None and pPr.find(f"{W}keepNext") is None:
            etree.SubElement(pPr, f"{W}keepNext")
        return el

    ch6_nodes = []
    pb_ch6 = etree.Element(f"{W}p")
    r_pb6 = etree.SubElement(pb_ch6, f"{W}r")
    etree.SubElement(r_pb6, f"{W}br", **{f"{W}type": "page"})
    ch6_nodes.append(pb_ch6)

    ch6_nodes.append(make_p("CHƯƠNG 6. CÀI ĐẶT, TRIỂN KHAI VÀ KIỂM THỬ HỆ THỐNG", style="u1", bold=True, sz_half=32, align="center", before=120, after=160))
    ch6_nodes.append(make_p("6.1. Cài đặt", style="u2", bold=True, sz_half=28, before=120, after=80))
    ch6_nodes.append(make_p("6.1.1. Sơ đồ kiến trúc hệ thống", style="u3", bold=True, sz_half=26, before=100, after=60))
    ch6_nodes.append(make_p(
        "Kiến trúc triển khai tổng thể gồm giao diện web, API Gateway và 8 microservices nghiệp vụ của hệ thống Cinema Booking được minh họa trong Hình 6.1.",
        style="CinemaBody", first_line=567
    ))
    ch6_nodes.append(make_image_p(file_to_rid["arch_8_microservices.png"], "arch_8_microservices.png", max_w_cm=15.8))
    ch6_nodes.append(set_fig_caption_p("Hình 6.1. Sơ đồ kiến trúc triển khai hệ thống (8 microservices)"))
    ch6_nodes.append(make_p(
        "Hệ thống được thiết kế theo mô hình Client – Server kết hợp kiến trúc Microservices. Phía Frontend sử dụng React 19, Vite 6 và Tailwind CSS 4, phục vụ qua Nginx trên cổng 5173 ở môi trường cục bộ; toàn bộ yêu cầu API đi qua API Gateway (cổng 8080) để định tuyến về 8 dịch vụ miền và tổng hợp dữ liệu báo cáo quản trị (/admin/reports), đồng thời chặn truy cập công khai tới /internal/*.",
        style="CinemaBody", first_line=567
    ))
    ch6_nodes.append(make_p(
        "Phía Backend tổ chức 8 dịch vụ FastAPI độc lập sở hữu cơ sở dữ liệu PostgreSQL 15 riêng gồm Identity (8084), Catalog (8085), Cinema (8086), Booking (8087), Payment (8088), Review (8083), AI (8082) và Notification (8081). Giao tiếp đồng bộ sử dụng HTTP REST nội bộ kèm khóa X-Service-Key; giao tiếp bất đồng bộ sử dụng RabbitMQ 4.1 phân tách hai virtual host (/cinema-public và /cinema-private) kết hợp Transactional Outbox và Inbox.",
        style="CinemaBody", first_line=567
    ))

    ch6_nodes.append(make_p("6.1.2. Nhất quán dữ liệu với Redis Lua và Transactional Outbox/Inbox", style="u3", bold=True, sz_half=26, before=120, after=60))
    ch6_nodes.append(make_p(
        "Cơ chế phối hợp giữ ghế tạm thời trên Redis và xử lý sự kiện thanh toán tin cậy giữa Payment Service, Booking Service và Notification Service được thể hiện trong Hình 6.2.",
        style="CinemaBody", first_line=567
    ))
    ch6_nodes.append(make_image_p(file_to_rid["outbox_inbox_8svc.png"], "outbox_inbox_8svc.png", max_w_cm=15.8))
    ch6_nodes.append(set_fig_caption_p("Hình 6.2. Sơ đồ luồng nhất quán dữ liệu với Redis Lua và Transactional Outbox/Inbox"))
    ch6_nodes.append(make_p(
        "Đối với thao tác giữ ghế, Booking Service sử dụng Lua script nguyên tử trên booking-redis với thời hạn sống 600 giây để giữ hoặc từ chối toàn bộ danh sách ghế được chọn. Khi thanh toán VNPay thành công, Payment Service xác minh chữ ký HMAC-SHA512, cập nhật bảng payments và ghi sự kiện PaymentCaptured.v1 vào outbox_events trong cùng một giao dịch.",
        style="CinemaBody", first_line=567
    ))
    ch6_nodes.append(make_p(
        "Tiến trình relay phát sự kiện lên RabbitMQ kèm publisher confirm; Booking Worker kiểm tra bảng inbox_events để loại bỏ thông điệp trùng lặp, cập nhật seat_status từ AVAILABLE sang BOOKED bằng khóa lạc quan (optimistic locking theo cột version), xác nhận đơn, cấp vé ISSUED một lần và gửi sự kiện yêu cầu email tới Notification Service. Các thông điệp lỗi vượt ngưỡng được chuyển về Dead Letter Queue (DLQ) để phục vụ đối soát.",
        style="CinemaBody", first_line=567
    ))

    ch6_nodes.append(make_p("6.1.3. Quy trình tích hợp và kiểm thử tự động (CI)", style="u3", bold=True, sz_half=26, before=120, after=60))
    ch6_nodes.append(make_p(
        "Quy trình tích hợp và kiểm thử tự động (CI) trên GitHub Actions được minh họa trong Hình 6.3.",
        style="CinemaBody", first_line=567
    ))
    ch6_nodes.append(make_image_p(file_to_rid["ci_pipeline_8svc.png"], "ci_pipeline_8svc.png", max_w_cm=15.8))
    ch6_nodes.append(set_fig_caption_p("Hình 6.3. Quy trình tích hợp và kiểm thử tự động (CI)"))
    ch6_nodes.append(make_p(
        "Pipeline CI cấu hình qua tệp microservices-foundation.yml gồm ba nhóm tác vụ độc lập trên máy ảo ubuntu-latest: (1) gateway chạy pytest gateway/tests; (2) frontend chạy npm test, npm run lint và npm run build; (3) regression khởi chạy compose.migration-tests.yml để kiểm thử hồi quy dịch vụ, xác minh hợp đồng/schema và smoke test review-inference-smoke.",
        style="CinemaBody", first_line=567
    ))
    ch6_nodes.append(make_p(
        "Trong lần chạy tự động ghi nhận ở báo cáo JUnit XML ngày 30/11/2026 (tệp tmp/microservices-tests.xml trên nền M10 trước khi hoàn tất chuyển tiếp #115–#120), bộ kiểm thử ghi nhận tổng cộng 638 ca kiểm thử theo thuộc tính tổng hợp testsuite (tương ứng 632 thẻ testcase trực tiếp), với 0 lỗi, 0 thất bại và 0 bỏ qua. Sau khi hoàn tất các thay đổi kiến trúc #115–#120 và #124, bộ kiểm thử hồi quy cần được chạy lại trực tiếp trên 8 dịch vụ để cập nhật kết quả cuối cùng.",
        style="CinemaBody", first_line=567
    ))

    # 6.2
    ch6_nodes.append(make_p("6.2. Môi trường triển khai", style="u2", bold=True, sz_half=28, before=120, after=80))
    ch6_nodes.append(make_p("6.2.1. Hạ tầng phần cứng", style="u3", bold=True, sz_half=26, before=80, after=60))
    ch6_nodes.append(make_p("• Máy trạm phát triển cục bộ: Hệ điều hành Microsoft Windows 11 Home Single Language, bộ xử lý AMD Ryzen AI 9 HX 370 w/ Radeon 890M, bộ nhớ RAM 31,1 GiB.", style="CinemaBody"))
    ch6_nodes.append(make_p("• Môi trường container chạy thử cục bộ: Docker Desktop Linux VM (cấp phát 24 bộ xử lý logic, 15,2 GiB RAM) vận hành qua Docker Compose.", style="CinemaBody"))
    ch6_nodes.append(make_p("6.2.2. Công cụ phát triển", style="u3", bold=True, sz_half=26, before=80, after=60))
    ch6_nodes.append(make_p("• IDE và quản lý mã nguồn: Visual Studio Code, Git, GitHub Actions.", style="CinemaBody"))
    ch6_nodes.append(make_p("• Cơ sở dữ liệu và hàng đợi thông điệp: PostgreSQL 15, Redis 7, RabbitMQ 4.1.", style="CinemaBody"))
    ch6_nodes.append(make_p("• Framework, thư viện và kiểm thử: FastAPI, SQLModel, Alembic, React 19, Vite 6, Tailwind CSS 4, Axios, Nginx, Pytest, Playwright.", style="CinemaBody"))
    ch6_nodes.append(make_p("• Đóng gói và dịch vụ tích hợp: Docker, Docker Compose, OpenAI Responses API, VNPay Sandbox, Mailpit.", style="CinemaBody"))

    # 6.3 UI & Features
    ch6_nodes.append(make_p("6.3. Giao diện và chức năng", style="u2", bold=True, sz_half=28, before=120, after=80))
    ch6_nodes.append(make_p(
        "Mục này trình bày các giao diện chính của hệ thống Cinema Booking tương ứng với nhóm chức năng khách hàng và nhóm quản trị vận hành rạp (từ Hình 6.4 đến Hình 6.23; lưu ý các ảnh chụp hiện sử dụng giao diện chủ đề mẫu trước khi đồng bộ lại nhãn tiêu đề đầu trang nếu cần).",
        style="CinemaBody", first_line=567
    ))

    ui_groups = [
        ("6.3.1. Giao diện module đăng nhập và đăng ký",
         "Giao diện cho phép người dùng đăng nhập hoặc đăng ký tài khoản mới qua API Gateway và Identity Service (Hình 6.4 và Hình 6.5).",
         [("bak", 634, "Hình 6.4. Giao diện module đăng nhập"),
          ("bak", 636, "Hình 6.5. Giao diện module đăng ký")]),
        ("6.3.2. Giao diện module đặt vé xem phim",
         "Luồng đặt vé trực tuyến gồm duyệt phim (Hình 6.6), chọn ghế giữ tạm 600 giây (Hình 6.7), tùy chọn bỏng/nước/combo (Hình 6.8), xác nhận đơn thanh toán VNPay (Hình 6.9) và trang kết quả cấp vé điện tử kèm mã QR (Hình 6.10).",
         [("bak", 640, "Hình 6.6. Giao diện module đặt vé xem phim (1) – Danh sách phim tại rạp"),
          ("bak", 642, "Hình 6.7. Giao diện module đặt vé xem phim (2) – Chọn ghế ngồi"),
          ("bak", 644, "Hình 6.8. Giao diện module đặt vé xem phim (3) – Chọn bỏng, nước và combo"),
          ("bak", 646, "Hình 6.9. Giao diện module đặt vé xem phim (4) – Xác nhận đơn và thanh toán qua VNPay"),
          ("file", "ui_6_10_payment_success.png", "Hình 6.10. Giao diện module đặt vé xem phim (5) – Kết quả thanh toán thành công và vé điện tử")]),
        ("6.3.3. Giao diện module quản lý phim, phòng chiếu, ghế ngồi và giá vé",
         "Không gian quản trị cho phép cập nhật danh mục phim (Hình 6.11), phòng chiếu và sơ đồ ghế ngồi (Hình 6.12) kèm đồng bộ kiểm tra xung đột với Booking Service.",
         [("bak", 652, "Hình 6.11. Giao diện module quản lý phim"),
          ("bak", 654, "Hình 6.12. Giao diện module quản lý phòng chiếu và ghế ngồi")]),
        ("6.3.4. Giao diện module quản lý suất chiếu",
         "Giao diện quản lý lịch chiếu cho phép lọc suất theo phim/phòng và tạo suất chiếu mới có kiểm tra trùng khung giờ (Hình 6.13 và Hình 6.14).",
         [("bak", 658, "Hình 6.13. Giao diện module quản lý suất chiếu (1)"),
          ("bak", 660, "Hình 6.14. Giao diện module quản lý suất chiếu (2)")]),
        ("6.3.5. Giao diện module quản lý nhân viên và phân quyền",
         "Quản trị viên quản lý danh sách nhân viên (Hình 6.15), khóa/mở tài khoản và gán quyền RBAC chi tiết theo từng vai trò (Hình 6.16).",
         [("file", "ui_6_15_employees_clean.png", "Hình 6.15. Giao diện module quản lý nhân viên (1)"),
          ("bak", 666, "Hình 6.16. Giao diện module quản lý nhân viên và phân quyền (2)")]),
        ("6.3.6. Giao diện module đánh giá phim và kiểm duyệt cảm xúc",
         "Khách hàng xem và gửi đánh giá kèm kết quả phân tích cảm xúc trên trang phim (Hình 6.17); quản trị viên và nhân viên quản lý theo dõi, kiểm duyệt bình luận trong khu vực quản trị (Hình 6.18).",
         [("bak", 670, "Hình 6.17. Giao diện module đánh giá phim (khu vực cảm nhận của khán giả)"),
          ("bak", 672, "Hình 6.18. Giao diện module kiểm duyệt đánh giá và cảm xúc")]),
        ("6.3.7. Giao diện module trợ lý AI (Chatbot)",
         "Khung hội thoại trợ lý AI hỗ trợ khách hàng hỏi đáp quy trình đặt vé từ tài liệu đã duyệt và tra cứu phim, suất chiếu, ghế trống kèm thao tác chuyển sang chọn ghế (Hình 6.19).",
         [("file", "ui_6_19_chatbot_active.png", "Hình 6.19. Giao diện module trợ lý AI (Chatbot)")]),
        ("6.3.8. Giao diện module thông tin cá nhân và lịch sử đặt vé",
         "Trang thông tin cá nhân cho phép khách hàng xem hồ sơ, theo dõi lịch sử đơn đặt vé (Hình 6.20); phần API cập nhật hồ sơ/đổi mật khẩu phía backend đang được hoàn thiện theo GitHub issue #124.",
         [("bak", 680, "Hình 6.20. Giao diện module thông tin cá nhân và lịch sử đặt vé")]),
        ("6.3.9. Giao diện module quản lý tài liệu RAG",
         "Trang quản trị tài liệu chatbot cho phép quản trị viên tải lên, kiểm tra truy xuất Knowledge Base và phê duyệt phiên bản tài liệu hợp lệ (Hình 6.21).",
         [("file", "ui_6_21_rag_documents.png", "Hình 6.21. Giao diện module quản lý tài liệu RAG")]),
        ("6.3.10. Giao diện module báo cáo thống kê và đối soát thanh toán",
         "Quản trị viên theo dõi báo cáo doanh thu, số vé bán, tỷ lệ sử dụng ghế và độ phủ cảm xúc theo bộ lọc thời gian kèm xuất CSV (Hình 6.22), đồng thời xử lý các hồ sơ đối soát giao dịch cần kiểm tra (Hình 6.23).",
         [("file", "ui_6_22_reports_loaded.png", "Hình 6.22. Giao diện module báo cáo thống kê"),
          ("file", "ui_6_23_reconciliation_loaded.png", "Hình 6.23. Giao diện module đối soát thanh toán")]),
    ]

    for g_title, g_intro, items in ui_groups:
        ch6_nodes.append(make_p(g_title, style="u3", bold=True, sz_half=26, before=100, after=60))
        ch6_nodes.append(make_p(g_intro, style="CinemaBody"))
        for kind, ref, cap in items:
            if kind == "bak":
                ch6_nodes.append(clone_img_p_from_bak(ref))
            else:
                ch6_nodes.append(make_image_p(file_to_rid[ref], ref, max_w_cm=15.5 if ref != "ui_6_19_chatbot_active.png" else 11.5))
            ch6_nodes.append(set_fig_caption_p(cap))

    # 6.4 Kiểm thử hệ thống
    ch6_nodes.append(make_p("6.4. Kiểm thử hệ thống", style="u2", bold=True, sz_half=28, before=140, after=80))
    ch6_nodes.append(make_p(
        "Bảng 6.1 tổng hợp các bộ kiểm thử tự động hiện có trong dự án. Các kết quả dưới đây là số liệu từ lần chạy tự động trước khi hoàn tất chuyển tiếp #115–#120 và cần sinh viên chạy lại để xác nhận sau khi hoàn thiện mã nguồn 8 microservices.",
        style="CinemaBody", first_line=567
    ))
    ch6_nodes.append(set_table_caption_p("Bảng 6.1. Tổng hợp kết quả kiểm thử tự động hiện có của hệ thống"))
    ch6_nodes.append(make_table(
        ["Hạng mục kiểm thử", "Lệnh / Môi trường chạy", "Kết quả ghi nhận", "Ghi chú phiên bản"],
        [
            ["API Gateway (gateway/tests)", "python -m pytest gateway/tests -q (CI Python 3.11)", "Kiểm tra định tuyến, chữ ký VNPay và chặn /internal/*", "Cập nhật route UC13 sau khi xong #124"],
            ["Frontend (apps/web)", "npm test && npm run lint && npm run build (Node.js 22)", "Kiểm tra đơn vị, quy chuẩn mã nguồn và đóng gói Vite", "Chạy trong workflow CI"],
            ["Hồi quy microservices (tmp/microservices-tests.xml)", "docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests", "638 tests (632 testcases trực tiếp), 0 lỗi, 0 thất bại (30/11/2026)", "Chạy trên nền M10; cần chạy lại sau khi xong #115–#120"],
            ["Kiểm thử đồng thời giữ ghế, IPN lặp & UAT theo Use Case", "[MISSING: Lệnh, ngày chạy và kết quả kiểm thử đồng thời sau khi hoàn tất Redis Lua hold (#115)]", "[MISSING: Bảng kịch bản kiểm thử ánh xạ UC01–UC16]", "Bổ sung trước khi bảo vệ"],
        ],
        [2200, 2800, 2300, 2000],
    ))

    # 6.5 Kết chương
    ch6_nodes.append(make_p("6.5. Kết chương", style="u2", bold=True, sz_half=28, before=140, after=80))
    ch6_nodes.append(make_p(
        "Chương 6 đã trình bày kiến trúc cài đặt 8 microservices, cơ chế giữ ghế bằng Redis Lua kết hợp khóa lạc quan trên seat_status và Transactional Outbox/Inbox, quy trình CI trên GitHub Actions, môi trường chạy thử Docker Compose, các giao diện chức năng và hiện trạng bộ kiểm thử tự động. Trên cơ sở này, đồ án sẽ tiếp tục hoàn thiện các chương thực nghiệm AI (Chương 3, Chương 4), cấu trúc mã nguồn (Chương 5) và Kết luận ở giai đoạn tiếp theo.",
        style="CinemaBody", first_line=567
    ))

    # Reference section stub
    pb_ref = etree.Element(f"{W}p")
    r_ref = etree.SubElement(pb_ref, f"{W}r")
    etree.SubElement(r_ref, f"{W}br", **{f"{W}type": "page"})
    ch6_nodes.append(pb_ref)
    ch6_nodes.append(make_p("TÀI LIỆU THAM KHẢO", style="u1", bold=True, sz_half=32, align="center", before=120, after=140))
    ch6_nodes.append(make_p(
        "[MISSING: Sinh viên bổ sung danh mục tài liệu tham khảo chuẩn IEEE [1], [2]... tương ứng với các nguồn đã trực tiếp đọc và trích dẫn trong Lời mở đầu, Chương 1 và các chương tiếp theo.]",
        style="CinemaBody", italic=True
    ))

    for idx in range(i_sect - 1, i_chx_new - 1, -1):
        body.remove(body[idx])
    for offset, node in enumerate(ch6_nodes):
        body.insert(i_chx_new + offset, node)

    # Write updated docx back
    files["word/document.xml"] = etree.tostring(doc_root, xml_declaration=True, encoding="UTF-8", standalone="yes")
    files["word/_rels/document.xml.rels"] = etree.tostring(rels_root, xml_declaration=True, encoding="UTF-8", standalone="yes")
    files["word/styles.xml"] = etree.tostring(styles_root, xml_declaration=True, encoding="UTF-8", standalone="yes")
    files["word/settings.xml"] = etree.tostring(settings_root, xml_declaration=True, encoding="UTF-8", standalone="yes")
    files["[Content_Types].xml"] = etree.tostring(ct_root, xml_declaration=True, encoding="UTF-8", standalone="yes")

    with zipfile.ZipFile(DST_DOCX, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for name, data in files.items():
            zout.writestr(name, data)

    print("Successfully updated:", DST_DOCX)


if __name__ == "__main__":
    main()
