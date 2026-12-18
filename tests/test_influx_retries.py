import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch
from zoneinfo import ZoneInfo

import requests

from screentime.config import Settings, load_settings
from screentime.influx import _Client


def response(status):
    return Mock(status_code=status, headers={}, text="")


class TestInfluxRetries(TestCase):
    def setUp(self):
        self.post = self.enterContext(patch("screentime.influx.requests.post"))
        self.sleep = self.enterContext(patch("screentime.influx.sleep"))
        self.client = _Client(Settings(Path("unused"), ZoneInfo("UTC")))

    def test_retry_only_failed_batch(self):
        self.post.side_effect = [
            response(204),
            response(500),
            requests.ReadTimeout(),
            requests.ConnectionError(),
            response(204),
        ]
        assert self.client.write(["a x=1i 1", "a x=2i 2"], 1) == 2
        calls = self.post.call_args_list
        assert calls[0].kwargs["timeout"] == (30, 30)
        assert calls[0] != calls[1]
        assert calls[1:] == [calls[1]] * 4
        assert self.sleep.call_args_list == [call(2), call(4), call(8)]

    def test_bounded_retries(self):
        self.post.return_value = response(503)
        with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
            self.client.write(["a x=1i 1"], 1)
        assert self.post.call_count == 4

    def test_permanent_error(self):
        self.post.return_value = response(401)
        with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
            self.client.write(["a x=1i 1"], 1)
        self.sleep.assert_not_called()

    def test_server_backoff(self):
        reply = response(429)
        reply.headers = {"Retry-After": "120"}
        self.post.return_value = reply
        with self.assertRaisesRegex(RuntimeError, "HTTP 429"):
            self.client.write(["a x=1i 1"], 1)
        self.post.assert_called_once()

    def test_no_delete_retry(self):
        self.post.side_effect = requests.ReadTimeout()
        with self.assertRaises(requests.ReadTimeout):
            self.client.post("delete", "{}", "application/json")
        self.post.assert_called_once()

    def test_timeouts(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            self.enterContext(patch.dict(os.environ, SCREENTIME_CONFIG=str(path)))
            path.write_text(
                "[influx]\nconnect_timeout=1.5\nwrite_timeout=20\ndelete_timeout=90\n"
            )
            self.post.return_value = response(204)
            client = _Client(load_settings())
            client.write(["a x=1i 1"], 1)
            assert self.post.call_args.kwargs["timeout"] == (1.5, 20)
            client.post("delete", "{}", "application/json")
            assert self.post.call_args.kwargs["timeout"] == (1.5, 90)
            for value in ("0", "-1", "true", "nan", "inf"):
                path.write_text(f"[influx]\nwrite_timeout={value}\n")
                with self.assertRaisesRegex(ValueError, "write_timeout"):
                    load_settings()
