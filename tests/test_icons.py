import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests
from PIL import Image

from gchat_notifier import icons


class MailIconTests(unittest.TestCase):
    def test_uses_largest_frame_of_gmail_ico(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gmail.ico"
            Image.new("RGBA", (256, 256), (234, 67, 53, 255)).save(path, sizes=[(16, 16), (256, 256)])
            with mock.patch.object(icons, "MAIL_ICON_FILE", path):
                img = icons.mail_icon(64)
        self.assertEqual(img.size, (64, 64))
        self.assertEqual(img.getpixel((32, 32))[:3], (234, 67, 53))

    def test_calendar_png_is_used_and_falls_back_to_drawn_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "calendar.png"
            img = Image.new("P", (192, 192), 0)  # palette PNG with transparent corners, like Google's
            img.paste(3, (40, 40, 152, 152))
            img.save(path, transparency=0)
            with mock.patch.object(icons, "CALENDAR_ICON_FILE", path):
                loaded = icons.calendar_icon(64)
            self.assertEqual(loaded.size, (64, 64))
            self.assertEqual(loaded.getpixel((0, 0))[3], 0)  # transparency kept
            self.assertEqual(loaded.getpixel((32, 32))[3], 255)
            with mock.patch.object(icons, "CALENDAR_ICON_FILE", Path(tmp) / "missing.png"):
                drawn = icons.calendar_icon(64)
        self.assertEqual(drawn.getpixel((32, 12))[:3], (26, 115, 232))  # blue header of the drawn page

    def test_app_bell_has_four_colours_on_a_clear_background(self):
        bell = icons.app_icon(256)
        self.assertEqual(bell.size, (256, 256))
        self.assertEqual(bell.getpixel((2, 2))[3], 0)  # transparent corner: no tile behind the bell
        quarters = {bell.getpixel((96, 80))[:3], bell.getpixel((160, 80))[:3],
                    bell.getpixel((90, 160))[:3], bell.getpixel((166, 160))[:3]}
        self.assertEqual(quarters, {c[:3] for c in (icons._G_RED, icons._G_YELLOW, icons._G_BLUE, icons._G_GREEN)})

    def test_chat_banners_use_the_chat_icon_not_the_bell(self):
        with tempfile.TemporaryDirectory() as tmp:
            override, chrome = Path(tmp) / "chat.png", Path(tmp) / "Google Chat.ico"
            Image.new("RGBA", (96, 96), (4, 5, 6, 255)).save(chrome, sizes=[(96, 96)])
            with mock.patch.object(icons, "CHAT_ICON_FILE", override), \
                    mock.patch.object(icons, "_chrome_app_icon", return_value=chrome):
                self.assertEqual(icons.banner_icons({})["chat"].getpixel((10, 10))[:3], (4, 5, 6))  # Chrome's
                Image.new("RGBA", (96, 96), (1, 2, 3, 255)).save(override)
                self.assertEqual(icons.chat_icon({}).getpixel((10, 10))[:3], (1, 2, 3))  # your own wins
            google = Path(tmp) / "google-chat.png"
            with mock.patch.object(icons, "CHAT_ICON_FILE", Path(tmp) / "missing.png"), \
                    mock.patch.object(icons, "GOOGLE_CHAT_ICON_FILE", google):
                drawn = icons.chat_icon({}, 64)  # no Chrome Chat app, nothing downloaded
                Image.new("RGBA", (96, 96), (7, 8, 9, 255)).save(google)
                self.assertEqual(icons.chat_icon({}).getpixel((10, 10))[:3], (7, 8, 9))  # Google's Chat icon
            pixel = drawn.getpixel((32, 20))[:3]  # drawn green bubble (resampling may shift a unit)
        self.assertTrue(all(abs(a - b) <= 3 for a, b in zip(pixel, (0, 135, 95))), pixel)

    def test_app_notices_show_the_bell(self):
        with mock.patch.object(icons, "_chrome_app_icon", return_value=None):
            self.assertEqual(icons.banner_icons({})["app"].tobytes(), icons.app_icon().tobytes())


class FetchGoogleIconsTests(unittest.TestCase):
    @staticmethod
    def png_bytes():
        out = io.BytesIO()
        Image.new("RGBA", (8, 8), (1, 2, 3, 255)).save(out, format="PNG")
        return out.getvalue()

    @staticmethod
    def ok(content):
        return mock.Mock(content=content)  # raise_for_status() does nothing

    def fetch(self, tmp, *responses):
        """Run the download for a.png and b.png with these responses (or exceptions), in order."""
        files = {Path(tmp) / name: f"https://www.gstatic.com/{name}" for name in ("a.png", "b.png")}
        get = mock.Mock(side_effect=list(responses))
        with mock.patch.object(icons, "GOOGLE_ICONS", files), mock.patch("requests.get", get):
            return icons.fetch_google_icons(), get

    def test_saves_real_images_and_skips_error_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved, _ = self.fetch(tmp, self.ok(self.png_bytes()), self.ok(b"<html>not found</html>"))
            self.assertTrue(saved)
            self.assertTrue((Path(tmp) / "a.png").exists())
            self.assertFalse((Path(tmp) / "b.png").exists())  # drawn icon stays; tried again next start

    def test_nothing_fetched_when_saved_already(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("a.png", "b.png"):
                (Path(tmp) / name).write_bytes(self.png_bytes())
            saved, get = self.fetch(tmp)
            self.assertFalse(saved)
            get.assert_not_called()

    def test_too_large_or_cut_off_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            big = self.png_bytes() + b"\0" * (icons._MAX_ICON_BYTES + 1)
            saved, _ = self.fetch(tmp, self.ok(big), self.ok(self.png_bytes()[:40]))
            self.assertFalse(saved)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_offline_stops_at_the_first_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved, get = self.fetch(tmp, requests.ConnectionError("offline"))
            self.assertFalse(saved)
            self.assertEqual(get.call_count, 1)  # b.png would wait out the same timeout


if __name__ == "__main__":
    unittest.main()
