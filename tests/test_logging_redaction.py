import logging
import unittest

from app.core.logging import EventFormatter


class RedactionTests(unittest.TestCase):
    def test_redacts_secret_assignment_in_message(self):
        record = logging.LogRecord("app.test", logging.WARNING, __file__, 1,
                                   "otp=123456 token=abc", None, None)
        line = EventFormatter().format(record)
        self.assertNotIn("123456", line)
        self.assertNotIn("abc", line)

    def test_redacts_secret_extra_fields(self):
        record = logging.LogRecord("app.test", logging.WARNING, __file__, 1, "dependency_event", None, None)
        record.otp = "123456"
        record.access_token = "secret-token"
        line = EventFormatter().format(record)
        self.assertNotIn("123456", line)
        self.assertNotIn("secret-token", line)


if __name__ == "__main__":
    unittest.main()
