"""Public-source guards; fixtures deliberately contain no real credentials."""
import ast
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PublicRepositoryBoundaryTests(unittest.TestCase):
    def test_credential_environment_lookups_have_no_literal_secret_defaults(self):
        failures = []
        for path in list(ROOT.glob("*.py")) + list((ROOT / "domains").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or len(node.args) < 2:
                    continue
                if not isinstance(node.func, ast.Attribute) or node.func.attr not in ("get", "getenv"):
                    continue
                key, fallback = node.args[:2]
                if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                    continue
                if not re.search(r"(?:TOKEN|PASSWORD|PASSPHRASE|SECRET|API_KEY)$", key.value):
                    continue
                if isinstance(fallback, ast.Constant) and fallback.value not in ("", None):
                    failures.append(f"{path.relative_to(ROOT)}:{node.lineno}:{key.value}")
        self.assertEqual(failures, [], "Credential fallback locations: " + ", ".join(failures))

    def test_template_credentials_are_only_sentinels_or_empty(self):
        for line in (ROOT / ".env.template").read_text().splitlines():
            if "=" not in line or line.lstrip().startswith("#"):
                continue
            key, value = line.split("=", 1)
            if re.search(r"(?:TOKEN|PASSWORD|PASSPHRASE|SECRET|API_KEY)$", key.strip()):
                self.assertIn(value.strip(), ("", "@bws"), key.strip())

    def test_image_never_bakes_in_runtime_data_or_environment(self):
        dockerfile = (ROOT / "Dockerfile").read_text()
        self.assertNotRegex(dockerfile, r"(?im)^COPY\s+(?:data[ /]|\.env)")
        self.assertNotRegex(dockerfile, r"(?im)^COPY\s+\.\s")
        ignored = (ROOT / ".gitignore").read_text().splitlines()
        for path in ("data/", "private/", ".env", "*.bak", "*.sqlite*"):
            self.assertIn(path, ignored)
        self.assertIn("**/data/", (ROOT / ".dockerignore").read_text().splitlines())


if __name__ == "__main__":
    unittest.main()
