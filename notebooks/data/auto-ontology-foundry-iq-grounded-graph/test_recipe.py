"""Offline tests for the Auto Ontology + Foundry IQ recipe. No Azure calls.

Run from this folder: python -m unittest -v test_recipe.py
Requires PyYAML (requirements.txt).
"""

import contextlib
import copy
import csv
import hashlib
import io
import json
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from ossie_to_owl import AlignmentError, BASE, NS, build, build_all, grounding_csv, main


HERE = Path(__file__).resolve().parent
SLUG = HERE.name
FIXTURE = HERE / "fixtures" / "wwi-draft.json"
CORPUS = HERE / "corpus-names"
NOTEBOOK_PATH = HERE.parents[1] / f"{SLUG}.ipynb"

class ConversionTests(unittest.TestCase):
    def setUp(self):
        self.source = FIXTURE.read_bytes()
        self.model = json.loads(self.source)
        self.alignment = json.loads((HERE / "alignment.json").read_text(encoding="utf-8"))

    def convert(self):
        return build(self.model, self.alignment, hashlib.sha256(self.source).hexdigest())

    def test_row_identity_and_aliases_survive_only_in_rich_output(self):
        projection, root = self.convert()
        individuals = root.findall("owl:NamedIndividual", NS)
        tailspin = next(node for node in individuals
                        if node.find("owl:sameAs", NS).get(f"{{{NS['rdf']}}}resource")
                        == "urn:wwi:sales.customers:1")
        self.assertIn("Tailspin", [n.text for n in tailspin.findall("skos:altLabel", NS)])
        self.assertEqual(tailspin.find("wwi:Customer_identifier", NS).text,
                         "urn:wwi:sales.customers:1")
        self.assertNotIn("owl:sameAs", json.dumps(projection))
        sources = root.findall("rdf:Description/wwi:sourceTable", NS)
        self.assertIn("sales.customers", [node.text for node in sources])

    def test_dangling_join_is_rejected(self):
        self.model["relationships"][0]["to"] = "missing"
        with self.assertRaisesRegex(AlignmentError, "endpoint"):
            self.convert()

    def test_wrong_join_column_is_rejected(self):
        self.model["relationships"][0]["from_columns"] = ["not_a_column"]
        with self.assertRaisesRegex(AlignmentError, "join columns"):
            self.convert()

    def test_name_normalization_collision_is_rejected(self):
        self.model["relationships"].append({
            "name": "belongs-to-buying-group", "from": "customer", "to": "buying_group",
            "from_columns": ["buyinggroupid"], "to_columns": ["buyinggroupid"],
        })
        with self.assertRaisesRegex(AlignmentError, "collision"):
            self.convert()

    def test_wrong_row_key_column_is_rejected(self):
        self.alignment["entities"][0]["key_column"] = "buyinggroupid"
        with self.assertRaisesRegex(AlignmentError, "primary key"):
            self.convert()

    def test_duplicate_row_and_conflicting_alias_are_rejected(self):
        original = copy.deepcopy(self.alignment)
        self.alignment["entities"].append(copy.deepcopy(self.alignment["entities"][0]))
        with self.assertRaisesRegex(AlignmentError, "Duplicate row"):
            self.convert()
        self.alignment = original
        self.alignment["entities"][1]["aliases"].append("tailspin")
        with self.assertRaisesRegex(AlignmentError, "Ambiguous Customer alias"):
            self.convert()

    def test_dataset_rename_preserves_physical_wwi_class_and_identity(self):
        self.model["datasets"][0]["name"] = "customer_account"
        for relation in self.model["relationships"]:
            for endpoint in ("from", "to"):
                if relation[endpoint] == "customer":
                    relation[endpoint] = "customer_account"
        projection, root = self.convert()
        self.assertIn(BASE + "Customer",
                      [node["@id"] for node in projection["@graph"]])
        self.assertTrue(root.findall("owl:NamedIndividual", NS))

    def test_rich_owl_serializes_to_well_formed_rdf_xml(self):
        _, root = self.convert()
        parsed = ET.fromstring(ET.tostring(root))
        self.assertTrue(parsed.findall("owl:Class", NS))

    def test_real_export_shape_logical_keys_and_out_of_scope_datasets(self):
        customer = self.model["datasets"][0]
        for field in customer["fields"]:
            column = field["name"]
            field["name"] = {"customerid": "customer_id"}.get(column, column)
            field["expression"] = {"dialects": [{"dialect": "ANSI_SQL", "expression": column}]}
        customer["primary_key"] = ["customer_id"]
        self.model["datasets"].append({
            "name": "person", "source": "wideworldimporters.application.people",
            "primary_key": None, "fields": [{"name": "personid"}]})
        self.model["relationships"].append({
            "name": "customer_to_person", "from": "customer", "to": "person",
            "from_columns": ["customerid"], "to_columns": ["personid"]})
        projection, root = self.convert()
        tailspin = root.find("owl:NamedIndividual", NS)
        self.assertEqual(tailspin.find("owl:sameAs", NS).get(f"{{{NS['rdf']}}}resource"),
                         "urn:wwi:sales.customers:1")
        projected = [node["@id"] for node in projection["@graph"]]
        self.assertNotIn(BASE + "person", projected)
        self.assertNotIn(BASE + "customer_to_person", projected)
        self.assertIn(BASE + "person", [node.get(f"{{{NS['rdf']}}}about")
                                        for node in root.findall("owl:Class", NS)])

    def test_projection_uses_only_the_fixed_extraction_prefixes(self):
        projection, _ = self.convert()
        self.assertEqual(set(projection["@context"]), {"owl", "rdfs", "xsd"})
        self.assertNotIn('"wwi:', json.dumps(projection))

    def test_incomplete_or_unsupported_export_is_rejected(self):
        self.model["datasets"][0]["source"] = "(select * from sales.customers)"
        with self.assertRaisesRegex(AlignmentError, "Unsupported physical"):
            self.convert()
        self.model = {"semantic_model": {}}
        with self.assertRaisesRegex(AlignmentError, "Legacy"):
            self.convert()


class GroundingTests(unittest.TestCase):
    """Grounding rows feed `grounding-build plan --file`; they bind document names to row keys."""

    def setUp(self):
        self.source = FIXTURE.read_bytes()
        self.model = json.loads(self.source)
        self.alignment = json.loads((HERE / "alignment.json").read_text(encoding="utf-8"))

    def convert(self, **kwargs):
        return build_all(self.model, self.alignment, hashlib.sha256(self.source).hexdigest(), **kwargs)

    def rows(self, **kwargs):
        return {row["id"]: row for row in self.convert(**kwargs).grounding}

    def test_key_string_aliases_ground_key_only_mentions(self):
        rows = self.rows()
        self.assertIn("CustomerID 401", rows["urn:wwi:sales.customers:401"]["aliases"])
        self.assertIn("StockItemID 4", rows["urn:wwi:warehouse.stockitems:4"]["aliases"])
        self.assertIn("SupplierID 12", rows["urn:wwi:purchasing.suppliers:12"]["aliases"])
        without = self.rows(key_aliases=False)
        self.assertNotIn("CustomerID 401", without["urn:wwi:sales.customers:401"]["aliases"])

    def test_document_entities_use_codes_not_uri_self_aliases(self):
        row = self.rows()["urn:demo:escalation:ESC-TS-01"]
        self.assertEqual(row["name"], "ESC-TS-01")
        self.assertEqual(row["type"], "Escalation")
        # A URI alias would be a <id> label <id> self-loop the plugin drops.
        self.assertNotIn(row["id"], [row["name"], *row["aliases"]])

    def test_document_entity_needs_demo_urn_and_document_class(self):
        original = copy.deepcopy(self.alignment)
        self.alignment["document_entities"][0]["id"] = "urn:wwi:sales.orders:1"
        with self.assertRaisesRegex(AlignmentError, "urn:demo"):
            self.convert()
        self.alignment = original
        self.alignment["document_entities"][0]["class"] = "Customer"
        with self.assertRaisesRegex(AlignmentError, "not a document class"):
            self.convert()

    def test_alias_with_csv_list_separator_is_rejected(self):
        self.alignment["entities"][0]["aliases"].append("Tailspin|HQ")
        with self.assertRaisesRegex(AlignmentError, "may not contain"):
            self.convert()

    def test_grounding_csv_round_trips(self):
        result = self.convert()
        parsed = list(csv.DictReader(io.StringIO(grounding_csv(result.grounding))))
        self.assertEqual(len(parsed), len(result.grounding))
        tailspin = next(r for r in parsed if r["id"] == "urn:wwi:sales.customers:1")
        self.assertIn("Tailspin HQ", tailspin["aliases"].split("|"))

    def test_document_classes_get_identifier_property_and_guidance(self):
        graph = self.convert().projection["@graph"]
        ids = {node["@id"]: node for node in graph}
        self.assertEqual(ids[BASE + "Escalation_identifier"]["@type"], "owl:DatatypeProperty")
        self.assertIn("short code", ids[BASE + "Escalation"]["rdfs:comment"])


class CliTests(unittest.TestCase):
    def test_check_validates_without_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                code = main([str(FIXTURE), "--check", "--output-dir", str(out)])
            self.assertEqual(code, 0)
            self.assertFalse(out.exists())
            self.assertIn("grounding", stdout.getvalue())

    def test_writes_all_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, csv_path = Path(tmp) / "out", Path(tmp) / "g" / "entities.csv"
            with contextlib.redirect_stdout(io.StringIO()):
                code = main([str(FIXTURE), "--output-dir", str(out), "--grounding-csv", str(csv_path)])
            self.assertEqual(code, 0)
            for name in ("wwi-extraction.jsonld", "wwi-alignment.owl", "conversion.json"):
                self.assertTrue((out / name).exists(), name)
            self.assertTrue(csv_path.read_text(encoding="utf-8").startswith("id,name,type,aliases"))
            self.assertNotIn(b"\r\n", (out / "wwi-extraction.jsonld").read_bytes())

    def test_bad_alignment_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "alignment.json"
            bad.write_text("[]", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                code = main([str(FIXTURE), "--check", "--alignment", str(bad)])
            self.assertNotEqual(code, 0)
            self.assertIn("Conversion failed", stderr.getvalue())


class CorpusTests(unittest.TestCase):
    def test_manifest_covers_every_document_and_smoke_source(self):
        manifest = json.loads((HERE / "facts-manifest.json").read_text(encoding="utf-8"))
        documented = [entry["file"] for entry in manifest["documents"]]
        self.assertEqual(len(documented), len(set(documented)))
        self.assertEqual(set(documented), {path.name for path in CORPUS.glob("*.md")})
        for case in manifest["smoke_cases"]:
            with self.subTest(case=case["id"]):
                self.assertTrue(set(case["required_sources"]).issubset(documented))

    def test_documents_are_synthetic_and_name_only(self):
        for path in CORPUS.glob("*.md"):
            text = path.read_text(encoding="utf-8")
            with self.subTest(document=path.name):
                self.assertIn("SYNTHETIC DEMO DOCUMENT", text)
                self.assertNotRegex(text, r"urn:(wwi|demo):")
                self.assertNotRegex(text, r"\b(CustomerID|StockItemID|SupplierID|BuyingGroupID) \d+")

    def test_inbox_documents_are_synthetic_and_separate_from_the_slice(self):
        inbox = sorted((HERE / "corpus-inbox").glob("*.md"))
        self.assertEqual(len(inbox), 72)
        for path in inbox:
            text = path.read_text(encoding="utf-8")
            with self.subTest(document=path.name):
                self.assertTrue(text.startswith("SYNTHETIC DEMO DOCUMENT"))
                self.assertNotRegex(text, r"(?i)tailspin|wingtip|phone company|ESC-")

    def test_alias_fixture_keeps_branch_and_buying_group_distinct(self):
        alignment = json.loads((HERE / "alignment.json").read_text(encoding="utf-8"))
        aliases = {
            (entity["class"], alias.casefold()): (entity["table"], entity["key"])
            for entity in alignment["entities"]
            for alias in [entity["label"], *entity["aliases"]]
        }
        self.assertEqual(aliases["Customer", "tailspin hq"], ("sales.customers", "1"))
        self.assertEqual(aliases["Customer", "tailspin sylvanite"], ("sales.customers", "2"))
        self.assertEqual(aliases["BuyingGroup", "tailspin toys"], ("sales.buyinggroups", "1"))
        self.assertNotIn(("Customer", "tailspin toys"), aliases)


class TopicCoverageTests(unittest.TestCase):
    """tools/topic_coverage.py maps staged blobs back to files and counts themes per mode, offline."""

    def test_counts_themes_per_mode(self):
        import sys, types
        from unittest import mock
        stub_cred = types.SimpleNamespace(bearer=lambda scope: "token")
        stubs = {"httpx": types.ModuleType("httpx"), "auth": types.ModuleType("auth")}
        stubs["auth"].credential = lambda: stub_cred
        results = {"none": ["a", "b"], "balanced": ["a", "c", "d"], "diverse": ["c", "d", "e"]}
        names = {"a": "05-tailspin-escalation.md", "b": "delivery-01.md", "c": "quality-02.md",
                 "d": "invoicing-03.md", "e": "pricing-04.md"}

        def post(url, headers, json, timeout):
            mode = json["vectorQueries"][0]["topicGraph"]["kind"]
            value = [{"blob_url": f"https://x/c/{b}.md"} for b in results[mode]]
            return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"value": value})

        stubs["httpx"].post = post
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(sys.modules, stubs):
            sys.path.insert(0, str(HERE / "tools"))
            try:
                sys.modules.pop("topic_coverage", None)
                import topic_coverage
            finally:
                sys.path.pop(0)
            descriptor = Path(tmp) / "d.json"
            descriptor.write_text(json.dumps({"source_provenance": {"staged": {
                f"https://x/c/{k}.md": {"original_uri": f"file:///corpus/{v}"} for k, v in names.items()}}}))
            out = Path(tmp) / "out.json"
            with contextlib.redirect_stdout(io.StringIO()):
                topic_coverage.main(["--endpoint", "https://s", "--index", "i", "--descriptor", str(descriptor), "--out", str(out)])
            summary = json.loads(out.read_text())["summary"]
        self.assertEqual(summary["none"], {"avg_themes_of_7": 2.0, "escalation_slice_present": "6/6"})
        self.assertEqual(summary["diverse"], {"avg_themes_of_7": 3.0, "escalation_slice_present": "0/6"})


class RecipeTests(unittest.TestCase):
    """The notebook's offline steps and quoted numbers match the shipped files."""

    @classmethod
    def setUpClass(cls):
        notebook = json.loads(NOTEBOOK_PATH.read_text(encoding="utf-8"))
        cls.cells = {cell["id"]: "".join(cell["source"]) for cell in notebook["cells"]}
        cls.markdown = "\n".join("".join(c["source"]) for c in notebook["cells"] if c["cell_type"] == "markdown")
        cls.results = json.loads((HERE / "measured-results.json").read_text(encoding="utf-8"))

    @unittest.skipUnless((HERE / "ossie-export.yaml").is_file(), "generate ossie-export.yaml first (see the notebook)")
    def test_real_export_converts_to_the_documented_ontology(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main([str(HERE / "ossie-export.yaml"), "--output-dir", str(Path(tmp) / "ontology"),
                             "--grounding-csv", str(Path(tmp) / "grounding" / "wwi-entities.csv")])
            self.assertEqual(code, 0)
            summary = json.loads(out.getvalue())
        self.assertEqual(summary["class_count"], 8)
        self.assertEqual(summary["object_property_count"], 12)
        self.assertIn("8 classes and 12 relationships", self.markdown)

    def test_quoted_grounding_results_match_saved_results(self):
        comparison = self.results["grounding_comparison_names_only"]
        without, with_ = comparison["without_grounding"], comparison["with_grounding"]
        self.assertEqual(without["graph"]["entities"], 19)
        self.assertEqual((with_["graph"]["entities"], with_["graph"]["entities_grounded_total"]), (13, 13))
        self.assertEqual((with_["graph"]["edges_fully_grounded"], with_["graph"]["relationships"]), (14, 14))
        self.assertEqual(without["graph"]["edges_fully_grounded"], 0)
        self.assertEqual((without["agent_reaches_sql_by_row_id"], with_["agent_reaches_sql_by_row_id"]), ("0/3", "3/3"))

        def correct(side):
            pairs = [value.split("/") for value in side["kb_answers_with_correct_row_id"].values()]
            return sum(int(a) for a, _ in pairs), sum(int(b) for _, b in pairs)

        self.assertEqual(correct(without), (0, 9))
        self.assertEqual(correct(with_), (6, 9))

    def test_quoted_knowledge_base_results_match_saved_results(self):
        kb = self.results["knowledge_base_settings"]
        runs = kb["agent_kb_retrieve_v3"].values()
        self.assertEqual((sum(r["pass"] for r in runs), sum(r["runs"] for r in runs)), (12, 12))
        self.assertTrue(all(r["graph_backed_pass"] == r["pass"] for r in runs))
        self.assertEqual(kb["plugin_default_retrieve_v1"]["plugin-default|multi-hop|names"]["pass"], 0)
        self.assertEqual(kb["mcp_single_call_v3"]["plugin_default_kb"]["multi-hop"]["pass"], 0)
        self.assertEqual(kb["agent_reaches_sql_v3"]["plugin_default_kb"], "2/2")
        self.assertIn("12 of 12", self.markdown)

    def test_quoted_p0_comparison_matches_saved_results(self):
        configs = self.results["p0_comparison"]["configurations"]
        self.assertEqual([c["agent_reaches_sql"] for c in configs.values()], ["0/3", "0/3", "0/3", "3/3"])
        self.assertEqual({c["document_questions_pass"] for c in configs.values()}, {"9/9"})
        self.assertEqual([c["correct_row_id_names"] for c in configs.values()], ["0/6", "3/6", "0/6", "5/6"])
        self.assertIn("| Agent reaches SQL by row ID | **0 of 3** | **0 of 3** | **0 of 3** | **3 of 3** |", self.markdown)
        topics = self.results["topic_graph"]
        self.assertEqual(topics["topics"], 7)
        self.assertIn("| Themes covered, out of 7 (average) | 2.7 | 6.2 | 6.7 |", self.markdown)
        effort = self.results["ontology_effort"]["manual_alignment"]
        self.assertIn(f"{effort['database_rows']} database rows with {effort['aliases']} aliases", self.markdown)

    def test_notebook_follows_forgebook_conventions(self):
        self.assertFalse(next(iter(self.cells.values())).lstrip().startswith("# "))
        for path in re.findall(r"\]\((media/[^)]+)\)", self.markdown):
            with self.subTest(media=path):
                self.assertTrue(path.startswith(f"media/{SLUG}/"))
                self.assertTrue((HERE.parents[1] / path).is_file())

    def test_public_files_hold_no_private_values(self):
        pattern = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
                             r"|subscriptions/|fsunavala|[a-z0-9-]+\.search\.windows\.net", re.I)
        files = [NOTEBOOK_PATH, HERE / "measured-results.json", HERE / "alignment.json",
                 HERE / "facts-manifest.json", *CORPUS.glob("*.md"), *(HERE / "corpus-inbox").glob("*.md"), *(HERE / "tools").glob("*.py")]
        for path in files:
            text = path.read_text(encoding="utf-8").replace("<search>.search.windows.net", "")
            text = text.replace("<svc>.search.windows.net", "")
            with self.subTest(file=path.name):
                self.assertIsNone(pattern.search(text))


if __name__ == "__main__":
    unittest.main()
