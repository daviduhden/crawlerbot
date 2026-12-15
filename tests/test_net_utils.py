"""Static tests for the minimal SOCKS5 HTTPS helper (no network access)."""

import unittest

import net_utils


class NetUtilsTests(unittest.TestCase):
    # These tests cover fail-closed URL validation before any socket is opened;
    # the SOCKS5/TLS transport itself is not exercised here.

    def test_rejects_non_https(self):
        """Plain http URLs are refused so traffic cannot leave Tor unencrypted."""
        with self.assertRaises(net_utils.SocksError):
            net_utils.http_get_via_socks("http://example.com/", "127.0.0.1", 9050)

    def test_rejects_missing_host(self):
        """HTTPS URLs without a hostname are rejected before connecting."""
        with self.assertRaises(net_utils.SocksError):
            net_utils.http_get_via_socks("https:///path", "127.0.0.1", 9050)

    def test_chunked_response_decoded_and_bounded(self):
        """HTTP/1.1 chunked bodies are decoded with a decoded-size cap."""
        body = b"4\r\nWiki\r\n5\r\npedia\r\n0\r\n\r\n"
        self.assertEqual(net_utils._decode_chunked_body(body, 100), b"Wikipedia")
        with self.assertRaises(net_utils.SocksError):
            net_utils._decode_chunked_body(body, 3)


if __name__ == "__main__":
    unittest.main()
