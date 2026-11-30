import unittest
from unittest import mock

import requests
from google.auth.exceptions import RefreshError, TransportError

from gchat_notifier import config
from gchat_notifier.chat_client import OFFLINE, ApiBase, ApiError


class PerKindSettingsTests(unittest.TestCase):
    def test_old_single_settings_apply_to_every_kind(self):
        user = {"popup_seconds": 12, "show_message_preview": False, "alert_on": "all"}
        cfg = config._validate(config._merge(config.DEFAULTS, config._migrate(dict(user))))
        self.assertEqual(set(cfg["banner_seconds"].values()), {12})
        self.assertEqual(set(cfg["show_text"].values()), {False})
        self.assertNotIn("popup_seconds", cfg)
        self.assertEqual(cfg["show_while_presenting"]["calendar"], False)

    def test_bad_per_kind_values_fall_back_one_by_one(self):
        user = {"banner_seconds": {"mail": 30, "chat": "x", "calendar": -5}, "show_text": "no"}
        cfg = config._validate(config._merge(config.DEFAULTS, user))
        self.assertEqual(cfg["banner_seconds"], {"chat_dm": 0, "chat": 0, "mail": 30, "calendar": 0})
        self.assertEqual(cfg["show_text"], config.DEFAULTS["show_text"])


class FakeResponse:
    status_code = 200
    content = b"{}"
    headers = {}

    def json(self):
        return {"ok": True}


class ApiBaseErrorTests(unittest.TestCase):
    def client(self, side_effect):
        session = mock.Mock()
        session.get.side_effect = side_effect
        return ApiBase(session)

    def test_network_failures_become_transient_api_errors(self):
        for exc in (requests.ConnectionError("down"), requests.Timeout("slow"), TransportError("tls")):
            with self.subTest(exc=type(exc).__name__), self.assertRaises(ApiError) as ctx:
                self.client(exc)._get("https://x")
            self.assertEqual(ctx.exception.status, OFFLINE)
            self.assertTrue(ctx.exception.transient)

    def test_retryable_refresh_error_is_transient_but_revoked_token_is_not(self):
        retryable = RefreshError("token endpoint 503", retryable=True)
        with self.assertRaises(ApiError) as ctx:
            self.client(retryable)._get("https://x")
        self.assertTrue(ctx.exception.transient)
        with self.assertRaises(RefreshError):
            self.client(RefreshError("invalid_grant"))._get("https://x")

    def test_google_403_rate_limit_is_transient_and_reason_is_kept(self):
        resp = mock.Mock(status_code=403, content=b"x", headers={})
        resp.json.return_value = {"error": {"status": "PERMISSION_DENIED", "message": "Rate Limit Exceeded",
                                            "errors": [{"reason": "rateLimitExceeded"}]}}
        with self.assertRaises(ApiError) as ctx:
            self.client([resp])._get("https://x")
        self.assertEqual(ctx.exception.reason, "rateLimitExceeded")
        self.assertTrue(ctx.exception.transient)
        self.assertFalse(ctx.exception.refused)
        self.assertTrue(ApiError(403, "no", reason="insufficientPermissions").refused)

    def test_ok_response(self):
        self.assertEqual(self.client([FakeResponse()])._get("https://x"), {"ok": True})


class ConfigValidationTests(unittest.TestCase):
    def test_bad_values_fall_back_to_defaults(self):
        cfg = config._merge(config.DEFAULTS, {"poll_seconds": "fast", "alert_on": "mention",
                                              "popup_position": "top", "sound": "yes",
                                              "readstate_every_polls": 0})
        with self.assertLogs("gchat_notifier.config", "WARNING"):
            cfg = config._validate(cfg)
        self.assertEqual(cfg["poll_seconds"], config.DEFAULTS["poll_seconds"])
        self.assertEqual(cfg["alert_on"], config.DEFAULTS["alert_on"])
        self.assertEqual(cfg["popup_position"], config.DEFAULTS["popup_position"])
        self.assertIs(cfg["sound"], config.DEFAULTS["sound"])
        self.assertEqual(cfg["readstate_every_polls"], 1)  # clamped to the minimum

    def test_reminder_minutes_cleaned(self):
        cfg = config._validate(config._merge(config.DEFAULTS, {"calendar_reminder_minutes": ["5", 15, 5, 0]}))
        self.assertEqual(cfg["calendar_reminder_minutes"], [15, 5])  # largest first, no dupes/zero
        for bad in ("ten", "10", 10):
            with self.subTest(bad=bad), self.assertLogs("gchat_notifier.config", "WARNING"):
                cfg = config._validate(config._merge(config.DEFAULTS, {"calendar_reminder_minutes": bad}))
            self.assertEqual(cfg["calendar_reminder_minutes"], [10, 1])  # "10" is not read as [1, 0]

    def test_good_values_kept(self):
        cfg = config._validate(config._merge(config.DEFAULTS, {"poll_seconds": "30", "alert_on": "all"}))
        self.assertEqual((cfg["poll_seconds"], cfg["alert_on"]), (30, "all"))


if __name__ == "__main__":
    unittest.main()
