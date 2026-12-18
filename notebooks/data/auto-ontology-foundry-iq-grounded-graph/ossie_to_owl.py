"""Convert an NVIDIA Auto Ontology (Ossie) export into Foundry IQ entity-graph inputs.

Outputs, all derived from one Ossie export plus a small alignment file:

* ``wwi-extraction.jsonld``: the restricted schema projection the graph extraction
  consumes (classes, Ossie joins, document relationships). It must pass the
  plugin's ``ontology-consume check``.
* ``wwi-alignment.owl``: rich RDF/XML with the full export, table/primary-key
  annotations and row individuals (``owl:sameAs <urn:wwi:...>``, labels, aliases).
* ``conversion.json``: provenance (source and alignment hashes) and counts.
* optionally a grounding entity list (``id,name,type,aliases``) for
  ``grounding-build plan --file``, so document mentions resolve to the same
  ``urn:wwi:<schema.table>:<key>`` row keys the SQL metrics use.

The extraction projection is a schema, not an entity-resolution result.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote

import yaml

__version__ = "1.1.0"


BASE = "https://example.org/wwi#"
NS = {
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "owl": "http://www.w3.org/2002/07/owl#",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "wwi": BASE,
}
TABLE_CLASSES = {
    "sales.customers": "Customer",
    "sales.buyinggroups": "BuyingGroup",
    "purchasing.suppliers": "Supplier",
    "warehouse.stockitems": "StockItem",
    "sales.orders": "Order",
    "sales.invoices": "Invoice",
}


class AlignmentError(ValueError):
    """The input cannot be converted without guessing its meaning."""


def object_value(value: object, location: str) -> dict:
    if not isinstance(value, dict):
        raise AlignmentError(f"{location} must be an object")
    return value


def text(value: object, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AlignmentError(f"{location} must be a nonempty string")
    return value


def records(value: object, location: str) -> list[dict]:
    if not isinstance(value, list):
        raise AlignmentError(f"{location} must be an array")
    return [object_value(item, location) for item in value]


def strings(value: object, location: str) -> list[str]:
    if not isinstance(value, list):
        raise AlignmentError(f"{location} must be an array")
    return [text(item, location) for item in value]


def local_name(value: str) -> str:
    result = re.sub(r"[^A-Za-z0-9_]", "_", value)
    if not result or not re.match(r"[A-Za-z_]", result):
        result = "_" + result
    return result


def physical_table(value: object) -> str:
    source = text(value, "dataset.source").replace('"', "")
    parts = source.split(".")
    if len(parts) not in (2, 3) or any(
        not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", part) for part in parts
    ):
        raise AlignmentError(f"Unsupported physical table source: {source!r}")
    return ".".join(parts[-2:]).lower()


def physical_column(field: dict) -> str | None:
    """Return the physical column behind a field when its ANSI SQL is a bare identifier."""
    dialects = ((field.get("expression") or {}).get("dialects") or []
                if isinstance(field.get("expression"), dict) else [])
    for dialect in dialects:
        if isinstance(dialect, dict) and dialect.get("dialect") == "ANSI_SQL":
            expression = str(dialect.get("expression", "")).replace('"', "").strip()
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", expression):
                return expression.lower()
    return None


def row_uri(entity: dict) -> str:
    table = text(entity.get("table"), "entity.table")
    if not re.fullmatch(r"[a-z_]+\.[a-z_]+", table):
        raise AlignmentError(f"Invalid entity table: {table!r}")
    key = text(entity.get("key"), "entity.key")
    if not re.fullmatch(r"[1-9][0-9]*", key):
        raise AlignmentError("WWI row keys must be positive decimal integers")
    return f"urn:wwi:{table}:{key}"


DEMO_URI = re.compile(r"urn:demo:[a-z][a-z0-9_-]*:[A-Za-z0-9][A-Za-z0-9_.-]*")


class Conversion(NamedTuple):
    projection: dict
    rdf: ET.Element
    grounding: list[dict]


def build(model: dict, alignment: dict, source_sha256: str) -> tuple[dict, ET.Element]:
    """Backward-compatible entry point: the extraction projection and rich RDF/XML only."""
    result = build_all(model, alignment, source_sha256)
    return result.projection, result.rdf


def build_all(model: dict, alignment: dict, source_sha256: str, *,
              key_aliases: bool = True) -> Conversion:
    """Convert an Ossie export plus alignment into the projection, rich OWL and grounding rows.

    With ``key_aliases`` each WWI row also resolves from its key string (``CustomerID 1``),
    so key-only mentions ground to the same node as names. Canonical URIs aren't added as
    aliases, because the grounding build drops ``<id> rdfs:label <id>`` rows as self-loops.
    Synthetic document entities (``urn:demo:``) ground from their short code and aliases.
    """
    if "semantic_model" in model:
        raise AlignmentError("Legacy semantic_model wrappers are unsupported")
    text(model.get("version"), "model.version")
    model_name = text(model.get("name"), "model.name")
    datasets = records(model.get("datasets"), "model.datasets")
    if not datasets:
        raise AlignmentError("At least one dataset is required")
    nodes: list[dict] = []
    used_names: set[str] = set()

    def declare(name: str, kind: str, label: str, comment: str, **extra: dict) -> None:
        if name.casefold() in used_names:
            raise AlignmentError(f"OWL name collision: {name}")
        used_names.add(name.casefold())
        nodes.append({
            "@id": f"wwi:{name}",
            "@type": f"owl:{kind}",
            "rdfs:label": label,
            "rdfs:comment": comment,
            **extra,
        })

    declare("Ontology", "Ontology", "WWI document alignment",
            f"Model {model_name}; source SHA-256 {source_sha256}. "
            "Schema projection only; not proof of graph extraction or certified SQL.")
    by_dataset: dict[str, tuple[str, str, set[str], list[str]]] = {}
    by_table: dict[str, str] = {}
    for dataset in datasets:
        name = text(dataset.get("name"), "dataset.name")
        if name in by_dataset:
            raise AlignmentError(f"Duplicate dataset: {name}")
        table = physical_table(dataset.get("source"))
        if table in by_table:
            raise AlignmentError(f"Multiple datasets for {table}; choose the intended term explicitly")
        class_name = TABLE_CLASSES.get(table, local_name(name))
        fields = records(dataset.get("fields"), f"{name}.fields")
        field_names = [text(field.get("name"), f"{name}.field.name") for field in fields]
        if len(set(field_names)) != len(field_names):
            raise AlignmentError(f"Duplicate field in {name}")
        physical = {field["name"]: column for field in fields
                    if (column := physical_column(field)) is not None}
        keys = strings(dataset.get("primary_key") or [], f"{name}.primary_key")
        if len(set(keys)) != len(keys) or not set(keys).issubset(field_names):
            raise AlignmentError(f"Invalid primary key for {name}")
        key_columns = [physical.get(key, key) for key in keys]
        context = object_value(dataset.get("ai_context") or {}, f"{name}.ai_context")
        synonyms = strings(context.get("synonyms") or [], f"{name}.synonyms")
        description = dataset.get("description") or ""
        if not isinstance(description, str):
            raise AlignmentError(f"{name}.description must be a string")
        comment = (f"Ossie dataset={name}; source={dataset['source']}; "
                   f"primary_key={','.join(key_columns) or 'unspecified'}. {description}")
        if synonyms:
            comment += " Term synonyms: " + "; ".join(synonyms) + "."
        declare(class_name, "Class", class_name, comment)
        # Joins may cite either the logical field name or its physical column.
        by_dataset[name] = (class_name, table, set(field_names) | set(physical.values()),
                            key_columns)
        by_table[table] = class_name
        if not keys:
            continue
        declare(f"{class_name}_identifier", "DatatypeProperty", f"{class_name} identifier",
                "Canonical row identity, not a semantic term ID. For known WWI tables use "
                f"urn:wwi:{table}:<primary-key value>; do not invent missing keys.",
                **{"rdfs:domain": {"@id": f"wwi:{class_name}"},
                   "rdfs:range": {"@id": "xsd:string"}})
    for class_name in strings(alignment.get("document_classes"), "document_classes"):
        kind = class_name.lower()
        declare(class_name, "Class", class_name,
                "Synthetic document-only concept; identifiers use urn:demo:, not WWI row keys. "
                f"Extract only a specific {kind} that has a code (for example ESC-TS-01 or POL-DELIVERY), "
                f"never a generic or plural mention. Name it by its short code, not by its urn:demo: URI.")
        declare(f"{class_name}_identifier", "DatatypeProperty", f"{class_name} identifier",
                f"Canonical document identity: urn:demo:{kind}:<code>, where <code> is the short code "
                "used as the entity name. Not a WWI row key.",
                **{"rdfs:domain": {"@id": f"wwi:{class_name}"},
                   "rdfs:range": {"@id": "xsd:string"}})
    for relation in records(model.get("relationships", []), "model.relationships"):
        name = text(relation.get("name"), "relationship.name")
        source = text(relation.get("from"), f"{name}.from")
        target = text(relation.get("to"), f"{name}.to")
        if source not in by_dataset or target not in by_dataset:
            raise AlignmentError(f"Unknown relationship endpoint in {name}")
        from_columns = strings(relation.get("from_columns"), f"{name}.from_columns")
        to_columns = strings(relation.get("to_columns"), f"{name}.to_columns")
        if (not from_columns or len(from_columns) != len(to_columns)
                or not set(from_columns).issubset(by_dataset[source][2])
                or not set(to_columns).issubset(by_dataset[target][2])):
            raise AlignmentError(f"Invalid join columns in {name}")
        declare(local_name(name), "ObjectProperty", name,
                f"Ossie join: {source}({','.join(from_columns)}) -> "
                f"{target}({','.join(to_columns)}). No SQL is executed by this converter.",
                **{"rdfs:domain": {"@id": f"wwi:{by_dataset[source][0]}"},
                   "rdfs:range": {"@id": f"wwi:{by_dataset[target][0]}"}})
    classes = {node["@id"].split(":", 1)[1]
               for node in nodes if node["@type"] == "owl:Class"}
    for relation in records(alignment.get("document_relationships"), "document_relationships"):
        domain = text(relation.get("domain"), "document relationship.domain")
        range_name = text(relation.get("range"), "document relationship.range")
        if domain not in classes or range_name not in classes:
            raise AlignmentError(f"Unknown document relationship endpoint: {domain}, {range_name}")
        name = text(relation.get("name"), "document relationship.name")
        declare(local_name(name), "ObjectProperty", name,
                "Synthetic corpus relationship; evidence must cite its source document.",
                **{"rdfs:domain": {"@id": f"wwi:{domain}"},
                   "rdfs:range": {"@id": f"wwi:{range_name}"}})

    for prefix, uri in NS.items():
        ET.register_namespace(prefix, uri)
    root = ET.Element(f"{{{NS['rdf']}}}RDF")

    def expand(compact: str) -> str:
        prefix, suffix = compact.split(":", 1)
        return NS[prefix] + suffix

    def tag(compact: str) -> str:
        prefix, suffix = compact.split(":", 1)
        return f"{{{NS[prefix]}}}{suffix}"

    for node in nodes:
        element = ET.SubElement(root, tag(node["@type"]),
                                {f"{{{NS['rdf']}}}about": expand(node["@id"])})
        for predicate, value in node.items():
            if predicate.startswith("@"):
                continue
            child = ET.SubElement(element, tag(predicate))
            if isinstance(value, dict):
                child.set(f"{{{NS['rdf']}}}resource", expand(value["@id"]))
            else:
                child.text = value
    for name in ("sourceTable", "primaryKeyColumn"):
        ET.SubElement(root, f"{{{NS['owl']}}}AnnotationProperty",
                      {f"{{{NS['rdf']}}}about": BASE + name})
    for class_name, table, _, keys in by_dataset.values():
        element = ET.SubElement(root, f"{{{NS['rdf']}}}Description",
                                {f"{{{NS['rdf']}}}about": BASE + class_name})
        ET.SubElement(element, f"{{{BASE}}}sourceTable").text = table
        for key in keys:
            ET.SubElement(element, f"{{{BASE}}}primaryKeyColumn").text = key
    seen_rows: set[str] = set()
    seen_aliases: dict[tuple[str, str], str] = {}
    grounding: list[dict] = []
    key_labels = object_value(alignment.get("key_labels") or {}, "key_labels")

    def claim(class_name: str, uri: str, names: list[str]) -> None:
        for alias in names:
            if "|" in alias or ";" in alias:
                raise AlignmentError(f"Alias may not contain '|' or ';': {alias}")
            alias_key = (class_name, alias.casefold())
            if alias_key in seen_aliases and seen_aliases[alias_key] != uri:
                raise AlignmentError(f"Ambiguous {class_name} alias: {alias}")
            seen_aliases[alias_key] = uri

    def individual(uri: str, class_name: str, label: str, aliases: list[str], about: str) -> ET.Element:
        element = ET.SubElement(root, f"{{{NS['owl']}}}NamedIndividual", {f"{{{NS['rdf']}}}about": about})
        ET.SubElement(element, f"{{{NS['rdf']}}}type", {f"{{{NS['rdf']}}}resource": BASE + class_name})
        ET.SubElement(element, f"{{{NS['rdfs']}}}label").text = label
        for alias in aliases:
            ET.SubElement(element, f"{{{NS['skos']}}}altLabel").text = alias
        return element

    for entity in records(alignment.get("entities"), "alignment.entities"):
        uri = row_uri(entity)
        class_name = text(entity.get("class"), "entity.class")
        if by_table.get(entity["table"]) != class_name:
            raise AlignmentError(f"Entity class/table mismatch: {uri}")
        dataset_info = next(info for info in by_dataset.values() if info[1] == entity["table"])
        key_column = text(entity.get("key_column"), "entity.key_column")
        if dataset_info[3] != [key_column]:
            raise AlignmentError(f"Expected a single matching primary key for {uri}")
        if uri in seen_rows:
            raise AlignmentError(f"Duplicate row identity: {uri}")
        seen_rows.add(uri)
        label = text(entity.get("label"), "entity.label")
        aliases = strings(entity.get("aliases", []), "entity.aliases")
        if key_aliases:
            key_label = text(key_labels.get(class_name, f"{class_name}ID"), f"key_labels.{class_name}")
            aliases = [*aliases, f"{key_label} {entity['key']}"]
        claim(class_name, uri, [label, *aliases])
        element = individual(uri, class_name, label, aliases, BASE + "entity/" + quote(uri, safe=""))
        ET.SubElement(element, f"{{{NS['owl']}}}sameAs", {f"{{{NS['rdf']}}}resource": uri})
        ET.SubElement(element, f"{{{BASE}}}{class_name}_identifier").text = uri
        grounding.append({"id": uri, "name": label, "type": class_name, "aliases": aliases})
    document_classes = set(strings(alignment.get("document_classes"), "document_classes"))
    for entity in records(alignment.get("document_entities") or [], "alignment.document_entities"):
        uri = text(entity.get("id"), "document_entity.id")
        if not DEMO_URI.fullmatch(uri):
            raise AlignmentError(f"Document entity ids must be urn:demo:<kind>:<code>: {uri}")
        class_name = text(entity.get("class"), "document_entity.class")
        if class_name not in document_classes:
            raise AlignmentError(f"Document entity class is not a document class: {class_name}")
        if uri in seen_rows:
            raise AlignmentError(f"Duplicate row identity: {uri}")
        seen_rows.add(uri)
        label = text(entity.get("label"), "document_entity.label")
        aliases = strings(entity.get("aliases", []), "document_entity.aliases")
        claim(class_name, uri, [label, *aliases])
        individual(uri, class_name, label, aliases, BASE + "entity/" + quote(uri, safe=""))
        grounding.append({"id": uri, "name": label, "type": class_name, "aliases": aliases})
    core = set(TABLE_CLASSES.values()) | document_classes
    return Conversion(extraction_projection(nodes, source_sha256, core), root, grounding)


def grounding_csv(rows: list[dict]) -> str:
    """Render the plugin's entity-list format: id,name,type,aliases (aliases split on '|')."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["id", "name", "type", "aliases"])
    for row in rows:
        writer.writerow([row["id"], row["name"], row["type"], "|".join(row["aliases"])])
    return buffer.getvalue()


def extraction_projection(nodes: list[dict], source_sha256: str, core: set[str]) -> dict:
    """Mirror the graph plugin's canonical JSON-LD writer (ontology_core.jsonld_write).

    The profile allows only the owl/rdfs/xsd prefixes, a '#'-terminated base IRI, a
    header carrying only owl:versionInfo, and labels equal to the term name. Only the
    core WWI/document classes and properties between them are projected, so audit and
    archive tables in a full export don't become extraction targets.
    """
    def full(value: str) -> str:
        return BASE + value[4:] if value.startswith("wwi:") else NS["xsd"] + value[4:]

    def in_scope(node: dict) -> bool:
        ends = [node[key]["@id"] for key in ("rdfs:domain", "rdfs:range") if key in node]
        ends = [end[4:] for end in ends if end.startswith("wwi:")]
        if node["@type"] == "owl:Class":
            return node["@id"][4:] in core
        return all(end in core for end in ends)

    graph: list[dict] = [{"@id": BASE, "@type": "owl:Ontology",
                          "owl:versionInfo": f"v1 sha256:{source_sha256}"}]
    for kind in ("owl:Class", "owl:ObjectProperty", "owl:DatatypeProperty"):
        for node in sorted((n for n in nodes if n["@type"] == kind and in_scope(n)),
                           key=lambda n: n["@id"]):
            name = node["@id"][4:]
            item = {"@id": BASE + name, "@type": kind, "rdfs:label": name,
                    "rdfs:comment": " ".join(node["rdfs:comment"].split())}
            for key in ("rdfs:domain", "rdfs:range"):
                if key in node:
                    item[key] = {"@id": full(node[key]["@id"])}
            graph.append(item)
    return {"@context": {prefix: NS[prefix] for prefix in ("owl", "rdfs", "xsd")},
            "@graph": graph}


def write_outputs(result: Conversion, metadata: dict, output_dir: Path, grounding_path: Path | None) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    ET.indent(result.rdf, space="  ")
    ET.ElementTree(result.rdf).write(output_dir / "wwi-alignment.owl", encoding="utf-8", xml_declaration=True)
    # The plugin's ontology profile requires these exact canonical bytes (compact, sorted, LF).
    (output_dir / "wwi-extraction.jsonld").write_bytes((
        json.dumps(result.projection, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n").encode("utf-8"))
    (output_dir / "conversion.json").write_bytes((json.dumps(metadata, indent=2) + "\n").encode("utf-8"))
    if grounding_path is not None:
        grounding_path.parent.mkdir(parents=True, exist_ok=True)
        grounding_path.write_bytes(grounding_csv(result.grounding).encode("utf-8"))


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ossie_to_owl.py",
        description="Convert an NVIDIA Auto Ontology (Ossie) export into Foundry IQ entity-graph inputs: "
                    "an extraction ontology (JSON-LD), rich OWL, provenance and a grounding entity list.",
        epilog="Example: python ossie_to_owl.py ossie-export.yaml --output-dir ontology "
               "--grounding-csv grounding/wwi-entities.csv")
    parser.add_argument("input", type=Path, help="Ossie export (YAML or JSON)")
    parser.add_argument("--alignment", type=Path, default=Path(__file__).with_name("alignment.json"),
                        help="row identities, aliases and document-only classes (default: alignment.json)")
    parser.add_argument("--output-dir", type=Path, help="write wwi-extraction.jsonld, wwi-alignment.owl, "
                                                       "conversion.json here")
    parser.add_argument("--grounding-csv", type=Path,
                        help="also write the grounding entity list (id,name,type,aliases)")
    parser.add_argument("--no-key-aliases", action="store_true",
                        help="omit '<Class>ID <key>' aliases from grounding rows")
    parser.add_argument("--check", action="store_true", help="validate and print counts; write nothing")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)
    if not args.check and args.output_dir is None:
        parser.error("--output-dir is required unless --check is given")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        source = args.input.read_bytes()
        model = object_value(yaml.safe_load(source), "model")
        alignment_bytes = args.alignment.read_bytes()
        alignment = object_value(json.loads(alignment_bytes.decode("utf-8")), "alignment")
        digest = hashlib.sha256(source).hexdigest()
        result = build_all(model, alignment, digest, key_aliases=not args.no_key_aliases)
        graph = result.projection["@graph"]
        metadata = {
            "status": "generated_offline_not_graph_verified",
            "converter_version": __version__,
            "source_name": args.input.name,
            "source_sha256": digest,
            "source_model": model["name"],
            "alignment_sha256": hashlib.sha256(alignment_bytes).hexdigest(),
            "class_count": sum(n["@type"] == "owl:Class" for n in graph),
            "object_property_count": sum(n["@type"] == "owl:ObjectProperty" for n in graph),
            "row_identity_count": len(alignment["entities"]),
            "alias_count": sum(len(e.get("aliases", [])) for e in alignment["entities"]),
            "document_entity_count": len(alignment.get("document_entities") or []),
            "grounding_row_count": len(result.grounding),
            "grounding_name_count": sum(1 + len(r["aliases"]) for r in result.grounding),
            "key_aliases": not args.no_key_aliases,
            "limitations": [
                "Not a live export unless input is the actual exported file.",
                "Full OWL includes aliases and row individuals; extraction projection does not.",
                "Metrics and computed SQL fields are not converted into executable OWL semantics.",
                "No graph extraction or entity resolution is performed; grounding rows only feed the plugin.",
                "Non-WWI physical sources and ambiguous/multi-table terms require explicit mapping.",
                "Official ontology-consume check must pass before graph ingestion.",
            ],
        }
        # All input validation completes before any output is replaced.
        if not args.check:
            write_outputs(result, metadata, args.output_dir, args.grounding_csv)
    except (OSError, ValueError, yaml.YAMLError) as error:
        print(f"Conversion failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(metadata, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())