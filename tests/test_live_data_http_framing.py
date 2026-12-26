"""Fail closed on incomplete public HTTP bodies without network calls."""

import http.client
import io
import unittest
from unittest.mock import Mock, patch

from backend import live_data

URL = "https://huggingface.co/api/datasets/" + live_data.DATASET


class LiveDataFramingTests(unittest.TestCase):
    def fetch(self, wire):
        stream = io.BytesIO(wire)
        sock = Mock()
        def recv_into(buffer):
            chunk = stream.read(len(buffer))
            buffer[:len(chunk)] = chunk
            return len(chunk)
        sock.recv_into.side_effect = recv_into
        sock.__enter__ = Mock(return_value=sock)
        sock.__exit__ = Mock(return_value=False)
        with patch.object(live_data, "connect_tls", return_value=sock):
            return live_data.get_json(URL)

    def test_truncated_fixed_length_rejected(self):
        with self.assertRaisesRegex(
            live_data.SourceUnavailable, "PUBLIC_SOURCE_UNAVAILABLE"
        ):
            self.fetch(b"HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\n{}")

    def test_truncated_chunked_rejected(self):
        with self.assertRaisesRegex(
            live_data.SourceUnavailable, "PUBLIC_SOURCE_UNAVAILABLE"
        ):
            self.fetch(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\n{}")

    def test_fixed_length_control(self):
        self.assertEqual(
            self.fetch(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"), {}
        )

    def test_chunked_control(self):
        wire = (
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n"
        )
        self.assertEqual(self.fetch(wire), {})

    def test_close_delimited_control(self):
        self.assertEqual(self.fetch(b"HTTP/1.0 200 OK\r\n\r\n{}"), {})

    def test_oversize_preserves_budget_reason(self):
        with (
            patch.object(live_data, "MAX_BYTES", 2),
            self.assertRaisesRegex(live_data.SourceUnavailable, "SOURCE_BYTE_BUDGET"),
        ):
            self.fetch(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\n{}  ")


if __name__ == "__main__":
    unittest.main()
