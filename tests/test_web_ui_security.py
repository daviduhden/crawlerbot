"""Static tests for web dashboard security helpers (no HTTP server started)."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# Point the dashboard at a disposable SQLite DB and disable auth/OSINT before
# importing web_ui, whose configuration is read at import time.
_TMP = tempfile.mkdtemp(prefix="crawlerbot-web-tests-")
os.environ["CRAWLER_DB_BACKEND"] = "sqlite"
os.environ["BOT_DB_PATH"] = os.path.join(_TMP, "crawler.db")
os.environ["WEBUI_PASSWORD"] = ""
os.environ["OSINT_ENABLED"] = "0"

import web_ui


async def _send_image(response, scope, send):
    """Complete one request, then wait for a disconnect or the end of the stream."""
    incoming = asyncio.Queue()
    incoming.put_nowait({"type": "http.request", "body": b"", "more_body": False})
    async with asyncio.timeout(10):
        await response(scope, incoming.get, send)


class WebUiSecurityTests(unittest.TestCase):
    def test_group_query_regex_rejected_when_unsafe(self):
        """Unsafe regex queries match nothing while plain queries still match."""
        row = {
            "name": "aaaa",
            "description": "",
            "short_descr": "",
            "full_name": "",
            "link": "",
            "group_link_id": "",
            "link_last_error": "",
        }
        self.assertFalse(web_ui._group_match(row, "", r"(a+)+$", True))
        self.assertTrue(web_ui._group_match(row, "aaa", None, False))

    def test_group_query_does_not_double_decode(self):
        """Query values arrive decoded from FastAPI and keep literal plus signs."""
        self.assertEqual(web_ui._parse_group_query("C++"), ("C++", None, False))
        self.assertEqual(
            web_ui._parse_group_query('"exact phrase"'), ("", "exact phrase", False)
        )
        # Web query parser only consumes -regex; other flags stay literal text.
        self.assertEqual(
            web_ui._parse_group_query("-name foo"), ("-name foo", None, False)
        )
        row = {
            "name": "Demo",
            "description": "",
            "short_descr": "",
            "full_name": "",
            "link": "",
            "group_link_id": "",
            "link_last_error": "SMP AUTH failed",
        }
        self.assertTrue(web_ui._group_match(row, "auth", None, False))

    def test_loopback_detection(self):
        """Loopback checks recognize IPv4/IPv6/mapped forms and reject LAN IPs."""
        self.assertTrue(web_ui._is_loopback("127.0.0.1"))
        self.assertTrue(web_ui._is_loopback("::1"))
        self.assertTrue(web_ui._is_loopback("::ffff:127.0.0.1"))
        self.assertFalse(web_ui._is_loopback("10.0.0.5"))

    def test_host_header_validation_blocks_dns_rebinding(self):
        """Host validation accepts loopback hosts and rejects foreign names."""
        from unittest import mock

        with mock.patch.dict(os.environ, {"WEBUI_ALLOWED_HOSTS": ""}, clear=False):
            self.assertTrue(web_ui._host_header_allowed("127.0.0.1:8000"))
            self.assertTrue(web_ui._host_header_allowed("localhost:8000"))
            self.assertTrue(web_ui._host_header_allowed("[::1]:8000"))
            self.assertFalse(web_ui._host_header_allowed("evil.example"))
            self.assertFalse(web_ui._host_header_allowed("127.0.0.1.evil.example"))
            self.assertFalse(web_ui._host_header_allowed(""))

    def test_basic_auth_decision_with_proxy_hardening(self):
        """Configured passwords are enforced for loopback unless explicitly exempted."""
        self.assertFalse(web_ui._requires_basic_auth(False, False))
        self.assertTrue(web_ui._requires_basic_auth(True, False))
        self.assertTrue(web_ui._requires_basic_auth(False, True))
        self.assertTrue(web_ui._requires_basic_auth(True, True))
        self.assertFalse(web_ui._requires_basic_auth(False, True, True))
        self.assertTrue(web_ui._requires_basic_auth(True, True, True))

    def test_osint_disabled_by_default(self):
        """With OSINT_ENABLED=0 the dashboard does not expose OSINT features."""
        self.assertFalse(web_ui._osint_enabled())

    def test_security_headers(self):
        """Responses carry nosniff and CSP that blocks framing."""
        resp = web_ui._apply_security_headers(web_ui.Response("ok"))
        self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("Content-Security-Policy", resp.headers)
        self.assertIn("frame-ancestors 'none'", resp.headers["Content-Security-Policy"])

    def test_submit_link_validator_rejects_contact_link(self):
        """Public submission accepts group links and rejects personal contacts."""
        with self.assertRaises(ValueError):
            web_ui.SubmitLink(
                link="https://203.0.113.7/a#tAKEesrXArisTK3ZrLzscwahWa_lhZ0Vus3k8dUUd_4"
            )
        ok = web_ui.SubmitLink(
            link="https://smp.example/g#I30wHTKrkDaL8MF4c4cF0F8FL9qkss97SKirxP_53qM"
        )
        self.assertTrue(ok.link.startswith("https://smp.example/g#"))

    def test_captcha_path_cannot_escape_data_dir(self):
        """Path resolution rejects traversal outside data dir and unknown names."""
        self.assertIsNone(web_ui._resolve_captcha_path("/app/data/../../etc/passwd"))
        self.assertIsNone(web_ui._resolve_captcha_path("/app/data/evil.svg"))

    def test_avatar_path_traversal_and_symlink_rejected(self):
        """Avatar helper stays inside AVATAR_DIR and rejects symlink escapes."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "avatars"
            outer = Path(tmp) / "outside.jpg"
            root.mkdir()
            outer.write_bytes(b"secret")
            (root / "ok.jpg").write_bytes(b"image")
            (root / "link.jpg").symlink_to(outer)
            (root / "alias.jpg").symlink_to(root / "ok.jpg")
            (root / "directory.png").mkdir()
            (root / "other.svg").write_bytes(b"fixture")
            linked_root = Path(tmp) / "linked"
            linked_root.symlink_to(root, target_is_directory=True)
            self.assertIsNone(web_ui._open_image(linked_root, "ok.jpg"))
            for name in (
                "../outside.jpg",
                "nested/ok.jpg",
                "nested\\ok.jpg",
                str(outer),
                "link.jpg",
                "alias.jpg",
                "directory.png",
                "other.svg",
                "ok\x00.jpg",
            ):
                for avatar in (False, True):
                    with self.subTest(name=name, avatar=avatar):
                        self.assertIsNone(web_ui._open_image(root, name, avatar=avatar))
            for filename in ("unrecorded@name.png", " encoded.jpg", "ok image.jpg"):
                (root / filename).write_bytes(b"fixture")
                self.assertIsNone(web_ui._open_image(root, filename, avatar=True))
                if filename != "ok image.jpg":
                    self.assertIsNone(web_ui._open_image(root, filename))
            (root / "Example image-cafe1234.JPEG").write_bytes(b"fixture")
            relative = Path(os.path.relpath(root))
            media, _ = web_ui._open_image(relative, "Example image-cafe1234.JPEG")
            self.assertIsNone(web_ui._open_image(relative, "../outside.jpg"))
            with media:
                self.assertEqual(media.read(), b"fixture")
            image, info = web_ui._open_image(root, "ok.jpg", avatar=True)
            with image:
                self.assertEqual(info.st_size, 5)
                self.assertEqual(image.read(), b"image")

    def test_media_streams_the_open_file_and_preserves_ranges(self):
        """A renamed image stays pinned until even a partial response finishes."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "media-host"
            root.mkdir()
            path = root / "example image.png"
            for spec, headers, status, expected in (
                ("2.3", [], 200, b"original"),
                ("2.4", [(b"range", b"bytes=1-3")], 206, b"rig"),
            ):
                path.write_bytes(b"original")
                with mock.patch.object(web_ui, "DB_PATH", str(root.parent / "test.db")):
                    response = web_ui.get_media_file(path.name)
                self.assertIsInstance(response, web_ui._ImageResponse)
                path.unlink()
                path.write_bytes(b"replaced")
                scope = {
                    "type": "http",
                    "method": "GET",
                    "headers": headers,
                    "asgi": {"version": "3.0", "spec_version": spec},
                    "extensions": {"http.response.pathsend": {}},
                }
                send = mock.AsyncMock()
                asyncio.run(_send_image(response, scope, send))
                messages = [call.args[0] for call in send.await_args_list]
                self.assertEqual(messages[0]["status"], status)
                self.assertEqual(
                    b"".join(m.get("body", b"") for m in messages), expected
                )
                self.assertIn("http.response.pathsend", scope["extensions"])
                self.assertTrue(response._image.closed)

    def test_member_avatar_gate_and_aborted_response(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(web_ui, "AVATAR_DIR", tmp),
        ):
            name = "member_example.png"
            (Path(tmp) / name).write_bytes(b"fixture")
            serve = web_ui.get_member_avatar_by_file
            with mock.patch.object(web_ui, "_osint_enabled", return_value=False):
                self.assertEqual(serve(name).status_code, 404)
            with mock.patch.object(web_ui, "_osint_enabled", return_value=True):
                self.assertEqual(serve("nested/" + name).status_code, 400)
                self.assertEqual(serve("member_absent.png").status_code, 204)
                response = serve(name)
            scope = {
                "type": "http",
                "method": "GET",
                "headers": [],
                "asgi": {"version": "3.0", "spec_version": "2.4"},
            }
            send = mock.AsyncMock(side_effect=RuntimeError("disconnected"))
            with self.assertRaisesRegex(RuntimeError, "disconnected"):
                asyncio.run(_send_image(response, scope, send))
            self.assertTrue(response._image.closed)

    def test_avatar_head_and_conditional_get(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(web_ui, "AVATAR_DIR", tmp),
        ):
            name = "profile.jpg"
            (Path(tmp) / name).write_bytes(b"fixture")
            head = web_ui.Request({"type": "http", "method": "HEAD", "headers": []})
            response = web_ui._avatar_response(name, head)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["content-length"], "7")
            self.assertEqual(response.body, b"")
            request = web_ui.Request(
                {
                    "type": "http",
                    "method": "GET",
                    "headers": [(b"if-none-match", response.headers["etag"].encode())],
                }
            )
            self.assertEqual(web_ui._avatar_response(name, request).status_code, 304)

    def test_export_has_explicit_fields(self):
        """Export contract is versioned/allowlisted and must not leak contact_id."""
        # Documented contract: public export format is versioned and only
        # contains the allowlisted group fields.
        import inspect

        src = inspect.getsource(web_ui.export_database)
        self.assertIn('"format"', src)
        self.assertIn('"version"', src)
        self.assertNotIn("contact_id", src)


if __name__ == "__main__":
    unittest.main()
