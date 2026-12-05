"""Render tools/thumbnails/video-guide-poster.html into the guide's artwork.

    python tools/render_guide_poster.py

Headless Chrome screenshots the design page at the two sizes the site needs and
Pillow writes an optimised WebP (served) plus a PNG fallback into
static/img/guides/:

  invoxa-create-invoice-add-customers-products-thumbnail.{webp,png}  1280x720
      -> player poster, og:video thumbnail, VideoObject.thumbnailUrl
  invoxa-create-invoice-add-customers-products-og.{webp,png}         1200x630
      -> og:image / twitter:image (the shape Facebook and X preview)

No third-party Python packages beyond Pillow, which the project already
requires for image fields. If you later have the real mp4, you can replace the
rendered poster with an extracted frame instead:
  ffmpeg -ss 00:00:42 -i invoxa-guide.mp4 -frames:v 1 poster.png
"""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
DESIGN = ROOT / "tools" / "thumbnails" / "video-guide-poster.html"
OUT_DIR = ROOT / "static" / "img" / "guides"

BROWSER_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

# (output stem, width, height, extra hash fragment for the design page)
# The poster gets #noplay: the page draws its own play button over the poster,
# so a baked-in circle would duplicate it. The OG card keeps the circle.
TARGETS = [
    ("invoxa-create-invoice-add-customers-products-thumbnail", 1280, 720, "#noplay"),
    ("invoxa-create-invoice-add-customers-products-og", 1200, 630, ""),
]


def find_browser():
    for candidate in BROWSER_CANDIDATES:
        executable = Path(candidate)
        if executable.exists():
            return executable
    raise SystemExit(
        "Chrome/Edge not found. Install Chrome, or point BROWSER_CANDIDATES in "
        "this script at any Chromium build that supports --headless --screenshot."
    )


def shoot(browser, width, height, destination, page_hash=""):
    """Screenshot the design page at exactly width x height into destination."""
    with tempfile.TemporaryDirectory(prefix="invoxa-poster-") as profile:
        command = [
            str(browser),
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--no-sandbox",
            "--no-first-run",
            "--default-background-color=FFFFFFFF",
            "--force-device-scale-factor=1",
            # Give webfonts + the logo image time to paint before capturing.
            "--virtual-time-budget=8000",
            f"--user-data-dir={profile}",
            f"--window-size={width},{height}",
            f"--screenshot={destination}",
            DESIGN.as_uri() + page_hash,
        ]
        result = subprocess.run(command, capture_output=True, text=True)
        if not Path(destination).exists():
            sys.exit(
                f"Screenshot failed for {width}x{height}:\n"
                f"{result.stdout}\n{result.stderr}"
            )
    return destination


def optimise(png_path, stem, width, height):
    image = Image.open(png_path).convert("RGB")
    if image.size != (width, height):
        image = image.resize((width, height), Image.LANCZOS)

    webp_path = OUT_DIR / f"{stem}.webp"
    png_out = OUT_DIR / f"{stem}.png"
    # method=6 + near-lossless quality 82: crisp text, still well under 200 KB
    # for a 1280x720 graphic, which matters because this image is the LCP.
    image.save(webp_path, "WEBP", quality=82, method=6)
    image.save(png_out, "PNG", optimize=True)
    return webp_path, png_out


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    browser = find_browser()
    print(f"Using {browser.name}")

    for stem, width, height, page_hash in TARGETS:
        with tempfile.TemporaryDirectory(prefix="invoxa-shot-") as scratch:
            raw = Path(scratch) / f"{stem}.png"
            shoot(browser, width, height, str(raw), page_hash)
            webp_path, png_path = optimise(raw, stem, width, height)
            print(
                f"  {width}x{height} -> {webp_path.name} "
                f"({webp_path.stat().st_size // 1024} KB), "
                f"{png_path.name} ({png_path.stat().st_size // 1024} KB)"
            )

    if shutil.which("magick"):  # pragma: no cover - optional extra pass
        print("ImageMagick is available if you want a smaller PNG fallback.")


if __name__ == "__main__":
    main()
