import hmac
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from backend.auth import verify_init_data, create_session_token, read_session_token


class AuthTest(unittest.TestCase):
    @patch.dict("os.environ", BOT_TOKEN="test")
    def test_signature(self):
        data = {"auth_date": str(int(time.time())), "user": '{"id":7,"name":"Ира"}'}
        key = hmac.digest(b"WebAppData", b"test", "sha256")
        message = "\n".join(f"{k}={v}" for k, v in data.items())
        data["hash"] = hmac.digest(key, message.encode(), "sha256").hex()
        raw = urlencode(data)
        self.assertTrue(verify_init_data(raw))
        self.assertFalse(verify_init_data(raw + "&user=1"))
        self.assertFalse(verify_init_data(raw.replace("7", "8") + "&extra=1"))
        with patch("time.time", return_value=time.time() + 3700):
            self.assertFalse(verify_init_data(raw))

    def test_session(self):
        token = create_session_token(7, "client")
        self.assertEqual(read_session_token(token)["uid"], 7)
        self.assertIsNone(read_session_token(token + "x"))
