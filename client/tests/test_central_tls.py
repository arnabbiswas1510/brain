import ssl
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from brain_journal.central import CentralClient
from brain_journal.cli import parser
from brain_journal.config import Config, load_config
from brain_journal.errors import ConfigError


class ExplicitTrustTests(unittest.TestCase):
    def test_default_transport_keeps_existing_system_trust_behavior(self):
        with patch("brain_journal.central.ssl.create_default_context") as context, \
                patch("brain_journal.central.urllib.request.build_opener") as opener:
            CentralClient(Config(central_url="https://brain.example.com"))
        context.assert_not_called()
        self.assertEqual(len(opener.call_args.args), 1)

    def test_explicit_bundle_is_used_without_weakening_tls(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        cfg = Config(central_url="https://brain.example.com", central_ca_file=Path("/private/approved-ca.pem"))
        with patch("brain_journal.central.ssl.create_default_context", return_value=context) as factory, \
                patch("brain_journal.central.urllib.request.HTTPSHandler") as handler, \
                patch("brain_journal.central.urllib.request.build_opener") as opener:
            CentralClient(cfg)
        factory.assert_called_once_with(cafile="/private/approved-ca.pem")
        handler.assert_called_once_with(context=context)
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(len(opener.call_args.args), 2)

    def test_unreadable_or_invalid_bundle_is_explicit_and_never_falls_back(self):
        cfg = Config(central_url="https://brain.example.com", central_ca_file=Path("/private/missing.pem"))
        for error in (FileNotFoundError(), ssl.SSLError("private certificate detail"), ValueError()):
            with self.subTest(error=type(error).__name__), \
                    patch("brain_journal.central.ssl.create_default_context", side_effect=error), \
                    patch("brain_journal.central.urllib.request.build_opener") as opener:
                with self.assertRaises(ConfigError) as caught:
                    CentralClient(cfg)
                self.assertEqual(caught.exception.code, "central_ca_bundle_unavailable")
                self.assertNotIn("private certificate detail", str(caught.exception))
                opener.assert_not_called()

    def test_config_resolves_bundle_path_and_rejects_non_string(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.toml"
            config.write_text('central_ca_file = "trusted.pem"\n')
            self.assertEqual(load_config(config).central_ca_file, (Path(directory) / "trusted.pem").resolve())
            config.write_text("central_ca_file = false\n")
            with self.assertRaises(ConfigError):
                load_config(config)

    def test_setup_accepts_explicit_ca_file(self):
        args = parser().parse_args([
            "central-setup", "--server", "https://brain.example.com",
            "--project", "/tmp/example=personal", "--ca-file", "/private/approved-ca.pem",
        ])
        self.assertEqual(args.ca_file, Path("/private/approved-ca.pem"))


if __name__ == "__main__":
    unittest.main()
