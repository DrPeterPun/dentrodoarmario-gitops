import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "base"
sys.path.insert(0, str(ROOT))

import watch  # noqa: E402


GHCR = {
    "name": "mtgo-ghcr-pull",
    "kind": "github-pat",
    "secret_namespace": "mtgo-production",
    "secret_name": "ghcr-pull",
    "rotation": "Please regenerate this GitHub token: https://github.com/settings/tokens",
}


class ScheduleTests(unittest.TestCase):
    def test_warns_ten_days_before(self):
        now = datetime(2027, 3, 11, 8, 0, tzinfo=timezone.utc)
        expires = datetime(2027, 3, 21, 10, 7, 51, tzinfo=timezone.utc)
        self.assertEqual(
            watch.notify_reason(invalid=False, expires_at=expires, now=now, sent={}),
            "warn-10",
        )

    def test_silent_between_ten_and_five_after_first_warning(self):
        now = datetime(2027, 3, 13, 8, 0, tzinfo=timezone.utc)
        expires = datetime(2027, 3, 21, 10, 7, 51, tzinfo=timezone.utc)
        self.assertIsNone(
            watch.notify_reason(
                invalid=False,
                expires_at=expires,
                now=now,
                sent={"warn-10": "2027-03-11"},
            )
        )

    def test_daily_during_last_five_days(self):
        expires = datetime(2027, 3, 21, 10, 7, 51, tzinfo=timezone.utc)
        for remaining, day in [(5, 16), (4, 17), (3, 18), (2, 19), (1, 20)]:
            now = datetime(2027, 3, day, 8, 0, tzinfo=timezone.utc)
            self.assertEqual(
                watch.notify_reason(invalid=False, expires_at=expires, now=now, sent={}),
                f"warn-{remaining}",
            )

    def test_notifies_when_expired_or_invalid(self):
        expires = datetime(2027, 3, 21, 10, 7, 51, tzinfo=timezone.utc)
        expired_now = datetime(2027, 3, 21, 11, 0, tzinfo=timezone.utc)
        self.assertEqual(
            watch.notify_reason(invalid=False, expires_at=expires, now=expired_now, sent={}),
            "expired",
        )
        self.assertEqual(
            watch.notify_reason(invalid=True, expires_at=expires, now=expired_now, sent={}),
            "invalid",
        )

    def test_same_day_is_not_repeated(self):
        now = datetime(2027, 3, 16, 8, 0, tzinfo=timezone.utc)
        expires = datetime(2027, 3, 21, 10, 7, 51, tzinfo=timezone.utc)
        self.assertIsNone(
            watch.notify_reason(
                invalid=False,
                expires_at=expires,
                now=now,
                sent={"warn-5": "2027-03-16"},
            )
        )


class MessageTests(unittest.TestCase):
    def test_message_includes_days_remaining_and_short_rotation_link(self):
        expires = datetime(2027, 3, 21, 10, 7, 51, tzinfo=timezone.utc)
        now = datetime(2027, 3, 16, 8, 0, tzinfo=timezone.utc)
        message = watch.build_message(GHCR, reason="warn-5", expires_at=expires, now=now)
        self.assertIn("expires in 5 days", message)
        self.assertIn("https://github.com/settings/tokens", message)
        self.assertIn("Please regenerate this GitHub token", message)
        self.assertNotIn("kubectl", message)
        self.assertNotIn("NEW_TOKEN", message)
        self.assertNotIn("ghp_", message)

    def test_invalid_message_asks_to_regenerate(self):
        message = watch.build_message(GHCR, reason="invalid", expires_at=None)
        self.assertIn("invalid", message)
        self.assertIn("https://github.com/settings/tokens", message)


class GithubCheckTests(unittest.TestCase):
    def test_reads_expiration_header(self):
        def fake_http(url, **kwargs):
            if url == watch.GITHUB_API:
                return 200, {"github-authentication-token-expiration": "2027-03-21 10:07:51 UTC"}, b"{}"
            return 200, {}, json.dumps({"token": "ghcr-temp"}).encode()

        valid, expires, source = watch.check_github_pat(
            "secret-token",
            {"ghcr_repository": "mtgometastats/meta-stats", "username": "DrPeterPun"},
            http=fake_http,
        )
        self.assertTrue(valid)
        self.assertEqual(source, "github-header")
        self.assertEqual(expires, datetime(2027, 3, 21, 10, 7, 51, tzinfo=timezone.utc))

    def test_falls_back_to_configured_expiry(self):
        def fake_http(url, **kwargs):
            if url == watch.GITHUB_API:
                return 200, {}, b"{}"
            return 200, {}, json.dumps({"token": "ghcr-temp"}).encode()

        valid, expires, source = watch.check_github_pat(
            "secret-token",
            {
                "expires_at": "2027-03-21T10:07:51Z",
                "ghcr_repository": "mtgometastats/meta-stats",
            },
            http=fake_http,
        )
        self.assertTrue(valid)
        self.assertEqual(source, "configured")
        self.assertEqual(expires, datetime(2027, 3, 21, 10, 7, 51, tzinfo=timezone.utc))

    def test_github_401_is_invalid(self):
        def fake_http(url, **kwargs):
            return 401, {}, b"{}"

        valid, _, source = watch.check_github_pat("secret-token", {}, http=fake_http)
        self.assertFalse(valid)
        self.assertEqual(source, "github-invalid")


class SecretDecodeTests(unittest.TestCase):
    def test_reads_dockerconfigjson_without_exposing_token_in_errors(self):
        docker = {
            "auths": {
                "ghcr.io": {
                    "username": "DrPeterPun",
                    "password": "super-secret-token",
                }
            }
        }
        secret = {
            "type": "kubernetes.io/dockerconfigjson",
            "data": {
                ".dockerconfigjson": watch.base64.b64encode(json.dumps(docker).encode()).decode()
            },
        }
        username, password = watch.decode_secret_value(
            secret,
            {"secret_type": "dockerconfigjson", "registry": "ghcr.io"},
        )
        self.assertEqual(username, "DrPeterPun")
        self.assertEqual(password, "super-secret-token")
        self.assertEqual(
            watch.redact("failed with super-secret-token", [password]),
            "failed with [redacted]",
        )


class ConfigTests(unittest.TestCase):
    def test_repo_config_tracks_mtgo_ghcr_pull(self):
        credentials = watch.load_credentials(str(ROOT / "credentials.json"))
        self.assertEqual(credentials[0]["secret_name"], "ghcr-pull")
        self.assertEqual(credentials[0]["secret_namespace"], "mtgo-production")
        self.assertEqual(
            credentials[0]["rotation"],
            "Please regenerate this GitHub token: https://github.com/settings/tokens",
        )


if __name__ == "__main__":
    unittest.main()
