"""Offline tests for project-scoped, non-destructive Bitwarden rendering."""
import importlib.util
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("brain_render_env", ROOT / "scripts/render_env.py")
render_env = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(render_env)


class RenderEnvTests(unittest.TestCase):
    def test_project_resolution_is_exact_and_unique(self):
        projects = json.dumps([{"id": "a", "name": "other"}, {"id": "b", "name": "brain"}])
        self.assertEqual(render_env.resolve_project_id(projects, "brain"), "b")
        with self.assertRaises(LookupError):
            render_env.resolve_project_id(projects, "missing")
        with self.assertRaises(LookupError):
            render_env.resolve_project_id(json.dumps([{"id": "a", "name": "brain"},
                                                      {"id": "b", "name": "brain"}]), "brain")

    def test_secret_map_cannot_use_other_project(self):
        secrets = [{"key": "K", "value": "other", "projectId": "a"},
                   {"key": "K", "value": "correct", "projectId": "b"}]
        self.assertEqual(render_env.build_secret_map(secrets, "b"), {"K": "correct"})
        with self.assertRaises(ValueError):
            render_env.build_secret_map(secrets)

    def test_missing_and_empty_never_render(self):
        for secrets in ({}, {"K": ""}):
            with self.subTest(secrets=secrets), self.assertRaises(KeyError):
                render_env.render("K=@bws\n", secrets)

    def test_literal_config_passes_through_and_secret_is_quoted(self):
        rendered = render_env.render("# keep\nPORT=8086\nK=@bws\n", {"K": "fake $VALUE # ' \\"})
        self.assertEqual(rendered, "# keep\nPORT=8086\nK='fake $VALUE # \\' \\\\'\n")

    def test_control_characters_and_invalid_names_fail_without_value_in_error(self):
        for value in ("x\nUNEXPECTED=y", "x\rz", "x\x00z"):
            with self.assertRaises(ValueError) as error:
                render_env.render("K=@bws\n", {"K": value})
            self.assertNotIn(value, str(error.exception))
        with self.assertRaises(ValueError):
            render_env.build_secret_map([{"key": "K\nBAD", "value": "x"}])

    def test_shell_failure_preserves_existing_env_and_scopes_to_brain(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            bootstrap = base / "bws.env"
            bootstrap.write_text("BWS_ACCESS_TOKEN=offline-fixture\nBWS_PROJECT_ID=wrong-project\n")
            bootstrap.chmod(0o600)
            fake = base / "bws"
            fake.write_text(
                "#!/usr/bin/env bash\n"
                "if [ \"$1\" = project ]; then\n"
                "  printf '%s\\n' '[{\"id\":\"brain-fixture\",\"name\":\"brain\"}]'\n"
                "elif [ \"$1\" = secret ] && [ \"$3\" = brain-fixture ]; then\n"
                "  printf '[]\\n'\n"
                "else exit 9; fi\n")
            fake.chmod(0o700)
            template = base / "template"
            template.write_text("MCP_AUTH_TOKEN=@bws\n")
            out = base / ".env"
            out.write_text("UNCHANGED=yes\n")
            env = {**os.environ, "BWS_BIN": str(fake), "BWS_ENV_FILE": str(bootstrap),
                   "ENV_TEMPLATE": str(template), "ENV_OUT": str(out),
                   "PROJECT_DIR": str(ROOT), "BWS_PROJECT_NAME": "brain"}
            env.pop("BWS_PROJECT_ID", None)
            result = subprocess.run(["bash", str(ROOT / "scripts/render_env.sh")],
                                    env=env, text=True, capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("MISSING:MCP_AUTH_TOKEN", result.stderr)
            self.assertEqual(out.read_text(), "UNCHANGED=yes\n")
            self.assertNotIn("offline-fixture", result.stdout + result.stderr)
            self.assertFalse(list(base.glob(".env.*")))

    def test_success_is_owner_only_and_preserves_literal_secret(self):
        from dotenv import dotenv_values

        secret = "synthetic $VALUE # quoted ' slash " + chr(92)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            bootstrap = base / "bws.env"
            bootstrap.write_text("BWS_ACCESS_TOKEN=offline-fixture\n")
            bootstrap.chmod(0o600)
            fake = base / "bws"
            fake.write_text(
                f"#!{sys.executable}\nimport json, sys\n"
                "if sys.argv[1:3] == ['project', 'list']:\n"
                "    print(json.dumps([{'id':'p','name':'brain'}]))\n"
                "elif sys.argv[1:4] == ['secret', 'list', 'p']:\n"
                f"    print(json.dumps([{{'projectId':'p','key':'K','value':{secret!r}}}]))\n"
                "else:\n    sys.exit(9)\n")
            fake.chmod(0o700)
            template = base / "template"
            template.write_text("K=@bws\nPORT=8086\n")
            out = base / ".env"
            out.write_text("OLD=yes\n")
            env = {**os.environ, "BWS_BIN": str(fake), "BWS_ENV_FILE": str(bootstrap),
                   "ENV_TEMPLATE": str(template), "ENV_OUT": str(out),
                   "PROJECT_DIR": str(ROOT), "BWS_PROJECT_NAME": "brain"}
            env.pop("BWS_PROJECT_ID", None)
            result = subprocess.run(["bash", str(ROOT / "scripts/render_env.sh")],
                                    env=env, text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
            self.assertEqual(dotenv_values(out, interpolate=False), {"K": secret, "PORT": "8086"})
            self.assertNotIn(secret, result.stdout + result.stderr)
            self.assertNotIn("offline-fixture", result.stdout + result.stderr)
            self.assertFalse(list(base.glob(".env.*")))


if __name__ == "__main__":
    unittest.main()
