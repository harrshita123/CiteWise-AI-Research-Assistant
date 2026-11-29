"""Disabled-by-default Gemini Developer API transport for Research Studio."""
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
import json
import math
from time import monotonic

import requests

from .gemini_studio import GeminiStudioModels

MODELS = GeminiStudioModels()
# Standard USD per million tokens. Flash uses the documented post-promotion rate
# as a conservative ceiling. Requests are bounded below Pro's 200k tier.
STANDARD_RATES = {MODELS.flash: (1.5, 7.5), MODELS.drafting: (2, 12)}
MAX_REPLY_BYTES = 1_000_000
API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"
SCHEMA_FIELDS = {"type", "description", "enum", "properties", "additionalProperties", "required",
                 "items", "minItems", "maxItems", "minimum", "maximum", "anyOf", "format"}


def structured_schema(schema):
    definitions = schema.get("$defs", {})

    def convert(node):
        if "$ref" in node:
            name = node["$ref"].removeprefix("#/$defs/")
            return convert(definitions[name])
        if "const" in node:
            return {"type": node["type"], "enum": [node["const"]]}
        result = {key: value for key, value in node.items() if key in SCHEMA_FIELDS}
        if "properties" in result:
            result["properties"] = {key: convert(child) for key, child in result["properties"].items()}
        if "items" in result:
            result["items"] = convert(result["items"])
        if "anyOf" in result:
            branches = result.pop("anyOf")
            if len(branches) == 2 and {"type": "null"} in branches:
                result["type"] = [next(branch["type"] for branch in branches if branch != {"type": "null"}), "null"]
            else:
                result["anyOf"] = [convert(branch) for branch in branches]
        return result

    return convert(schema)


def cost_micros(model, input_tokens, output_tokens):
    input_rate, output_rate = STANDARD_RATES[model]
    return math.ceil(input_tokens * input_rate + output_tokens * output_rate)


def retry_seconds(value, now=None):
    if not value:
        return None
    try:
        seconds = int(value) if value.isdecimal() else (
            parsedate_to_datetime(value) - (now or datetime.now(timezone.utc))).total_seconds()
        return max(1, math.ceil(seconds))
    except (TypeError, ValueError, OverflowError):
        return None


class GeminiTransportError(RuntimeError):
    def __init__(self, status_code=None, retry_after=None):
        super().__init__("Gemini request failed")
        self.status_code = status_code
        self.retry_after = retry_after


class GeminiRESTTransport:
    def __init__(self, api_key, *, live_approved=False):
        self._api_key = api_key
        self._live_approved = live_approved

    def generate_content(self, model, payload):
        if not self._live_approved or not self._api_key or model not in STANDARD_RATES:
            raise GeminiTransportError()
        config = payload.get("generationConfig", {})
        # No functions, grounding, provider-side cache, files, or credential in URLs.
        body = {"systemInstruction": payload["systemInstruction"], "contents": payload["contents"],
                "generationConfig": {"responseMimeType": "application/json",
                                     "responseJsonSchema": config["responseJsonSchema"],
                                     "maxOutputTokens": config["maxOutputTokens"],
                                     "thinkingConfig": {"thinkingLevel": "LOW"}}}
        deadline = monotonic() + 75
        try:
            with requests.Session() as session:
                session.trust_env = False
                with session.post(f"{API_ROOT}/{model}:generateContent", json=body,
                                  headers={"x-goog-api-key": self._api_key},
                                  timeout=(5, 45), allow_redirects=False, stream=True) as response:
                    if response.status_code != 200:
                        raise GeminiTransportError(response.status_code, retry_seconds(response.headers.get("Retry-After")))
                    chunks = bytearray()
                    for chunk in response.iter_content(16_384):
                        chunks.extend(chunk)
                        if len(chunks) > MAX_REPLY_BYTES or monotonic() > deadline:
                            raise GeminiTransportError(200)
                    reply = json.loads(chunks)
                    if not isinstance(reply, dict):
                        raise GeminiTransportError(200)
                    return reply
        except (requests.RequestException, ValueError):
            raise GeminiTransportError() from None
