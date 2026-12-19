"""Public-only fixtures: no production profiles, credentials, or legal records."""

import ast
import asyncio
from contextlib import ExitStack
import importlib.util
import json
import os
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
import uuid

import private_config
from domains import estate, family, finance, horoscope

ROOT = Path(__file__).resolve().parents[1]


def load_source(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PublicConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.runtime = ROOT / ".public-config-tests" / uuid.uuid4().hex
        (self.runtime / "private").mkdir(parents=True, mode=0o700)
        self.addCleanup(shutil.rmtree, self.runtime)
        self.stack = self.enterContext(ExitStack())
        for module in (private_config, family, finance):
            self.stack.enter_context(patch.object(module, "DATA_DIR", self.runtime))
        self.stack.enter_context(patch.object(estate, "ESTATE_FILE", self.runtime / "estate_plan.json"))
        self.stack.enter_context(patch.object(estate, "ASSETS_FILE", self.runtime / "assets.json"))
        self.stack.enter_context(patch.object(horoscope, "HOROSCOPE_PATH", self.runtime / "horoscope.html"))
        self.stack.enter_context(patch.object(horoscope, "_chapters_cache", None))
        self.stack.enter_context(patch.object(horoscope, "PREFIX_MAP", {}))

    @classmethod
    def tearDownClass(cls):
        directory = ROOT / ".public-config-tests"
        if directory.exists() and not any(directory.iterdir()):
            directory.rmdir()

    def write_json(self, filename, data):
        path = self.runtime / filename
        path.write_text(json.dumps(data), encoding="utf-8")
        path.chmod(0o600)

    def test_credentials_have_no_default_and_import_does_not_require_token(self):
        with patch.dict(os.environ, {}, clear=True):
            config = load_source("public_config_missing", "config.py")
        self.assertEqual(config.AUTH_TOKEN, "")
        self.assertEqual(config.SIYUAN_TOKEN, "")
        self.assertEqual(config.SIYUAN_NOTEBOOK_ID, "")
        self.assertEqual(config.SIYUAN_FALLBACK_URL, "")

    def test_credentials_are_environment_only(self):
        with patch.dict(os.environ, {
            "MCP_AUTH_TOKEN": "test-only-token-not-a-real-secret",
            "SIYUAN_TOKEN": "test-only-note-token",
            "SIYUAN_NOTEBOOK_ID": "example-notebook",
        }, clear=True):
            config = load_source("public_config_environment", "config.py")
        self.assertEqual(config.AUTH_TOKEN, "test-only-token-not-a-real-secret")
        self.assertEqual(config.SIYUAN_TOKEN, "test-only-note-token")
        self.assertEqual(config.SIYUAN_NOTEBOOK_ID, "example-notebook")

    def test_notes_reuses_environment_only_configuration(self):
        tree = ast.parse((ROOT / "domains/notes.py").read_text())
        imports = {
            alias.name for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.module == "config"
            for alias in node.names
        }
        self.assertTrue({"SIYUAN_TOKEN", "SIYUAN_URL", "SIYUAN_NOTEBOOK_ID"} <= imports)
        for node in tree.body:
            if isinstance(node, ast.Assign):
                self.assertFalse(any(
                    isinstance(target, ast.Name) and target.id == "SIYUAN_TOKEN"
                    for target in node.targets
                ))

    def test_notes_without_credentials_does_not_attempt_network_access(self):
        from domains import notes
        with patch.object(notes, "SIYUAN_TOKEN", ""), patch.object(
            notes.urllib.request, "urlopen",
        ) as network:
            with self.assertRaisesRegex(RuntimeError, "not configured"):
                notes._siyuan_request("/api/example", {})
        network.assert_not_called()

    def test_missing_private_data_is_explicit_and_cannot_create_family_details(self):
        self.assertEqual(family.family_get_overview(), "Family data is not configured.")
        self.assertEqual(family.family_get_member_profile(""), "Family data is not configured.")
        self.assertEqual(finance.finance_get_summary(), "Financial data is not configured.")
        self.assertIn("not configured", estate.estate_get_overview())
        self.assertIn("not configured", estate.compile_legal_document("will_primary"))
        self.assertIn("error", estate.estate_propose_change("trust", "Example", {}))
        self.assertIn("error", horoscope.horoscope_list_family())
        self.assertFalse((self.runtime / "estate_plan.json").exists())

    def test_malformed_private_data_does_not_return_exception_content(self):
        path = self.runtime / "family.json"
        path.write_text('{"private-sentinel-example": broken}', encoding="utf-8")
        result = family.family_get_overview()
        self.assertIn("could not be loaded", result)
        self.assertNotIn("private-sentinel-example", result)
        self.assertNotIn(str(self.runtime), result)

    def test_fake_profile_and_family_data_are_used_instead_of_source_defaults(self):
        self.write_json("family.json", {
            "family_name": "Example household",
            "members": {"alex": {"full_name": "Alex Example", "relationship": "adult"}},
        })
        self.assertIn("Alex Example", family.family_get_overview())
        self.assertEqual(family.family_get_member_profile(""), "A member name is required.")
        self.assertIn("Updated profile", family.family_add_note("alex", "Example note"))
        catalog = {"family_members": [{"name": "Alex Example", "key": "alex"}]}
        self.write_json("private/profile.json", {
            "horoscope_prefixes": {"alex": "a"},
            "horoscope_catalog": catalog,
        })
        runtime_horoscope = load_source("fake_horoscope", "domains/horoscope.py")
        self.assertEqual(runtime_horoscope.PREFIX_MAP, {"alex": "a"})
        self.assertEqual(runtime_horoscope.horoscope_list_family(), catalog)

    def test_private_templates_preserve_values_and_formatting(self):
        self.write_json("private/example_strings.json", {
            "document": "Recipient: {name}; amount: {amount:.2f}; literal {{braces}}",
        })
        self.assertEqual(
            private_config.render_private_template(
                "example", "document", name="Alex Example", amount=12.5,
            ),
            "Recipient: Alex Example; amount: 12.50; literal {braces}",
        )
        with self.assertRaises(private_config.PrivateConfigurationError):
            private_config.render_private_template("example", "document", name="Alex Example")

    def test_path_escape_and_invalid_configuration_are_not_read(self):
        self.assertEqual(private_config.load_private_json("../family.json"), {})
        self.assertEqual(private_config.read_private_text("../family.json"), "")
        self.write_json("private/profile.json", ["not-a-profile"])
        self.assertEqual(private_config.private_profile(), {})

    def test_fake_legal_template_renders_current_plan_and_private_alias(self):
        tree = ast.parse((ROOT / "domains/estate.py").read_text())
        keys = {
            node.args[1].value for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in ("private_text", "render_private_template")
            and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)
        }
        strings = {key: f"unused-{key}" for key in keys}
        strings.update({
            "text_0031": "version", "text_0032": "jurisdiction",
            "text_0033": "county", "text_0034": "Example County",
            "text_0035": "trust", "text_0036": "guardians",
            "text_0037": "fiduciaries", "text_0038": "memo",
            "text_0044": "milestones",
            "text_0062": "private-will-a", "text_0065": "private-will-a",
            "text_0066": "Alex Example", "text_0068": "Alex",
            "text_0070": "[private birth date]", "text_0074": "Morgan Example",
            "text_0085": "Will: {field_0}; DOB: {field_5}; spouse: {field_7}; version: {field_2}",
        })
        self.write_json("private/estate_strings.json", strings)
        self.write_json("private/profile.json", {"document_aliases": {"will_primary": "private-will-a"}})
        self.write_json("estate_plan.json", {"version": 7, "jurisdiction": {"county": "Example County"}})
        self.assertEqual(
            estate.compile_legal_document("will_primary"),
            "Will: Alex Example; DOB: [private birth date]; spouse: Morgan Example; version: 7",
        )

    def test_templates_alone_do_not_fabricate_an_estate_plan(self):
        self.write_json("private/estate_strings.json", {"example": "Example"})
        self.assertEqual(estate.compile_legal_document("trust"), "Estate data is not configured.")
        self.assertEqual(
            estate.mark_notarized("Alex Example", "Example reference"),
            {"error": "Estate data is not configured."},
        )
        self.assertFalse((self.runtime / "estate_plan.json").exists())

    def test_bequest_recipients_resolve_from_private_defaults(self):
        self.write_json("private/estate_strings.json", {"example": "Example"})
        self.write_json("estate_plan.json", {"version": 1, "pending_proposals": []})
        self.write_json("private/profile.json", {
            "bequest_defaults": {
                "primary_recipient": "Alex Example",
                "contingent_recipient": "Morgan Example",
            },
        })
        proposed = {"add_bequest": {"item": "Example item", "primary_recipient": ""}}
        with patch.object(estate, "private_text", return_value="Example"), patch.object(
            estate, "render_private_template", return_value="Example approval message",
        ):
            result = estate.estate_propose_change("dynamic_memorandum", "Example", proposed)
        self.assertEqual(result["status"], "PENDING_PASSKEY_APPROVAL")
        saved = json.loads((self.runtime / "estate_plan.json").read_text())
        bequest = saved["pending_proposals"][0]["proposed_changes"]["add_bequest"]
        self.assertEqual(bequest["primary_recipient"], "Alex Example")
        self.assertEqual(bequest["contingent_recipient"], "Morgan Example")
        self.assertEqual(proposed["add_bequest"]["primary_recipient"], "")

    def test_bequest_missing_primary_recipient_does_not_write(self):
        self.write_json("private/estate_strings.json", {"example": "Example"})
        initial = {"version": 1, "pending_proposals": []}
        self.write_json("estate_plan.json", initial)
        result = estate.estate_propose_change(
            "dynamic_memorandum", "Example", {"add_bequest": {"item": "Example item"}},
        )
        self.assertIn("primary recipient is required", result["error"])
        self.assertEqual(json.loads((self.runtime / "estate_plan.json").read_text()), initial)

    def test_living_will_subjects_require_unambiguous_private_aliases(self):
        self.assertIsNone(private_config.resolve_living_will_subject("primary"))
        self.write_json("private/profile.json", {
            "living_will_subjects": {
                "primary": {
                    "aliases": ["Alex", "Alex Example"],
                    "section": "living_will_a", "label": "Alex Example",
                },
                "partner": {
                    "aliases": ["Morgan", "Morgan Example"],
                    "section": "living_will_b", "label": "Morgan Example",
                },
            },
        })
        expected = {"section": "living_will_a", "label": "Alex Example"}
        self.assertEqual(private_config.resolve_living_will_subject("PRIMARY"), expected)
        self.assertEqual(private_config.resolve_living_will_subject("Alex Example"), expected)
        self.assertIsNone(private_config.resolve_living_will_subject("Unknown Example"))
        self.assertIsNone(private_config.resolve_living_will_subject("Alex and Morgan"))
        self.assertIsNone(private_config.resolve_living_will_subject(""))

    def test_bequest_wrapper_resolves_defaults_but_preserves_explicit_recipient(self):
        self.write_json("private/profile.json", {
            "bequest_defaults": {
                "primary_recipient": "Alex Example", "contingent_recipient": "Morgan Example",
            },
        })
        with patch.object(estate, "estate_propose_change", return_value={"status": "example"}) as propose:
            estate.estate_propose_bequest("Example item", primary_recipient="Casey Example", notes="Example note")
        payload = propose.call_args.kwargs
        self.assertEqual(payload["section"], "dynamic_memorandum")
        self.assertEqual(payload["proposed_changes"]["add_bequest"], {
            "item": "Example item", "primary_recipient": "Casey Example",
            "contingent_recipient": "Morgan Example", "notes": "Example note",
        })
        self.assertIn("Casey Example", payload["summary"])

    def test_living_will_wrapper_routes_only_configured_subjects(self):
        with patch.object(estate, "estate_propose_change") as propose:
            self.assertIn("error", estate.estate_propose_living_will_update("unknown"))
            propose.assert_not_called()
        self.write_json("private/profile.json", {
            "living_will_subjects": {"primary": {
                "aliases": ["Alex"], "section": "living_will_a", "label": "Alex Example",
            }},
        })
        with patch.object(estate, "estate_propose_change", return_value={"status": "example"}) as propose:
            estate.estate_propose_living_will_update("Alex", organ_donation="Example instruction")
        payload = propose.call_args.kwargs
        self.assertEqual(payload["section"], "living_will_a")
        self.assertEqual(payload["proposed_changes"], {"organ_donation": "Example instruction"})
        self.assertIn("Alex Example", payload["summary"])

    def test_missing_estate_portal_returns_not_configured(self):
        portal = load_source("public_estate_portal", "estate_portal.py")
        self.assertEqual(portal.AUTHORIZED_EDITORS, {})
        response = asyncio.run(portal.index_page(None))
        self.assertEqual(response.status_code, 503)
        self.assertIn(b"not configured", response.body)

    def test_portal_source_contains_no_embedded_personal_html(self):
        for filename in ("estate_portal.py", "tax_portal.py"):
            tree = ast.parse((ROOT / filename).read_text())
            assignment = next(
                node for node in tree.body if isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == "PORTAL_HTML" for target in node.targets)
            )
            self.assertIsInstance(assignment.value, ast.Call)
            self.assertEqual(assignment.value.func.id, "read_private_text")

    @unittest.skipUnless(importlib.util.find_spec("bs4"), "Project dependency beautifulsoup4 is not installed")
    def test_tax_reads_private_html_and_reports_missing_data(self):
        from domains import tax
        with patch.object(tax, "TAX_FILE", self.runtime / "tax_data.json"), patch.object(
            tax, "TAX_PORTAL_FILE", self.runtime / "private/tax_portal.html",
        ):
            self.assertIn("error", tax.load_tax_data())
            self.assertIn("not configured", tax.tax_get_overview())
            self.assertIn("not configured", tax.tax_get_portal_section())
            html = '<section id="example"><h2>Example household</h2></section>'
            (self.runtime / "private/tax_portal.html").write_text(html, encoding="utf-8")
            self.assertEqual(tax._extract_portal_html(), html)


if __name__ == "__main__":
    unittest.main()
