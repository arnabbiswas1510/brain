import io
import unittest
from unittest.mock import patch

from scripts import journal_queue


class QueueOperatorCLITests(unittest.TestCase):
    def test_recovery_sends_only_empty_body_not_mutable_metadata(self):
        identity = "a" * 32
        for action in ("retry", "reconcile"):
            with self.subTest(action=action), \
                    patch.object(journal_queue.getpass, "getpass", return_value="operator-fixture" * 3), \
                    patch.object(journal_queue, "operator_request", return_value={"status": "queued"}) as request, \
                    patch("sys.stdout", io.StringIO()) as output:
                self.assertEqual(journal_queue.main([
                    "--server", "https://brain.example.com", action, "--id", identity]), 0)
                request.assert_called_once_with(
                    "https://brain.example.com", "operator-fixture" * 3, "POST",
                    "/journal/v1/admin/notes/" + identity + "/" + action, {})
                self.assertNotIn("operator-fixture", output.getvalue())

    def test_revocation_is_explicit_delete_not_a_queue_mutation(self):
        identity = "b" * 32
        with patch.object(journal_queue.getpass, "getpass", return_value="operator-fixture" * 3), \
                patch.object(journal_queue, "operator_request", return_value={"revoked": True}) as request, \
                patch("sys.stdout", io.StringIO()):
            self.assertEqual(journal_queue.main([
                "--server", "https://brain.example.com", "revoke", "--id", identity]), 0)
        request.assert_called_once_with(
            "https://brain.example.com", "operator-fixture" * 3, "DELETE",
            "/journal/v1/admin/devices/" + identity, None)

    def test_invalid_id_is_rejected_before_credential_prompt_or_network(self):
        with patch.object(journal_queue.getpass, "getpass") as prompt, \
                patch.object(journal_queue, "operator_request") as request, \
                patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            journal_queue.main(["--server", "https://brain.example.com", "retry", "--id", "../elsewhere"])
        prompt.assert_not_called()
        request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
