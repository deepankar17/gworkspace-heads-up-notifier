import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
            with mock.patch.object(icons, "CHAT_ICON_FILE", Path(tmp) / "missing.png"):
                drawn = icons.chat_icon({}, 64)  # no Chrome Chat app either
            pixel = drawn.getpixel((32, 20))[:3]  # drawn green bubble (resampling may shift a unit)
        self.assertTrue(all(abs(a - b) <= 3 for a, b in zip(pixel, (0, 135, 95))), pixel)

    def test_missing_or_broken_file_falls_back_to_envelope(self):
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "gmail.ico"
            broken.write_bytes(b"not an icon")
            for path in (Path(tmp) / "missing.ico", broken):
                with self.subTest(path=path.name), mock.patch.object(icons, "MAIL_ICON_FILE", path):
                    img = icons.mail_icon(64)
                    self.assertEqual(img.size, (64, 64))
                    self.assertEqual(img.getpixel((32, 10))[:3], (217, 48, 37))  # red envelope background


if __name__ == "__main__":
    unittest.main()
