#!/usr/bin/env python3
"""Build the Kraken UK customer GraphQL catalogue without account credentials.

Install requests and lxml to run this generator. It requests only GraphQL
introspection and public reference HTML, never a Kraken operation or mutation.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import threading
import time
from urllib.parse import urljoin

from lxml import html
import requests


REFERENCE = "https://developer.oegb-kraken.energy/graphql/reference/"
GRAPHQL = "https://api.oegb-kraken.energy/v1/graphql/"
ROOT_TYPES = {"query": ("queryType", "queries"), "mutation": ("mutationType", "mutations")}
VIEWERS = ("Customer", "Partner User", "Third party")
SELECTABLE_TYPES = {"OBJECT", "INTERFACE", "UNION"}
DETAIL_START = b'<section class="primary-pane">'
SITE_VERSION = re.compile(rb'API Site Version:\s*<span[^>]*>(\d+)</span>')
VIEWER_ICON = re.compile(r"/(?:check|cross)\.[0-9a-f]+\.svg$")
REPO = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = REPO / "custom_components/octopus_energy/api_client/customer_graphql_catalog.json"
LOCAL = threading.local()


def retrieve(url: str, *, introspection: str | None = None) -> bytes:
    if not hasattr(LOCAL, "session"):
        LOCAL.session = requests.Session()
    for attempt in range(6):
        try:
            if introspection is None:
                response = LOCAL.session.get(url, timeout=20)
            else:
                response = LOCAL.session.post(url, json={"query": introspection}, timeout=30)
            if response.status_code not in {429, 500, 502, 503, 504}:
                response.raise_for_status()
                return response.content
            retry_after = response.headers.get("Retry-After", "")
            delay = min(int(retry_after), 45) if retry_after.isdecimal() else 2**attempt
        except (requests.ConnectionError, requests.Timeout):
            delay = 2**attempt
        if attempt < 5:
            time.sleep(delay)
    raise RuntimeError(f"Unable to fetch {url}")


def schema_type_shape(depth: int) -> str:
    fields = "kind name"
    if depth:
        fields += " ofType { " + schema_type_shape(depth - 1) + " }"
    return fields


def introspect_root_operations() -> dict[str, dict]:
    type_shape = schema_type_shape(8)
    fields = (
        "fields(includeDeprecated: true) { name isDeprecated "
        f"type {{ {type_shape} }} "
        "args(includeDeprecated: true) { name defaultValue "
        f"type {{ {type_shape} }} }} }}"
    )
    query = f"query CustomerCatalogSchema {{ __schema {{ queryType {{ {fields} }} mutationType {{ {fields} }} }} }}"
    response = json.loads(retrieve(GRAPHQL, introspection=query))
    if response.get("errors"):
        raise RuntimeError(f"Introspection failed: {response['errors']}")
    roots = response["data"]["__schema"]
    return {
        operation: {field["name"]: field for field in roots[schema_root]["fields"]}
        for operation, (schema_root, _) in ROOT_TYPES.items()
    }


def normal_text(element) -> str:
    return " ".join(" ".join(element.itertext()).split())


def document_index(reference_folder: str) -> dict[str, str]:
    index_url = urljoin(REFERENCE, f"{reference_folder}/")
    parsed = html.fromstring(retrieve(index_url))
    prefix = f"/graphql/reference/{reference_folder}/"
    index = {}
    for anchor in parsed.xpath("//a[@href]"):
        link = anchor.get("href")
        if not re.fullmatch(re.escape(prefix) + r"[a-z_0-9]+/", link):
            continue
        name = "".join(anchor.itertext()).strip()
        if not re.fullmatch(r"[_a-zA-Z][_a-zA-Z0-9]*", name):
            raise ValueError(f"Invalid GraphQL field name on {index_url}: {name!r}")
        url = urljoin(REFERENCE, link)
        if index.setdefault(name, url) != url:
            raise ValueError(f"Conflicting references for {name!r}")
    if not index:
        raise ValueError(f"Empty GraphQL reference index: {index_url}")
    return index


def documented_access(name: str, url: str) -> tuple[bool | None, list[str], str, str]:
    document = retrieve(url)
    version_match = SITE_VERSION.search(document)
    start = document.find(DETAIL_START)
    if start < 0 or version_match is None:
        raise ValueError(f"Missing primary reference pane or API Site Version: {url}")
    pane = html.fromstring(document[start:version_match.start()])
    if pane.xpath("string(.//h1)").strip() != name:
        raise ValueError(f"GraphQL heading differs from indexed field name {name!r}: {url}")
    viewer_sections = pane.xpath('.//div[@id="allowed-viewers" and not(@class)]')
    roles = {}
    if viewer_sections:
        icons = viewer_sections[0].xpath("./div[2]/span[img]")
        for icon in icons:
            role = normal_text(icon.getnext())
            src = icon.xpath("string(./img/@src)")
            if role not in VIEWERS or role in roles or not VIEWER_ICON.search(src):
                raise ValueError(f"Unrecognised role annotation for {role!r}: {url}")
            roles[role] = "/check." in src
        if set(roles) != set(VIEWERS):
            raise ValueError(f"Incomplete role annotations: {url}")
    permissions = []
    expression = ""
    sections = pane.xpath('.//div[@id="required-permissions" and not(@class)]')
    if sections:
        leaf = sections[0].xpath("./span")
        if len(leaf) != 1:
            raise ValueError(f"Unknown permission structure: {url}")
        expression = normal_text(leaf[0])
        if expression == "(No)":
            expression = ""
        else:
            permissions = [
                text.strip()
                for text in re.split(r"\s+OR\s+|\s+AND\s+", expression)
                if text.strip()
            ]
    return roles.get("Customer"), permissions, expression, version_match[1].decode("ascii")


def render_type(node: dict) -> str:
    if node["kind"] == "NON_NULL":
        return render_type(node["ofType"]) + "!"
    if node["kind"] == "LIST":
        return "[" + render_type(node["ofType"]) + "]"
    return node["name"]


def scalar_kind(node: dict) -> str:
    while node["kind"] in {"LIST", "NON_NULL"}:
        node = node["ofType"]
    return node["kind"]


def operation_metadata(field: dict, url: str, permissions: list[str], expression: str) -> dict:
    args = {}
    for argument in field["args"]:
        arg_type = argument["type"]
        has_default = argument["defaultValue"] is not None
        args[argument["name"]] = {
            "type": render_type(arg_type),
            "required": arg_type["kind"] == "NON_NULL" and not has_default,
        }
        if has_default:
            args[argument["name"]]["default_value"] = argument["defaultValue"]
    return {
        "arguments": args,
        "return_type": render_type(field["type"]),
        "selection_required": scalar_kind(field["type"]) in SELECTABLE_TYPES,
        "permissions": permissions,
        "permission_expression": expression,
        "deprecated": field["isDeprecated"],
        "docs_url": url,
    }


def build_catalogue(workers: int) -> dict:
    schema = introspect_root_operations()
    indexes = {
        operation: document_index(reference_folder)
        for operation, (_, reference_folder) in ROOT_TYPES.items()
    }
    for operation, index in indexes.items():
        indexed = set(index)
        introspected = set(schema[operation])
        if indexed != introspected:
            raise ValueError(
                f"{operation}: schema/reference mismatch; "
                f"schema-only={sorted(introspected - indexed)}, reference-only={sorted(indexed - introspected)}"
            )
    operations = {key: {} for key in ROOT_TYPES}
    without_role = {key: [] for key in ROOT_TYPES}
    versions = set()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = [
            (kind, name, url, pool.submit(documented_access, name, url))
            for kind, index in indexes.items()
            for name, url in sorted(index.items())
        ]
        for kind, name, url, future in pending:
            customer, permissions, expression, version = future.result()
            versions.add(version)
            if customer is None:
                without_role[kind].append(name)
            elif customer:
                operations[kind][name] = operation_metadata(
                    schema[kind][name], url, permissions, expression
                )
    return {
        "source": {
            "reference_url": REFERENCE,
            "schema_endpoint": GRAPHQL,
            "reference_site_versions": sorted(versions, key=int),
            "documented_counts": {key: len(value) for key, value in indexes.items()},
            "customer_counts": {key: len(value) for key, value in operations.items()},
            "without_viewer_annotations": without_role,
        },
        "operations": operations,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--workers", type=int, choices=range(1, 17), default=8)
    args = parser.parse_args()
    catalog = build_catalogue(args.workers)
    args.output.write_text(
        json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(catalog["source"], sort_keys=True))


if __name__ == "__main__":
    main()
