import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("enroll_device", ROOT / "scripts/enroll_device.py")
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


class EnrollmentOperatorTests(unittest.TestCase):
    def test_server_origin_is_https_without_credentials_or_redirect_target(self):
        self.assertEqual(module.server_url("https://brain.example.com/"), "https://brain.example.com")
        for value in ("http://brain.example.com", "https://user:pass@brain.example.com",
                      "https://brain.example.com/private", "https://brain.example.com/?token=x",
                      "https://brain.example.com/#secret", "https://brain.example.com:invalid",
                      "https://brain.example.com\n", "https://brain.example.com:0"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                module.server_url(value)

    def test_private_file_permissions_and_symlink_are_enforced(self):
        with tempfile.TemporaryDirectory() as path:
            token = Path(path) / "token"
            token.write_text("fixture\n")
            token.chmod(0o600)
            self.assertEqual(module.private_token(token), "fixture")
            token.chmod(0o644)
            with self.assertRaises(ValueError):
                module.private_token(token)
            link = Path(path) / "link"
            link.symlink_to(token)
            with self.assertRaises(ValueError):
                module.private_token(link)

    def test_invitation_is_private_and_credentials_are_never_printed(self):
        with tempfile.TemporaryDirectory() as path:
            out = Path(path) / "invite"
            capture = io.StringIO()
            with patch.object(module.getpass, "getpass", return_value="operator-fixture" * 3), \
                    patch.object(module, "enroll", return_value={"enrollment_token": "device-fixture" * 3}), \
                    patch("sys.stdout", capture):
                rc = module.main(["--server", "https://brain.example.com", "--label", "laptop",
                                  "--project", "personal-tools", "--out", str(out)])
            self.assertEqual(rc, 0)
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
            self.assertEqual(out.read_text(), "device-fixture" * 3 + "\n")
            self.assertNotIn("operator-fixture", capture.getvalue())
            self.assertNotIn("device-fixture", capture.getvalue())

    def test_existing_invitation_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as path:
            out = Path(path) / "invite"
            out.write_text("existing")
            with patch.object(module, "enroll") as request, patch("sys.stderr", io.StringIO()):
                rc = module.main(["--server", "https://brain.example.com", "--label", "laptop",
                                  "--project", "personal-tools", "--out", str(out)])
            self.assertEqual(rc, 1)
            request.assert_not_called()
            self.assertEqual(out.read_text(), "existing")

    def test_invitation_cannot_be_created_inside_a_repository(self):
        with tempfile.TemporaryDirectory() as path:
            repo = Path(path)
            (repo / ".git").mkdir()
            out = repo / "invite"
            with patch.object(module, "enroll") as request, patch("sys.stderr", io.StringIO()):
                rc = module.main(["--server", "https://brain.example.com", "--label", "laptop",
                                  "--project", "personal-tools", "--out", str(out)])
            self.assertEqual(rc, 1)
            request.assert_not_called()
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
