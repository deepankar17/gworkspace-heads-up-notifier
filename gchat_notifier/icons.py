"""Icons: the app's four-colour bell (tray, shortcuts, alert sender, the app's own notices) with
an unread badge drawn on top, and the Chat / Gmail / Calendar icons used on their banners
(Google's, downloaded once into the settings folder; drawn stand-ins until then)."""

from __future__ import annotations

import functools
import io
import logging
import math
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .config import (MAC, APP_ICO_FILE, CALENDAR_ICON_FILE, CHAT_ICON_FILE, GOOGLE_CHAT_ICON_FILE, ICON_FILE,
                     MAIL_ICON_FILE, write_atomic)
from .launcher import chrome_target

log = logging.getLogger(__name__)

# Google's product icons for the banners, fetched once into the settings folder (not shipped).
GOOGLE_ICONS = {
    MAIL_ICON_FILE: "https://ssl.gstatic.com/ui/v1/icons/mail/rfr/gmail.ico",
    CALENDAR_ICON_FILE: "https://www.gstatic.com/images/branding/product/2x/calendar_2020q4_96dp.png",
    GOOGLE_CHAT_ICON_FILE: "https://www.gstatic.com/images/branding/product/2x/chat_2023q4_96dp.png",
}
_MAX_ICON_BYTES = 512 * 1024

SIZE = 64
_RED = (217, 48, 37, 255)  # unread badge, envelope
_AMBER = (242, 153, 0, 255)  # sign-in badge
# Google's four colours, for the bell
_G_BLUE, _G_RED, _G_YELLOW, _G_GREEN = (66, 133, 244, 255), (234, 67, 53, 255), (251, 188, 5, 255), (52, 168, 83, 255)


def _chrome_app_icon(cfg: dict) -> Path | None:
    target = chrome_target(cfg)
    if target is None or not target[2]:
        return None
    _, profile, app_id = target
    if MAC:  # Chrome keeps the app's PNGs by size: take the largest
        folder = (Path.home() / "Library" / "Application Support" / "Google" / "Chrome" / profile
                  / "Web Applications" / "Manifest Resources" / app_id / "Icons")
        pngs = [p for p in folder.glob("*.png") if p.stem.isdigit()] if folder.is_dir() else []
        return max(pngs, key=lambda p: int(p.stem)) if pngs else None
    folder = (Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data"
              / profile / "Web Applications" / f"_crx_{app_id}")
    icons = sorted(folder.glob("*.ico")) if folder.is_dir() else []
    return icons[0] if icons else None


def _bell_outline(cx: float, top: float, height: float) -> list[tuple[float, float]]:
    """A bell: rounded dome, sides flaring out to a wide lip, flat bottom (clockwise)."""
    right = []
    for i in range(41):
        t = i / 40  # 0 at the top of the dome, 1 at the lip
        if t < 0.30:  # dome: quarter ellipse
            w = 0.30 * math.sqrt(1 - (1 - t / 0.30) ** 2)
        else:  # body: straight-ish, then flaring out to the lip
            u = (t - 0.30) / 0.70
            w = 0.30 + 0.03 * u + 0.15 * u ** 4
        right.append((cx + w * height, top + t * height))
    return right + [(2 * cx - x, y) for x, y in reversed(right)]


def app_icon(size: int = SIZE) -> Image.Image:
    """The app's own icon: a bell in four colours (blue, red, yellow, green) with its clapper."""
    big = 512
    cx, top, height = big / 2, 40, 360
    lip_y = top + height
    mask = Image.new("L", (big, big), 0)
    md = ImageDraw.Draw(mask)
    md.polygon(_bell_outline(cx, top, height), fill=255)
    md.rounded_rectangle((cx - 0.50 * height, lip_y - 26, cx + 0.50 * height, lip_y + 18), radius=22, fill=255)
    split_y = top + 0.52 * height  # four colour quarters, split at the centre line and the waist
    img = Image.new("RGBA", (big, big))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, cx, split_y), fill=_G_RED)
    d.rectangle((cx, 0, big, split_y), fill=_G_YELLOW)
    d.rectangle((0, split_y, cx, big), fill=_G_BLUE)
    d.rectangle((cx, split_y, big, big), fill=_G_GREEN)
    img.putalpha(mask)  # keep only the bell
    d.ellipse((cx - 24, top - 36, cx + 24, top + 12), fill=_G_RED)  # knob
    d.ellipse((cx - 44, lip_y + 24, cx + 44, lip_y + 96), fill=_G_BLUE)  # clapper
    return img.resize((size, size), Image.LANCZOS)


def _chat_bubble(size: int) -> Image.Image:
    """Drawn stand-in for the Chat icon: a green speech bubble with three dots."""
    big = 256
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    green = (0, 135, 95, 255)
    d.rounded_rectangle((16, 24, 240, 192), radius=48, fill=green)
    d.polygon([(56, 184), (56, 240), (112, 184)], fill=green)
    for x in (72, 128, 184):
        d.ellipse((x - 16, 92, x + 16, 124), fill=(255, 255, 255, 255))
    return img.resize((size, size), Image.LANCZOS)


def _load_icon(path: Path, size: int) -> Image.Image | None:
    """An icon file (.ico: its largest frame; or .png), resized; None if missing or unreadable."""
    try:
        with Image.open(path) as img:
            if img.format == "ICO":
                img.size = max(img.info.get("sizes") or [img.size])
            return img.convert("RGBA").resize((size, size), Image.LANCZOS)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def mail_icon(size: int = SIZE) -> Image.Image:
    """The Gmail icon for email banners; a drawn envelope if gmail.ico is missing or unreadable."""
    return _load_icon(MAIL_ICON_FILE, size) or _envelope(size)


def calendar_icon(size: int = SIZE) -> Image.Image:
    """The Google Calendar icon (downloaded by fetch_google_icons), else a drawn calendar page."""
    return _load_icon(CALENDAR_ICON_FILE, size) or _calendar_page(size)


def chat_icon(cfg: dict, size: int = SIZE) -> Image.Image:
    """The Chat icon for Chat banners: chat.png if you put one there, else the Chrome Chat app's
    own icon (looked up each start, so it follows Chrome), else Google's Chat icon, else a drawn bubble."""
    source = _chrome_app_icon(cfg)
    return (_load_icon(CHAT_ICON_FILE, size) or (_load_icon(source, size) if source else None)
            or _load_icon(GOOGLE_CHAT_ICON_FILE, size) or _chat_bubble(size))


def banner_icons(cfg: dict) -> dict:
    """The icon on each source's banners: the apps' own, and the bell on the app's own notices."""
    return {"chat": chat_icon(cfg), "mail": mail_icon(), "calendar": calendar_icon(), "app": app_icon()}


def fetch_google_icons(timeout: tuple[float, float] = (3, 5)) -> bool:
    """Download Google's Gmail, Calendar and Chat icons that are not saved yet. True if any was
    saved. A failure leaves the drawn stand-ins and the next start tries again; no connection
    stops at the first file. Only Google's own servers (GOOGLE_ICONS)."""
    missing = [(path, url) for path, url in GOOGLE_ICONS.items() if not path.exists()]
    if not missing:
        return False
    import requests

    saved = False
    for path, url in missing:
        try:
            response = requests.get(url, timeout=timeout)
            response.raise_for_status()
            data = response.content
            if len(data) > _MAX_ICON_BYTES:
                log.info("%s not saved: %d bytes is too large for an icon", path.name, len(data))
                continue
            with Image.open(io.BytesIO(data)) as img:
                img.load()  # a whole image, not an error page or a cut-off download
            write_atomic(path, data)
            log.info("saved %s", path.name)
            saved = True
        except (requests.ConnectionError, requests.Timeout) as exc:
            log.info("Google's icons not downloaded now (offline?): %s", exc)
            break  # the others would wait out the same timeout
        except (requests.RequestException, OSError, ValueError, Image.DecompressionBombError) as exc:
            log.info("%s not downloaded (drawn icon used): %s", path.name, exc)
    return saved


def _calendar_page(size: int) -> Image.Image:
    big = 256
    blue = (26, 115, 232, 255)
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((20, 28, big - 20, big - 12), radius=36, fill=(255, 255, 255, 255), outline=blue, width=12)
    d.rounded_rectangle((20, 28, big - 20, 100), radius=36, fill=blue)
    d.rectangle((20, 70, big - 20, 100), fill=blue)
    for x in (80, big - 80):
        d.rounded_rectangle((x - 10, 10, x + 10, 56), radius=8, fill=blue)
    for row in range(2):
        for col in range(3):
            x0, y0 = 58 + col * 52, 124 + row * 52
            d.rounded_rectangle((x0, y0, x0 + 34, y0 + 34), radius=6, fill=blue)
    return img.resize((size, size), Image.LANCZOS)


def _envelope(size: int) -> Image.Image:
    """Generic envelope on a red rounded square."""
    big = 256  # draw large, then downscale for smooth edges
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((8, 8, big - 8, big - 8), radius=56, fill=_RED)
    left, top, right, bottom = 48, 76, big - 48, big - 76
    white = (255, 255, 255, 255)
    d.rounded_rectangle((left, top, right, bottom), radius=14, outline=white, width=14)
    mid = (left + right) // 2
    d.line([(left + 10, top + 10), (mid, top + 66), (right - 10, top + 10)], fill=white, width=14, joint="curve")
    return img.resize((size, size), Image.LANCZOS)


def save_app_ico(path: Path) -> None:
    """The bell as a Windows .ico (16 to 256 px): shortcuts, and the exe built by build.ps1."""
    app_icon(256).save(path, sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])


def write_app_icons() -> None:
    """--setup: the bell for the alert sender (PNG) and for shortcuts (ICO)."""
    app_icon(256).save(ICON_FILE)
    save_app_ico(APP_ICO_FILE)


@functools.lru_cache(maxsize=4)
def _font(size: int):
    for name in ("segoeuib.ttf", "arialbd.ttf", "Arial Bold.ttf"):  # the last: macOS
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def render(base: Image.Image, count: int, state: str) -> Image.Image:
    """state: ok | paused | signin | error"""
    img = base.copy()
    if state != "ok":
        alpha = img.getchannel("A")
        img = ImageOps.grayscale(img).convert("RGBA")
        img.putalpha(alpha)
    d = ImageDraw.Draw(img)
    if state in ("signin", "error"):
        label, colour = "!", _AMBER
    elif count > 0 and state == "ok":
        label, colour = ("9+" if count > 9 else str(count)), _RED
    else:
        return img
    r = 17
    cx, cy = SIZE - r, SIZE - r
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=colour, outline=(255, 255, 255, 255), width=2)
    font = _font(22 if len(label) == 1 else 18)
    d.text((cx, cy), label, fill=(255, 255, 255, 255), font=font, anchor="mm")
    return img
