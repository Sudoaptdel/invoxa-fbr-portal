"""Shared building blocks for every invoice PDF template.

Colors, number/text helpers, the QR flowable, the bottom-anchoring spacer and
the ONE footer component used by both templates live here so template files
(Invoice Settings > Template 1 / Template 2) stay pure layout. Import-safe:
this module must never import the template modules (no cycles).
"""

import io
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import qrcode
from qrcode.exceptions import DataOverflowError

from companies.models import WorkstationName
from django.conf import settings
from django.utils.html import escape
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import (
    Flowable,
    HRFlowable,
    Image,
    Paragraph,
    Spacer,
)
from reportlab.platypus.flowables import _listWrapOn

from .models import POST_FEE_AMOUNT, POST_FEE_LABEL, Invoice

# Professional invoice palette: black, grey, and white only.
GREY_HEADER = colors.HexColor("#B0B0B0")  # Grey background for section headers
GREY_LIGHT = colors.HexColor("#F0F0F0")  # Light grey for table header background
GREY_LINE = colors.HexColor("#CCCCCC")  # Light grey for divider lines
BLACK = colors.HexColor("#000000")
WHITE = colors.HexColor("#FFFFFF")
DARK_GREY = colors.HexColor("#333333")  # Dark grey for secondary text

FBR_LOGO_PATH = settings.BASE_DIR / "static" / "img" / "fbr_digital_invoicing_logo.png"
QR_SIZE = 25 * mm  # FBR DI print spec: version 2.0 (25x25) at 1.0 x 1.0 inch.

# White space opened above the bottom-anchored FBR block: the gap grows to
# MAX_BOTTOM_GAP on a short invoice and shrinks towards MIN_BOTTOM_GAP as the
# line-items table fills the page.
MAX_BOTTOM_GAP = 100 * mm
MIN_BOTTOM_GAP = 4 * mm


def _esc(text):
    return escape(str(text or "")).replace("\n", "<br/>")


def _dec(value):
    return value if isinstance(value, Decimal) else Decimal(str(value or 0))


def _num(value, places=2):
    """Shared PDF number format: exactly `places` decimals (default 2),
    ROUND_HALF_UP, thousands separators. Display only: the stored value is
    never rounded or touched. Pure Decimal quantize — never a float."""
    exponent = Decimal(1).scaleb(-places)
    quantized = _dec(value).quantize(exponent, rounding=ROUND_HALF_UP)
    return f"{quantized:,.{places}f}"


def _money(value):
    return f"PKR {_num(value)}"


def _amount(value):
    """Print a stored amount or quantity at exactly two decimals (rounded
    HALF UP, grouped). The six-decimal precision lives in the database, the
    invoice screens and the FBR wire; the printout stays compact so columns
    don't wrap. The exact kg figure for man lines remains visible in the
    muted UoM note, which formats separately."""
    return _num(value)


def format_strn(strn):
    """Display-only STRN formatting: 3277123412301 -> 32-77-1234-123-01.

    The stored value and the value sent to FBR are never changed; this only
    affects what the PDF prints. Values that do not contain exactly 13
    digits after stripping spaces/hyphens are returned exactly as given.
    """
    if strn is None:
        return ""
    original = str(strn)
    cleaned = original.replace(" ", "").replace("-", "")
    if len(cleaned) != 13 or not cleaned.isdigit():
        return original
    return (
        f"{cleaned[0:2]}-{cleaned[2:4]}-{cleaned[4:8]}-"
        f"{cleaned[8:11]}-{cleaned[11:13]}"
    )


def _display_uom(uom, quantity):
    """Print-friendly UoM: the verbose FBR multi-unit value collapses to
    piece/pieces; everything else prints exactly as entered."""
    collapsed = "".join(ch for ch in str(uom or "").lower() if ch.isalnum())
    if collapsed == "numberspiecesunits":
        return "piece" if _dec(quantity) == 1 else "pieces"
    return str(uom or "")


def _compact_kg(value):
    """Note-only number format: grouped thousands, trailing zeros stripped,
    up to 4 decimals ("40.000000" -> "40", "37.324" -> "37.324",
    "29504.622" -> "29,504.622"). Rounded HALF UP to match the kg value
    actually sent to FBR. Pure Decimal string handling — never a float."""
    quantized = _dec(value).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    text = f"{quantized:,f}".rstrip("0")
    return text.rstrip(".") if "." in text else text


def _man_conversion_note(item):
    """Muted note under a man line's "kg": just the kg equivalent, e.g.
    "40 kg". Kept separate from the flowable so it can be asserted directly."""
    return f"{_compact_kg(item.quantity_in_kg)} kg"


def _man_uom_cell(item, note_style, cell_style):
    """UoM cell for a converted (man) line: plain "kg" with a small muted
    "<qty> kg" note under it. Returned as a list of Paragraphs so ReportLab
    grows the row height naturally and keeps the row on the page-break
    behaviour of every other line. Non-man lines never call this and render
    exactly as before."""
    return [
        Paragraph("kg", cell_style),
        Paragraph(_esc(_man_conversion_note(item)), note_style),
    ]


def _created_by_name(invoice, company):
    """Admin-assigned friendly name of the PC that created this invoice,
    looked up by (company, agent-reported local IP).

    Returns "" — so the PDF prints no "Created by" line at all — when the
    invoice has no source IP, the IP was never listed, or the name is
    still blank. The raw IP is never printed. Display-only; a lookup
    problem can never crash the PDF.
    """
    source_ip = str(getattr(invoice, "agent_local_ip", "") or "").strip()
    if not source_ip:
        return ""
    try:
        row = WorkstationName.objects.filter(
            company=company, source_ip=source_ip
        ).first()
    except Exception:
        return ""
    return (row.display_name or "").strip() if row else ""


def _post_fee_amount(invoice, company):
    """Post Fee printed in the totals block (Decimal("0.00") = no fee row).

    Once an invoice is ACCEPTED the frozen `post_fee_amount` wins, so later
    checkbox changes never alter a reprint — and invoices accepted before the
    feature existed (null) render no fee. Not-yet-submitted invoices (drafts)
    follow the company's current "Include Post Fee" option. PDF-only: stored
    totals and the FBR payload never include the fee.
    """
    if invoice.status == Invoice.Status.ACCEPTED:
        return _dec(invoice.post_fee_amount)
    if getattr(company, "include_post_fee", False):
        return POST_FEE_AMOUNT
    return Decimal("0.00")


def fbr_number_for_print(invoice):
    """The FBR invoice number as printed (legacy "-1" suffix stripped)."""
    fbr_no = str(getattr(invoice, "fbr_invoice_number", "") or "").strip()
    if fbr_no.endswith("-1"):
        fbr_no = fbr_no[:-2]
    return fbr_no


class QRCodeFlowable(Flowable):
    """Vector QR code drawn at the exact FBR-prescribed print size."""

    def __init__(self, data, size=QR_SIZE):
        super().__init__()
        self.size = size
        qr = qrcode.QRCode(
            version=2,  # FBR: version 2.0 -> 25x25 module grid.
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=1,
            border=2,  # quiet zone around the code.
        )
        qr.add_data(data)
        try:
            qr.make(fit=False)
        except DataOverflowError:
            # Never crash the PDF over a long number; grow the grid instead.
            qr = qrcode.QRCode(
                error_correction=qrcode.constants.ERROR_CORRECT_M,
                box_size=1,
                border=2,
            )
            qr.add_data(data)
            qr.make(fit=True)
        self.matrix = qr.get_matrix()

    def wrap(self, avail_width, avail_height):
        return self.size, self.size

    def draw(self):
        canvas = self.canv
        count = len(self.matrix)
        module = self.size / float(count)
        canvas.saveState()
        canvas.setFillColor(colors.white)
        canvas.rect(0, 0, self.size, self.size, stroke=0, fill=1)
        canvas.setFillColor(colors.black)
        for y, row in enumerate(self.matrix):
            for x, dark in enumerate(row):
                if dark:
                    canvas.rect(
                        x * module,
                        self.size - (y + 1) * module,
                        module,
                        module,
                        stroke=0,
                        fill=1,
                    )
        canvas.restoreState()


class _BottomSpacer(Flowable):
    """Flexible gap that anchors the FBR block and footer to the page bottom.

    ``tail`` holds the flowables that follow this spacer. Their combined height
    is measured at layout time with the same helper ReportLab's own
    KeepTogether uses, so the reservation matches what the tail really occupies.
    The spacer then takes whatever vertical space is left above the tail, capped
    at ``max_height`` so a short invoice keeps its intended white space and
    never allowed to squeeze the tail closer than ``min_height``.

    When the tail cannot fit at all, the spacer deliberately reports a height
    that is too large. ReportLab then moves the spacer *and* the tail to the
    next page as a unit, so a long invoice still ends with the FBR block and
    footer anchored to the bottom of its last page instead of stranding the
    footer on a page of its own.
    """

    def __init__(self, tail, max_height=MAX_BOTTOM_GAP, min_height=MIN_BOTTOM_GAP):
        super().__init__()
        self.tail = tail
        self.max_height = max_height
        self.min_height = min_height

    def wrap(self, avail_width, avail_height):
        _, needed = _listWrapOn(self.tail, avail_width, self.canv)
        spare = avail_height - needed - 1  # 1pt of slack for rounding.
        if spare < self.min_height:
            self.height = avail_height + 1  # too tight: force a page break.
        else:
            self.height = min(self.max_height, spare)
        return 0, self.height

    def draw(self):
        pass


def _fbr_logo(height=25 * mm):
    reader = ImageReader(str(FBR_LOGO_PATH))
    width, logo_height = reader.getSize()
    return Image(str(FBR_LOGO_PATH), width=height * width / logo_height, height=height)


def _company_logo_flowable(company, max_size=50):
    """Company logo as an Image flowable, or None when unusable.

    Never raises: a missing, unreadable, or corrupt logo file is treated
    exactly like a company with no logo, so a logo problem can never crash
    PDF generation. The image is fitted inside a max_size x max_size point
    box (50pt ~= 50px at 72 dpi) with its aspect ratio preserved — it is
    never stretched or cropped.
    """
    logo = getattr(company, "logo", None)
    if not logo:
        return None
    try:
        path = str(logo.path)
        width, height = ImageReader(path).getSize()
        if width <= 0 or height <= 0:
            return None
        scale = min(max_size / width, max_size / height, 1.0)
        # lazy=0 forces the image file to be read now so any corruption is
        # caught here instead of during document rendering.
        return Image(
            path,
            width=width * scale,
            height=height * scale,
            kind="direct",
            lazy=0,
        )
    except Exception:
        return None


def build_footer_flowables(show):
    """The ONE footer component shared by every invoice template.

    Same divider, system-generated disclaimer and Invoxa contact line the
    portal has always printed. The disclaimer is toggleable through the field
    registry (`footer_note`) and simply not emitted when off, so the remaining
    elements move up with no gap; the contact line (`footer_contact`) is a
    locked registry field and therefore always prints.
    """
    styles = getSampleStyleSheet()
    footer_style = ParagraphStyle(
        "footer",
        parent=styles["Normal"],
        fontSize=7,
        leading=10,
        textColor=DARK_GREY,
        alignment=1,  # center
    )
    footer_contact = ParagraphStyle(
        "footer_contact",
        parent=styles["Normal"],
        fontSize=8,
        leading=10,
        textColor=BLACK,
        fontName="Helvetica-Bold",
        alignment=1,  # center
    )

    flowables = [
        HRFlowable(width="100%", thickness=0.5, color=GREY_LINE, spaceAfter=3)
    ]
    if show.get("footer_note", True):
        flowables.append(
            Paragraph(
                "This is a system-generated document produced electronically; no manual "
                "signature or stamp is required for it to be valid.",
                footer_style,
            )
        )
    if show.get("footer_contact", True):
        if show.get("footer_note", True):
            flowables.append(Spacer(1, 2 * mm))
        flowables.append(
            Paragraph(
                f"Invoxa | {escape(settings.INVOXA_CONTACT_EMAIL)} | {escape(settings.INVOXA_WEBSITE)}",
                footer_contact,
            )
        )
    return flowables
