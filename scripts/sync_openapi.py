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


LANGUAGE_ROUTES = {
    "/chat/completions": ("messages", "choices"),
    "/responses": ("input", "output"),
    "/anthropic/v1/messages": ("messages", "content"),
}


def language_contract(operation: dict[str, Any], path: str) -> None:
    """Document the common compatibility fields while allowing model extensions."""
    field, output = LANGUAGE_ROUTES[path]
    content_schema: dict[str, Any] = {
        "oneOf": [
            {"type": "string"},
            {"type": "array", "items": {"type": "object"}},
        ]
    }
    base_message: dict[str, Any] = {
        "type": "object",
        "required": ["role", "content"],
        "properties": {"role": {"type": "string"}, "content": content_schema},
    }
    if path == "/chat/completions":
        assistant_tool_call_message: dict[str, Any] = {
            "type": "object",
            "required": ["role", "tool_calls"],
            "properties": {
                "role": {"const": "assistant"},
                "content": {
                    "oneOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "object"}},
                        {"type": "null"},
                    ]
                },
                "tool_calls": {
                    "type": "array",
                    "items": {"type": "object"},
                    "minItems": 1,
                },
            },
        }
        message: dict[str, Any] = {"anyOf": [base_message, assistant_tool_call_message]}
    else:
        message = base_message
    sequence = {"type": "array", "items": message, "minItems": 1}
    properties: dict[str, Any] = {
        "model": {"type": "string", "example": "glm-5.3"},
        field: (
            sequence
            if field == "messages"
            else {
                "oneOf": [
                    {"type": "string"},
                    {"type": "array", "items": {"type": "object"}},
                ]
            }
        ),
        "stream": {"type": "boolean", "default": False},
    }
    example: dict[str, Any] = {
        "model": "glm-5.3",
        field: "Hello" if field == "input" else [{"role": "user", "content": "Hello"}],
    }
    if path == "/anthropic/v1/messages":
        properties["max_tokens"] = {"type": "integer", "minimum": 1}
        example["max_tokens"] = 256
    operation.setdefault(
        "requestBody",
        {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "properties": properties,
                        "required": list(example),
                        "example": example,
                    }
                }
            },
        },
    )
    content = operation["responses"]["200"]["content"]
    if not content["application/json"].get("schema"):
        content["application/json"]["schema"] = {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "model": {"type": "string"},
                "usage": {"type": "object"},
                output: {"type": "array", "items": {"type": "object"}},
            },
        }
    content.setdefault(
        "text/event-stream",
        {
            "schema": {
                "type": "string",
                "description": "Server-sent events when stream is true.",
            }
        },
    )


def publish_contracts(document: dict[str, Any]) -> None:
    schemas = document["components"]["schemas"]
    patch = schemas.get("UpdateSandboxRequest", {})
    if set(patch.get("properties", {})) == {"ttl_ends_at"}:
        patch["required"] = ["ttl_ends_at"]
    for schema in schemas.values():
        language = schema.get("properties", {}).get("language", {})
        if "pt-BR" in language.get("description", "") and "enum" in language:
            language["type"] = "string"
            language["description"] += (
                "\n\nCanonical values include " + ", ".join(language.pop("enum")) + "."
            )
    for path, item in document["paths"].items():
        if path in LANGUAGE_ROUTES:
            language_contract(item["post"], path)
        if path in ("/keys", "/keys/{key_id}/rotate") and "post" in item:
            # No public credential can authorize this console operation.
            item["post"].pop("security", None)
        for operation in item.values():
            if not isinstance(operation, dict):
                continue
            for status, response in operation.get("responses", {}).items():
                media = response.get("content", {}).get("application/json", {})
                if (
                    media.get("schema", {}).get("$ref")
                    != "#/components/schemas/ErrorResponse"
                ):
                    continue
                examples = media.get("examples", {})
                if path == "/sandboxes/gpu-prices":
                    media.pop("examples", None)
                    continue
                if not path.startswith("/models/"):
                    for name in (
                        "unsupported_model",
                        "expired_file_handle",
                        "field_validation",
                        "moderation_failed",
                        "model_not_found",
                        "registry_unavailable",
                        "unfunded_submit",
                        "unquotable_submit",
                        "workspace_quota",
                        "workspace_quota_settling",
                    ):
                        examples.pop(name, None)
                if not path.startswith("/jobs/"):
                    examples.pop("job_not_found", None)
                if path not in LANGUAGE_ROUTES and not path.startswith("/models/"):
                    examples.pop("missing_scope", None)
                if not examples:
                    media.pop("examples", None)
                for name, entry in examples.items():
                    error = entry.get("value", {}).get("error")
                    if not error:
                        continue
                    if name == "missing_scope" and path in LANGUAGE_ROUTES:
                        error["message"] = (
                            "Key is missing required scope(s): chat:write."
                        )
                    error["type"] = {
                        "401": "authentication_error",
                        "403": "permission_error",
                        "429": "rate_limit_error",
                    }.get(
                        status,
                        "server_error"
                        if status.startswith("5")
                        else "invalid_request_error",
                    )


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
    publish_contracts(document)
    args.output.write_text(json.dumps(document, indent=2) + "\n")


if __name__ == "__main__":
    main()
