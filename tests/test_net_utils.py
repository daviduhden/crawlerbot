"""Static tests for the minimal SOCKS5 HTTPS helper (no network access)."""

import ssl
import unittest
from unittest import mock

import net_utils


class NetUtilsTests(unittest.TestCase):
    def test_rejects_non_https(self):
        """Plain http URLs are refused so traffic cannot leave Tor unencrypted."""
        with self.assertRaises(net_utils.SocksError):
            net_utils.http_get_via_socks("http://example.com/", "127.0.0.1", 9050)

    def test_rejects_missing_host(self):
        """HTTPS URLs without a hostname are rejected before connecting."""
        with self.assertRaises(net_utils.SocksError):
            net_utils.http_get_via_socks("https:///path", "127.0.0.1", 9050)

    def test_tls_minimum_applies_before_handshake(self):
        """Use synthetic sockets and verify cleanup if the TLS handshake fails."""
        with (
            mock.patch.object(net_utils, "socks5_connect") as connect,
            mock.patch.object(net_utils.ssl, "create_default_context") as create,
        ):
            context = create.return_value
            context.wrap_socket.side_effect = ssl.SSLError("test handshake failure")
            with self.assertRaises(ssl.SSLError):
                net_utils.http_get_via_socks("https://example.test/", "127.0.0.1", 9050)
            self.assertIn(
                context.minimum_version,
                (ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3),
            )
            context.wrap_socket.assert_called_once_with(
                connect.return_value, server_hostname="example.test"
            )
            connect.return_value.close.assert_called_once_with()

    def test_chunked_response_decoded_and_bounded(self):
        """HTTP/1.1 chunked bodies are decoded with a decoded-size cap."""
        body = b"4\r\nWiki\r\n5\r\npedia\r\n0\r\n\r\n"
        self.assertEqual(net_utils._decode_chunked_body(body, 100), b"Wikipedia")
        with self.assertRaises(net_utils.SocksError):
            net_utils._decode_chunked_body(body, 3)


if __name__ == "__main__":
    unittest.main()
