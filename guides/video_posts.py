"""Video guide posts — one Python data structure per post.

Why a data module instead of a ``guides.Post`` row: the rich layout a video
post needs (player, chapters, step cards, FAQs, transcript, JSON-LD) cannot
live in the model's plain-text ``content`` field, and a database row is not
version-controlled — it would have to be re-created by hand on every
environment. Everything a video post is therefore lives here, so a new post
ships in a commit and future posts are added by copying one block.

HOW TO ADD ANOTHER VIDEO POST
  1. Copy ``_CREATE_INVOICE_POST`` (whole block), give it a unique ``slug``,
     a new ``drive_file_id`` (or ``self_src``) and your own copy/text.
  2. Append the new constant to ``VIDEO_POSTS`` at the bottom of the file.
  3. Add its thumbnail to ``static/img/guides/`` (see guides/README.md).
  That is all: the list page, the URL ``/guides/<slug>/``, the sitemap and the
  structured data are derived from this module (guides/views.py,
  seo/sitemaps.py, seo/structured_data.py).

FIELD NAMING: menu paths and form labels below are the real ones from the app
(``base.html`` sidebar, ``customers/forms.py``, ``products/forms.py``,
``invoices/create.html`` + ``invoices/detail.html``) so the article matches the
product the video shows.

SWITCHING THE PLAYER BETWEEN GOOGLE DRIVE AND A SELF-HOSTED MP4
  See ``VIDEO_SOURCE`` below and guides/README.md (upload path, ffmpeg
  re-encode command and the Nginx headers the mp4 needs).
"""

from dataclasses import dataclass, field
from datetime import datetime

from django.conf import settings
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone

# --------------------------------------------------------------------------
# The single switch for every video player on the site:
#   "drive" -> Google Drive /preview iframe (default, nothing to upload)
#   "self"  -> native <video> playing SELF_SRC below
# --------------------------------------------------------------------------
VIDEO_SOURCE = "drive"

# Where the re-encoded mp4 goes once you self-host (MEDIA_URL relative).
# Keep the file name: guides/README.md documents the ffmpeg command for it.
SELF_SRC = "/media/videos/invoxa-guide.mp4"

# WhatsApp contact used by the CTA band on video guide pages. Raw message:
#   "Hello, I need help with Invoxa"
# %20 for spaces, as required by wa.me.
VIDEO_GUIDE_WHATSAPP_HREF = (
    "https://wa.me/923253260029?text=Hello%2C%20I%20need%20help%20with%20Invoxa"
)


@dataclass(frozen=True)
class Chapter:
    """A 'What you'll learn' row that doubles as a video chapter link.

    ``time`` and ``anchor`` are the placeholders to edit: ``time`` is the label
    shown (and the seek position when VIDEO_SOURCE == "self"), ``anchor`` is the
    article section the link scrolls to when the source is "drive".
    """

    time: str
    label: str
    anchor: str

    @property
    def seconds(self):
        minutes, _, seconds = self.time.partition(":")
        try:
            return int(minutes) * 60 + int(seconds)
        except ValueError:
            return 0


@dataclass(frozen=True)
class Step:
    """One numbered step card, mirrored 1:1 in the HowTo JSON-LD."""

    anchor: str
    number: int
    heading: str
    paragraphs: tuple
    fields: tuple = ()
    note: str = ""

    @property
    def plain_text(self):
        """Single paragraph for structured data (search engines read this)."""
        return " ".join(self.paragraphs).strip()


@dataclass(frozen=True)
class Faq:
    question: str
    answer: str


@dataclass(frozen=True)
class Note:
    """A "before you start" line that may carry one internal link.

    ``link_href`` is a plain path (or full URL) rather than a URL name so this
    module never needs a reverse() call; keep it in sync with config/urls.py.
    """

    text: str
    link_label: str = ""
    link_href: str = ""


@dataclass(frozen=True)
class VideoPost:
    slug: str
    title: str
    accent_phrase: str
    badge: str
    title_tag: str
    meta_description: str
    intro: tuple
    before_you_start: tuple
    what_you_learn: tuple
    steps: tuple
    tips: tuple
    faqs: tuple
    transcript: tuple
    author: str
    read_time: str
    published_at: datetime
    duration_iso: str
    duration_label: str
    drive_file_id: str
    self_src: str
    thumbnail: str
    og_image: str
    alt_text: str
    crumb_label: str = ""
    image_width: int = 1280
    image_height: int = 720
    is_published: bool = True
    related_slugs: tuple = field(default_factory=tuple)

    # ---- attributes the existing guides list/sitemap loop already expects ----
    def get_absolute_url(self):
        return reverse("guides:detail", kwargs={"slug": self.slug})

    # ---- H1 rendering ----
    # The heading is printed as <before><accent><after> so exactly one phrase
    # carries the brand gradient while the H1 text stays the single ``title``
    # used by cards, structured data and Open Graph.
    @property
    def h1_before(self):
        return self.title.split(self.accent_phrase)[0]

    @property
    def h1_after(self):
        if self.accent_phrase not in self.title:
            return ""
        return self.title.split(self.accent_phrase, 1)[1]

    @property
    def is_video(self):
        """Used by templates/guides/list.html to badge a card as a video."""
        return True

    @property
    def crumb(self):
        """Short label for the breadcrumb trail; the full title is too long."""
        return self.crumb_label or self.title

    # ---- player / structured-data helpers ----
    @property
    def embed_url(self):
        return f"https://drive.google.com/file/d/{self.drive_file_id}/preview"

    @property
    def drive_view_url(self):
        return f"https://drive.google.com/file/d/{self.drive_file_id}/view?usp=sharing"

    @property
    def poster_url(self):
        """Relative static path (manifest-safe, same resolution as {% static %})."""
        return static(self.thumbnail)

    @property
    def absolute_url(self):
        return settings.SITE_URL + self.get_absolute_url()

    @property
    def absolute_thumbnail_url(self):
        return settings.SITE_URL + static(self.thumbnail)

    @property
    def absolute_og_image_url(self):
        return settings.SITE_URL + static(self.og_image)

    @property
    def upload_date(self):
        """ISO-8601 date for VideoObject.uploadDate / Article.datePublished."""
        return timezone.localtime(self.published_at).date().isoformat()

    def player_context(self):
        """Everything templates/partials/video_player.html needs, in one place,
        so the partial never has to know about Drive ids or settings."""
        return {
            "source": VIDEO_SOURCE,
            "title": self.title,
            "duration_label": self.duration_label,
            "poster_url": self.poster_url,
            "alt_text": self.alt_text,
            "image_width": self.image_width,
            "image_height": self.image_height,
            "embed_url": self.embed_url,
            "drive_view_url": self.drive_view_url,
            "self_src": self.self_src,
        }


_CREATE_INVOICE_POST = VideoPost(
    slug="how-to-create-invoice-add-customers-products",
    title=(
        "How to Create an Invoice, Add Customers and Add Products in Invoxa "
        "(FBR Invoicing Video Guide)"
    ),
    # Must be an exact substring of ``title``: it is the phrase that gets the
    # brand gradient inside the H1.
    accent_phrase="Invoice, Add Customers and Add Products",
    badge="Video Guide",
    title_tag="How to Make FBR Invoices in Invoxa | Video Guide",
    meta_description=(
        "Watch how to create an FBR invoice, add customers and add products in "
        "Invoxa. Step-by-step video guide for Pakistani businesses."
    ),
    intro=(
        "This video shows how to create your first FBR-ready sales invoice in "
        "Invoxa. You'll learn how to add customers (buyers), add products, and "
        "create and submit an invoice in a few minutes. Everything is shown on "
        "screen — from Master Data to Validate with FBR and Submit to FBR — so "
        "you can follow along in your own account instead of reading a manual.",
    ),
    before_you_start=(
        Note(
            text="You need an active Invoxa account with a connected business.",
            link_label="See how to get an Invoxa account",
            link_href="/get-started/",
        ),
        Note(
            text=(
                "Have your business details handy: your NTN or CNIC, STRN, "
                "province and address, because FBR asks for them on every "
                "sales invoice."
            )
        ),
        Note(
            text=(
                "It also helps to keep a list of what you sell, with the HS "
                "code and unit of measure (UoM) for each item."
            )
        ),
    ),
    what_you_learn=(
        # PLACEHOLDER timestamps — edit here (and in `transcript` below) once you
        # have checked the real cut points. They keep the same order as the
        # transcript so the two can never disagree. With VIDEO_SOURCE = "self" a
        # click seeks to `time`; with "drive" it scrolls to the article section.
        Chapter(time="02:15", label="Add customers (buyers)", anchor="#add-customers"),
        Chapter(time="04:30", label="Add products and HS codes", anchor="#add-products"),
        Chapter(time="06:00", label="Create and submit an invoice", anchor="#create-invoice"),
    ),
    steps=(
        Step(
            anchor="add-customers",
            number=1,
            heading="Add customers (buyers) you sell to",
            paragraphs=(
                "Open Master Data > Customers and choose Add. A customer is "
                "saved once and reused on every invoice, so you never type the "
                "same buyer again.",
                "Invoxa keeps the buyer data exactly the way FBR needs it. "
                "Registered buyers must have an NTN; for retail or unregistered "
                "buyers you choose Unregistered and the NTN field becomes "
                "optional.",
            ),
            fields=(
                "Business Name",
                "NTN / CNIC",
                "Registration Type (Registered or Unregistered)",
                "STRN",
                "Province",
                "Address",
                "Contact Person and Email",
            ),
            note=(
                "Tip: double-check the NTN or CNIC before you save — it travels "
                "onto every invoice for that buyer."
            ),
        ),
        Step(
            anchor="add-products",
            number=2,
            heading="Add products with HS code and UoM",
            paragraphs=(
                "Open Master Data > Products and choose Add. Each product is "
                "reusable too, and this is where the FBR-facing tax data lives, "
                "so it is worth getting right once.",
                "Enter the item code and name, then the HS code and unit of "
                "measure (UoM) for the item. Invoxa offers the FBR HS code and "
                "UoM values while you type, so pick from the list instead of "
                "guessing. Set your sale price (and purchase price if you track "
                "it) and the item is ready for invoices.",
            ),
            fields=(
                "Item Code and Item Name",
                "Item Type",
                "HS Code",
                "UoM (unit of measure)",
                "Sale Price and Purchase Price",
            ),
            note=(
                "Tip: if a line is tax exempt, choose the exempt option rather "
                "than typing 0 — FBR expects the marker, not a zero rate."
            ),
        ),
        Step(
            anchor="create-invoice",
            number=3,
            heading="Create an invoice and submit it to FBR",
            paragraphs=(
                "Go to Invoices > Create Invoice. In Invoice Details pick the "
                "invoice date, the invoice type (Sale invoice, Debit note or "
                "Credit note) and then select the customer you saved — the buyer "
                "name, NTN, province and address fill in automatically.",
                "In Item Details add one line per product: quantity, unit price "
                "and the applicable sales tax rate or sale type. The Items table "
                "shows the subtotal, tax and grand total as you go, and Preview "
                "invoice shows the document your buyer will receive.",
                "Save as draft if anything is unsure. Then run Validate with FBR "
                "— Invoxa checks the payload against FBR rules — and Submit to "
                "FBR. When FBR accepts it, the invoice gets an FBR invoice "
                "number and you can Download PDF from Invoice History or "
                "Submitted Invoices.",
            ),
            fields=(
                "Invoice Details: date, invoice type, customer",
                "Item Details: product, quantity, unit price, tax rate",
                "Items table: subtotal, sales tax, grand total",
                "Save as draft, Validate with FBR, Submit to FBR",
                "Download PDF once FBR accepts the invoice",
            ),
        ),
    ),
    tips=(
        "Check the buyer's NTN or CNIC and each HS code before you submit — they "
        "are the two fields FBR rejects most often.",
        "Use Save as draft when you are unsure: a draft is editable and nothing "
        "goes to FBR until you submit it.",
        "Submit close to the time of sale. FBR time-stamps the invoice when it "
        "accepts it, not when you typed it.",
    ),
    faqs=(
        Faq(
            question="Do I need technical knowledge to use Invoxa?",
            answer=(
                "No. If you can fill a form, you can create an FBR invoice. "
                "Invoxa handles the FBR formatting, signing and confirmation "
                "behind the scenes, and tells you in plain words what to fix if "
                "something is rejected."
            ),
        ),
        Faq(
            question="How do I add a customer (buyer) in Invoxa?",
            answer=(
                "Open Master Data > Customers and choose Add. Fill the business "
                "name, NTN or CNIC, registration type, province and address, "
                "then save. The customer is reusable, so on later invoices you "
                "just pick the name and the buyer details fill in themselves."
            ),
        ),
        Faq(
            question="How do I add products and HS codes?",
            answer=(
                "Open Master Data > Products and choose Add. Enter the item code, "
                "name, HS code, unit of measure and price. Invoxa suggests the "
                "FBR HS code and UoM values as you type, so you select the right "
                "one instead of looking it up."
            ),
        ),
        Faq(
            question="How long does it take to create and submit an invoice to FBR?",
            answer=(
                "A familiar invoice takes a minute or two: pick the customer, add "
                "your lines, validate and submit. Submission itself is a call to "
                "FBR and the accepted invoice number normally comes back within "
                "seconds."
            ),
        ),
        Faq(
            question="Can I save an invoice as a draft before submitting?",
            answer=(
                "Yes. Use Save as draft and the invoice stays in Drafts, fully "
                "editable, and nothing is sent to FBR. Validate with FBR first if "
                "you want to be sure the numbers and codes are correct before you "
                "submit."
            ),
        ),
        Faq(
            question="How do I get an Invoxa account?",
            answer=(
                "Message us on WhatsApp with your NTN or CNIC, your FBR (IRIS) "
                "password and the contact person who will receive the OTP. We "
                "create your account, usually within 24 hours and never more than "
                "a day or two. The full process is on the get started page."
            ),
        ),
    ),
    transcript=(
        "00:00 — Introduction: what an FBR-ready sales invoice needs in Pakistan, "
        "and where customers, products and invoices live in the Invoxa workspace.",
        "02:15 — Adding customers: Master Data > Customers, then Business Name, "
        "NTN / CNIC, Registration Type (Registered or Unregistered), STRN, "
        "Province and Address. Saved once, reused on every invoice.",
        "04:30 — Adding products: Master Data > Products, with Item Code, Item "
        "Name, HS Code, UoM and Sale Price, choosing the FBR HS code and UoM "
        "values Invoxa suggests.",
        "06:00 — Creating the invoice: Invoices > Create Invoice, Invoice Details "
        "(date, invoice type, customer), Item Details (quantity, unit price, tax "
        "rate or sale type) and the Items table totals.",
        "07:00 — Validating and submitting: Save as draft, Validate with FBR, "
        "Submit to FBR, then read the FBR invoice number and Download PDF.",
        "Throughout: the two checks that prevent most rejections — the buyer's "
        "NTN or CNIC, and the correct HS code and UoM on every line.",
    ),
    author="Invoxa Team",
    read_time="5-8 min read",
    # Edit this one date to change the visible "Updated" date, the sitemap
    # lastmod and every structured-data date at the same time.
    published_at=timezone.make_aware(datetime(2026, 10, 26, 9, 0)),
    # Length of the uploaded video (15:42). Edit both together: duration_iso is
    # what VideoObject.totalTime / HowTo.totalTime publish, duration_label is the
    # chip on the player facade.
    duration_iso="PT15M42S",
    duration_label="15:42",
    drive_file_id="1sJZZ7zB2gxdTIpQsf68VNDcBxNBsUh0w",
    self_src=SELF_SRC,
    thumbnail="img/guides/invoxa-create-invoice-add-customers-products-thumbnail.webp",
    og_image="img/guides/invoxa-create-invoice-add-customers-products-og.webp",
    alt_text=(
        "Video thumbnail: Invoxa invoice screen with the heading Make Invoices, "
        "Add Customers and Products, marked as an FBR invoicing video guide"
    ),
    crumb_label="Create an invoice, add customers and products",
)

# All video posts; order does not matter, the list page sorts by date.
VIDEO_POSTS = (
    _CREATE_INVOICE_POST,
)

_BY_SLUG = {post.slug: post for post in VIDEO_POSTS}


def get_video_post(slug):
    """Published video post by slug, or None (so normal guides keep working)."""
    post = _BY_SLUG.get(slug)
    if post is None or not post.is_published:
        return None
    if timezone.localtime(post.published_at) > timezone.localtime():
        return None  # future-dated stays invisible, like a drafts Post
    return post


def published_video_posts():
    now = timezone.localtime()
    return [
        post
        for post in VIDEO_POSTS
        if post.is_published and timezone.localtime(post.published_at) <= now
    ]
