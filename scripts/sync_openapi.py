#!/usr/bin/env python3
"""Sync the public v3 OpenAPI document and apply docs-only annotations."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any
from urllib.request import urlopen


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SOURCE = "https://api.hedra.com/v3/openapi.json"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default=DEFAULT_SOURCE)
    parser.add_argument(
        "--overrides",
        type=Path,
        default=REPOSITORY_ROOT / "openapi-v3-overrides.json",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=REPOSITORY_ROOT / "openapi-v3.json",
    )
    return parser.parse_args()


def load_source(source: str) -> dict[str, Any]:
    if source.startswith(("https://", "http://")):
        with urlopen(source, timeout=30) as response:
            document = json.load(response)
    else:
        with Path(source).open() as source_file:
            document = json.load(source_file)

    if not isinstance(document, dict):
        raise ValueError("OpenAPI source must contain a JSON object")
    if not str(document.get("openapi", "")).startswith("3."):
        raise ValueError("OpenAPI source must use OpenAPI 3")
    if not isinstance(document.get("paths"), dict) or not document["paths"]:
        raise ValueError("OpenAPI source must contain at least one path")
    return document


def merge(target: dict[str, Any], override: dict[str, Any]) -> None:
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            merge(target[key], value)
        else:
            target[key] = value


SCHEMA_REF_PREFIX = "#/components/schemas/"


def _direct_schema_refs(node: Any) -> set[str]:
    refs: set[str] = set()
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith(SCHEMA_REF_PREFIX):
            refs.add(ref[len(SCHEMA_REF_PREFIX) :])
        for value in node.values():
            refs.update(_direct_schema_refs(value))
    elif isinstance(node, list):
        for item in node:
            refs.update(_direct_schema_refs(item))
    return refs


def _transitive_schema_refs(
    roots: set[str], schemas: dict[str, Any]
) -> set[str]:
    seen: set[str] = set()
    stack = list(roots)
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        seen.add(name)
        schema = schemas.get(name)
        if schema is not None:
            stack.extend(_direct_schema_refs(schema) - seen)
    return seen


def apply_exclude_paths(
    document: dict[str, Any], excluded_paths: list[str]
) -> None:
    """Remove excluded paths and any component schemas only they referenced."""
    paths = document.get("paths")
    if not isinstance(paths, dict):
        return

    removed_ops: list[Any] = []
    for path in excluded_paths:
        removed = paths.pop(path, None)
        if removed is not None:
            removed_ops.append(removed)

    if not removed_ops:
        return

    components = document.get("components")
    if not isinstance(components, dict):
        return
    schemas = components.get("schemas")
    if not isinstance(schemas, dict):
        return

    removed_refs = _transitive_schema_refs(
        _direct_schema_refs(removed_ops), schemas
    )
    remaining_roots: set[str] = set()
    for key, value in document.items():
        if key == "components":
            for comp_key, comp_value in value.items():
                if comp_key != "schemas":
                    remaining_roots.update(_direct_schema_refs(comp_value))
        else:
            remaining_roots.update(_direct_schema_refs(value))

    still_used = _transitive_schema_refs(remaining_roots, schemas)
    for name in removed_refs - still_used:
        schemas.pop(name, None)


def apply_tag_order(document: dict[str, Any], order: list[str]) -> None:
    """Reorder the top-level tags array without pinning upstream tag content.

    Tags named in ``order`` come first, in that order; tags the source adds
    later keep their relative order after them.
    """
    tags = document.get("tags")
    if not isinstance(tags, list):
        return
    rank = {name: index for index, name in enumerate(order)}
    tags.sort(key=lambda tag: rank.get(tag.get("name"), len(order)))


def main() -> None:
    args = parse_args()
    document = load_source(args.source)

    with args.overrides.open() as overrides_file:
        overrides = json.load(overrides_file)
    if not isinstance(overrides, dict):
        raise ValueError("OpenAPI overrides must contain a JSON object")

    tag_order = overrides.pop("x-tag-order", None)
    exclude_paths = overrides.pop("x-exclude-paths", None)
    merge(document, overrides)
    if exclude_paths is not None:
        if not isinstance(exclude_paths, list) or not all(
            isinstance(path, str) for path in exclude_paths
        ):
            raise ValueError("x-exclude-paths must be a list of path strings")
        apply_exclude_paths(document, exclude_paths)
    if tag_order is not None:
        if not isinstance(tag_order, list) or not all(
            isinstance(name, str) for name in tag_order
        ):
            raise ValueError("x-tag-order must be a list of tag names")
        apply_tag_order(document, tag_order)
    args.output.write_text(json.dumps(document, indent=2) + "\n")


if __name__ == "__main__":
    main()
