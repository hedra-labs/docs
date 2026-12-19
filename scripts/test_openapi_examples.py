"""Run with uv run --with jsonschema python scripts/test_openapi_examples.py."""

import json
import re
import unittest
from datetime import datetime, timedelta, timezone

from jsonschema import Draft202012Validator

from inject_code_samples import REPOSITORY_ROOT, build_curl
from sync_openapi import LANGUAGE_ROUTES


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
                    media = (
                        op.get("requestBody", {})
                        .get("content", {})
                        .get("application/json")
                    )
                    if media is None:
                        continue
                    body = curl.split(" -d '", 1)[1].strip()[:-1]
                    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
                    body = body.replace("""'"$end"'""", tomorrow.isoformat())
                    self.validate(media["schema"], json.loads(body))

    def test_text_model_sdk_inputs(self):
        for slug in (
            "flux-kontext",
            "ideogram-v4-5",
            "kling-v4",
            "kling-v4-flash",
            "minimax-h3-max",
            "magi-2",
        ):
            op = self.paths["/models/" + slug]["post"]
            schema = op["requestBody"]["content"]["application/json"]["schema"]
            for sample in op["x-codeSamples"]:
                if sample["lang"] in ("python", "typescript"):
                    with self.subTest(slug=slug, language=sample["lang"]):
                        fields = re.findall(
                            r'^        (\w+)(?:=|: )("[^"]+"|\d+)',
                            sample["source"],
                            re.M,
                        )
                        self.validate(
                            schema, {"input": {k: json.loads(v) for k, v in fields}}
                        )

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

    def test_clear_requires_explicit_null(self):
        schema = self.document["components"]["schemas"]["UpdateSandboxRequest"]
        validator = Draft202012Validator(schema)
        self.assertFalse(validator.is_valid({}))
        self.assertTrue(validator.is_valid({"ttl_ends_at": None}))


if __name__ == "__main__":
    unittest.main()
