"""Run with uv run --with jsonschema python scripts/test_openapi_examples.py."""

import ast
import json
import re
import unittest
from datetime import datetime, timedelta, timezone

from jsonschema import Draft202012Validator

from inject_code_samples import REPOSITORY_ROOT, build_curl
from sync_openapi import LANGUAGE_ROUTES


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
    match = re.search(r"input:\s*(\{.*\n    \})", source, re.S)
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


if __name__ == "__main__":
    unittest.main()
