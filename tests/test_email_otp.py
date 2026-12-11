import unittest

from app.email.otp import extract_otp


class ExtractOtpTests(unittest.TestCase):
    def test_extract(self):
        self.assertEqual(extract_otp("Your code is 123456"), "123456")
        self.assertIsNone(extract_otp("no code"))


if __name__ == "__main__":
    unittest.main()
