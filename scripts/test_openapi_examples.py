"""Run with uv run --with jsonschema python scripts/test_openapi_examples.py."""

import ast
import json
import re
import unittest
from datetime import datetime, timedelta, timezone

from jsonschema import Draft202012Validator

from inject_code_samples import (
    REPOSITORY_ROOT,
    build_curl,
    format_python_literal,
    published_samples,
)
from sync_openapi import ANTHROPIC_ERROR_TYPES, ANTHROPIC_MESSAGES_PATH, LANGUAGE_ROUTES


def _eval_python_ast(node: ast.AST):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.List):
        return [_eval_python_ast(item) for item in node.elts]
    if isinstance(node, ast.Dict):
        return {
            _eval_python_ast(k): _eval_python_ast(v)
            for k, v in zip(node.keys, node.values)
        }
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -_eval_python_ast(node.operand)
    if isinstance(node, ast.Call):
        value = {kw.arg: _eval_python_ast(kw.value) for kw in node.keywords}
        func_name = node.func.id if isinstance(node.func, ast.Name) else ""
        if func_name.endswith("_Url"):
            value.setdefault("source", "url")
        elif func_name.endswith("_File"):
            value.setdefault("source", "file")
        return value
    raise AssertionError(f"Unsupported Python literal node: {ast.dump(node)}")


def _parse_python_model_input(source: str) -> dict:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.keyword)
            and node.arg == "input"
            and isinstance(node.value, ast.Call)
        ):
            return {kw.arg: _eval_python_ast(kw.value) for kw in node.value.keywords}
    raise AssertionError(f"Could not locate input=... call in Python sample:\n{source}")


def _parse_ts_model_input(source: str) -> dict:
    match = re.search(r"input:\s*(\{\}|\{.*\n    \})", source, re.S)
    if not match:
        raise AssertionError(f"Could not locate input: {{...}} in TS sample:\n{source}")
    as_json = re.sub(
        r'^(\s*)([A-Za-z_$][A-Za-z0-9_$]*):',
        r'\1"\2":',
        match.group(1),
        flags=re.M,
    )
    return json.loads(as_json)


class PublishedExamples(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.document = json.loads((REPOSITORY_ROOT / "openapi-v3.json").read_text())
        cls.paths = cls.document["paths"]

    def validate(self, schema, value):
        Draft202012Validator(
            {**schema, "components": self.document["components"]}
        ).validate(value)

    def test_examples(self):
        for path, item in self.paths.items():
            for method, op in item.items():
                if not isinstance(op, dict) or "responses" not in op:
                    continue
                with self.subTest(path=path, method=method):
                    for response in op["responses"].values():
                        media = response.get("content", {}).get("application/json", {})
                        for example in media.get("examples", {}).values():
                            if "value" in example:
                                self.validate(media["schema"], example["value"])
                    samples = op["x-codeSamples"]
                    if method == "post" and path in ("/keys", "/keys/{key_id}/rotate"):
                        self.assertFalse(samples)
                        self.assertFalse(op.get("security"))
                        continue
                    curl = samples[0]["source"]
                    self.assertEqual(curl, build_curl(method, path, op, self.document))
                    if path == "/sandboxes" and method == "post":
                        self.assertIn("Idempotency-Key:", curl)
                        self.assertNotIn("uuidgen", curl)
                    request_body = op.get("requestBody", {})
                    media = request_body.get("content", {}).get("application/json")
                    if media is None:
                        continue
                    if " -d '" not in curl:
                        self.assertFalse(request_body.get("required"))
                        self.validate(media["schema"], None)
                        continue
                    body = curl.split(" -d '", 1)[1].strip()[:-1]
                    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
                    body = body.replace("""'"$end"'""", tomorrow.isoformat())
                    self.validate(media["schema"], json.loads(body))

    def test_all_model_sdk_inputs(self):
        checked = 0
        for path, item in sorted(self.paths.items()):
            if not path.startswith("/models/") or "{" in path:
                continue
            op = item.get("post")
            if not isinstance(op, dict):
                continue
            schema = op["requestBody"]["content"]["application/json"]["schema"]
            for sample in op["x-codeSamples"]:
                if sample["lang"] == "python":
                    with self.subTest(path=path, language="python"):
                        parsed = _parse_python_model_input(sample["source"])
                        self.validate(schema, {"input": parsed})
                        checked += 1
                elif sample["lang"] == "typescript":
                    with self.subTest(path=path, language="typescript"):
                        parsed = _parse_ts_model_input(sample["source"])
                        self.validate(schema, {"input": parsed})
                        checked += 1
        self.assertGreater(checked, 100)

    def test_streaming(self):
        for path, (field, output) in LANGUAGE_ROUTES.items():
            op = self.paths[path]["post"]
            self.assertIn(
                field,
                op["requestBody"]["content"]["application/json"]["schema"]["required"],
            )
            content = op["responses"]["200"]["content"]
            self.assertIn(output, content["application/json"]["schema"]["properties"])
            self.assertIn("text/event-stream", content)

    def test_chat_completions_tool_call_conversation(self):
        schema = self.paths["/chat/completions"]["post"]["requestBody"]["content"][
            "application/json"
        ]["schema"]
        validator = Draft202012Validator(
            {**schema, "components": self.document["components"]}
        )
        tool_call = {
            "id": "call_1",
            "type": "function",
            "function": {"name": "get_weather", "arguments": '{"city":"SF"}'},
        }
        # Assistant tool call with null content followed by matching tool result.
        self.assertTrue(
            validator.is_valid(
                {
                    "model": "glm-5.3",
                    "messages": [
                        {"role": "user", "content": "What is the weather in SF?"},
                        {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [tool_call],
                        },
                        {
                            "role": "tool",
                            "tool_call_id": "call_1",
                            "content": '{"temp_f": 62}',
                        },
                    ],
                }
            )
        )
        # Assistant tool call with omitted content.
        self.assertTrue(
            validator.is_valid(
                {
                    "model": "glm-5.3",
                    "messages": [
                        {"role": "user", "content": "What is the weather in SF?"},
                        {"role": "assistant", "tool_calls": [tool_call]},
                        {
                            "role": "tool",
                            "tool_call_id": "call_1",
                            "content": '{"temp_f": 62}',
                        },
                    ],
                }
            )
        )
        # Assistant tool call with both text content and tool calls.
        self.assertTrue(
            validator.is_valid(
                {
                    "model": "glm-5.3",
                    "messages": [
                        {"role": "user", "content": "What is the weather in SF?"},
                        {
                            "role": "assistant",
                            "content": "Checking SF weather.",
                            "tool_calls": [tool_call],
                        },
                    ],
                }
            )
        )
        # Non-assistant messages or assistant messages without tool_calls still require content.
        self.assertFalse(
            validator.is_valid(
                {
                    "model": "glm-5.3",
                    "messages": [{"role": "user", "content": None}],
                }
            )
        )
        self.assertFalse(
            validator.is_valid(
                {
                    "model": "glm-5.3",
                    "messages": [{"role": "assistant", "content": None}],
                }
            )
        )
        self.assertFalse(
            validator.is_valid(
                {
                    "model": "glm-5.3",
                    "messages": [
                        {"role": "assistant", "content": None, "tool_calls": []}
                    ],
                }
            )
        )

    def test_clear_requires_explicit_null(self):
        schema = self.document["components"]["schemas"]["UpdateSandboxRequest"]
        validator = Draft202012Validator(schema)
        self.assertFalse(validator.is_valid({}))
        self.assertTrue(validator.is_valid({"ttl_ends_at": None}))

    def test_anthropic_messages_error_contract(self):
        """Validate backend-shaped Anthropic error responses against the published schema."""
        responses = self.paths[ANTHROPIC_MESSAGES_PATH]["post"]["responses"]
        backend_cases = {
            "400": (
                "invalid_request_error",
                {
                    "code": "INVALID_ARGUMENT",
                    "message": "messages must contain at least one message.",
                    "retryable": False,
                    "retry_after": None,
                    "param": "messages",
                    "details": [
                        {
                            "field": "messages",
                            "message": "messages must contain at least one message.",
                            "reason": "min_length",
                        }
                    ],
                    "replaced_by": None,
                    "billing": None,
                },
            ),
            "401": (
                "authentication_error",
                {
                    "code": "UNAUTHORIZED",
                    "message": "Invalid API key.",
                    "retryable": False,
                    "retry_after": None,
                    "param": None,
                    "details": None,
                    "replaced_by": None,
                    "billing": None,
                },
            ),
            "402": (
                "billing_error",
                {
                    "code": "INSUFFICIENT_BALANCE",
                    "message": "Your API wallet balance is $0.00 and this request costs $0.05.",
                    "retryable": False,
                    "retry_after": None,
                    "param": None,
                    "details": None,
                    "replaced_by": None,
                    "billing": {
                        "balance": 0.0,
                        "required": 0.05,
                        "currency": "USD",
                        "funding_url": "https://www.hedra.com/develop/billing?add_funds=true",
                        "reason": None,
                        "affordable_output_tokens": 0,
                    },
                },
            ),
            "403": (
                "permission_error",
                {
                    "code": "PERMISSION_DENIED",
                    "message": "Key is missing required scope(s): chat:write.",
                    "retryable": False,
                    "retry_after": None,
                    "param": None,
                    "details": None,
                    "replaced_by": None,
                    "billing": None,
                },
            ),
            "404": (
                "not_found_error",
                {
                    "code": "NOT_FOUND",
                    "message": "Model 'unknown-model' not found.",
                    "retryable": False,
                    "retry_after": None,
                    "param": None,
                    "details": None,
                    "replaced_by": None,
                    "billing": None,
                },
            ),
            "429": (
                "rate_limit_error",
                {
                    "code": "RESOURCE_EXHAUSTED",
                    "message": "Request rate limit exceeded.",
                    "retryable": True,
                    "retry_after": 30,
                    "param": None,
                    "details": None,
                    "replaced_by": None,
                    "billing": None,
                },
            ),
            "500": (
                "api_error",
                {
                    "code": "INTERNAL",
                    "message": "An unexpected error occurred",
                    "retryable": False,
                    "retry_after": None,
                    "param": None,
                    "details": None,
                    "replaced_by": None,
                    "billing": None,
                },
            ),
            "503": (
                "overloaded_error",
                {
                    "code": "UNAVAILABLE",
                    "message": "The model is temporarily unavailable.",
                    "retryable": True,
                    "retry_after": 5,
                    "param": None,
                    "details": None,
                    "replaced_by": None,
                    "billing": None,
                },
            ),
            "504": (
                "timeout_error",
                {
                    "code": "DEADLINE_EXCEEDED",
                    "message": "The model did not answer in time.",
                    "retryable": True,
                    "retry_after": 5,
                    "param": None,
                    "details": None,
                    "replaced_by": None,
                    "billing": None,
                },
            ),
        }

        for status, (expected_type, v3_error) in backend_cases.items():
            with self.subTest(status=status):
                self.assertEqual(expected_type, ANTHROPIC_ERROR_TYPES[status])
                media = responses[status]["content"]["application/json"]
                self.assertEqual(
                    media["schema"],
                    {"$ref": "#/components/schemas/AnthropicErrorResponse"},
                )
                validator = Draft202012Validator(
                    {**media["schema"], "components": self.document["components"]}
                )
                # Mirrors _error_body(payload, status_code) in anthropic_messages.py.
                backend_body = {
                    "type": "error",
                    "error": {**v3_error, "type": expected_type},
                }
                self.assertTrue(validator.is_valid(backend_body))
                self.assertTrue(
                    validator.is_valid(
                        {**backend_body, "trace_id": "0123456789abcdef0123456789abcdef"}
                    )
                )
                # Published examples must match the Anthropic shape and status type.
                examples = media.get("examples", {})
                self.assertTrue(examples, f"Expected examples for status {status}")
                for name, example in examples.items():
                    value = example["value"]
                    self.assertEqual(value.get("type"), "error", name)
                    self.assertEqual(value["error"]["type"], expected_type, name)
                    self.assertTrue(validator.is_valid(value), name)

        # Reject non-Anthropic shapes (missing top-level type or OpenAI server_error).
        schema_500 = responses["500"]["content"]["application/json"]["schema"]
        validator_500 = Draft202012Validator(
            {**schema_500, "components": self.document["components"]}
        )
        self.assertFalse(
            validator_500.is_valid(
                {
                    "error": {
                        "code": "INTERNAL",
                        "message": "An unexpected error occurred",
                        "retryable": False,
                        "type": "server_error",
                    }
                }
            )
        )
        self.assertFalse(
            validator_500.is_valid(
                {
                    "type": "error",
                    "error": {
                        "code": "INTERNAL",
                        "message": "An unexpected error occurred",
                        "retryable": False,
                        "type": "server_error",
                    },
                }
            )
        )
        self.assertFalse(
            validator_500.is_valid(
                {
                    "type": "message",
                    "error": {
                        "code": "INTERNAL",
                        "message": "An unexpected error occurred",
                        "retryable": False,
                        "type": "api_error",
                    },
                }
            )
        )

        # Other routes keep the standard v3 ErrorResponse contract.
        chat_500 = self.paths["/chat/completions"]["post"]["responses"]["500"][
            "content"
        ]["application/json"]
        self.assertEqual(
            chat_500["schema"], {"$ref": "#/components/schemas/ErrorResponse"}
        )
        self.assertEqual(
            chat_500["examples"]["internal"]["value"]["error"]["type"], "server_error"
        )

    def test_optional_only_model_input_samples(self):
        """Empty optional-only input must not emit a lone comma in Python or broken TS."""
        operation = {
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": ["input"],
                            "properties": {
                                "input": {
                                    "type": "object",
                                    "properties": {
                                        "seed": {"type": "integer"},
                                    },
                                }
                            },
                        }
                    }
                },
            }
        }
        document = {"paths": {"/models/optional-only": {"post": operation}}}
        samples = [
            {"lang": "bash", "label": "cURL", "source": "curl ...\n"},
            {
                "lang": "python",
                "label": "hedra-python",
                "source": (
                    "from hedra import Hedra, InputOptionalOnly, UnusedHelper\n"
                    'client = Hedra(api_key="YOUR_API_KEY")\n'
                    "client.models.submit_optional_only(\n"
                    "    input=InputOptionalOnly(\n"
                    "        seed=1,\n"
                    "    ),\n"
                    ")\n"
                ),
            },
            {
                "lang": "typescript",
                "label": "hedra-node",
                "source": (
                    "await client.models.submitOptionalOnly({\n"
                    "    input: {\n"
                    "        seed: 1\n"
                    "    }\n"
                    "});\n"
                ),
            },
        ]
        rewritten = published_samples(
            "/models/optional-only", "post", operation, document, samples
        )
        py_source = rewritten[1]["source"]
        self.assertIn("input=InputOptionalOnly(),", py_source)
        self.assertNotIn("UnusedHelper", py_source)
        self.assertEqual(_parse_python_model_input(py_source), {})
        ts_source = rewritten[2]["source"]
        self.assertIn("input: {}", ts_source)
        self.assertEqual(_parse_ts_model_input(ts_source), {})

    def test_python_literal_supplementary_unicode_roundtrip(self):
        """Supplementary-plane Unicode like 🎬 must round-trip in keys and values."""
        payload = {
            "prompt": "Action 🎬 cut",
            "tags": ["🎬", "🚀"],
            "metadata": {"🎬": "Scene 🎬", "🎥": "🎞️"},
        }
        literal = format_python_literal(payload)
        self.assertNotIn("\\ud83c", literal.lower())
        evaluated = ast.literal_eval(literal)
        self.assertEqual(evaluated, payload)
        # Every string key and value must be valid UTF-8 (no lone surrogates).
        json.dumps(evaluated, ensure_ascii=False).encode("utf-8")

        operation = {
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": ["input"],
                            "properties": {
                                "input": {
                                    "type": "object",
                                    "required": ["prompt", "metadata"],
                                    "properties": {
                                        "prompt": {
                                            "type": "string",
                                            "example": "Action 🎬 cut",
                                        },
                                        "metadata": {
                                            "type": "object",
                                            "example": {"🎬": "Scene 🎬"},
                                        },
                                    },
                                }
                            },
                        }
                    }
                },
            }
        }
        document = {"paths": {"/models/unicode-demo": {"post": operation}}}
        samples = [
            {"lang": "bash", "label": "cURL", "source": "curl ...\n"},
            {
                "lang": "python",
                "label": "hedra-python",
                "source": (
                    "from hedra import Hedra, InputUnicodeDemo\n"
                    'client = Hedra(api_key="YOUR_API_KEY")\n'
                    "client.models.submit_unicode_demo(\n"
                    "    input=InputUnicodeDemo(\n"
                    '        prompt="placeholder",\n'
                    "    ),\n"
                    ")\n"
                ),
            },
        ]
        rewritten = published_samples(
            "/models/unicode-demo", "post", operation, document, samples
        )
        parsed = _parse_python_model_input(rewritten[1]["source"])
        self.assertEqual(
            parsed, {"prompt": "Action 🎬 cut", "metadata": {"🎬": "Scene 🎬"}}
        )


if __name__ == "__main__":
    unittest.main()
