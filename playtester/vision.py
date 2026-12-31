"""Local multimodal inference. Only pixels, the task and bounded inputs are sent."""

from __future__ import annotations

import base64
import json
from io import BytesIO
from pathlib import Path
from urllib import error, parse, request

from PIL import Image

LEMONADE = "http://127.0.0.1:13305/api/v1"
INKLING = "Inkling-2-Mini-Q8_0"


class InferenceError(RuntimeError):
    pass


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def local_url(url: str) -> str:
    parsed = parse.urlsplit(url)
    if (
        parsed.scheme not in ("http", "https")
        or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Vision endpoint must be a loopback URL")
    return url.rstrip("/")


def send(url: str, body=None):
    # No HTTP proxies or redirects. A local run should keep its images local.
    opener = request.build_opener(request.ProxyHandler({}), NoRedirect())
    target = request.Request(
        local_url(url),
        None if body is None else json.dumps(body).encode(),
        {"Content-Type": "application/json"},
    )
    try:
        with opener.open(target, timeout=360) as response:
            return json.load(response)
    except error.HTTPError as exc:
        raise InferenceError(f"Vision service HTTP {exc.code} at {url}") from exc
    except (OSError, ValueError) as exc:
        raise InferenceError(f"Vision service at {url} failed: {exc}") from exc


def picture(path: Path, width: int) -> str:
    with Image.open(path) as image:
        image.thumbnail((width, width), Image.Resampling.LANCZOS)
        stream = BytesIO()
        image.convert("RGB").save(stream, format="JPEG", quality=90)
    return base64.b64encode(stream.getvalue()).decode("ascii")


def obj(**properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def enum(items):
    return {"enum": list(items)}


def words():
    return {"type": "string"}


def many(items, limit):
    return {"type": "array", "items": items, "maxItems": limit}


class Vision:
    """Inkling served by Lemonade or a local OpenAI-compatible vision model."""

    def __init__(self, model: str = INKLING, endpoint: str | None = None, seed: int = 42):
        self.model = model
        self.endpoint = local_url(endpoint) if endpoint else None
        self.seed = seed
        self.calls = 0
        self.backend = None
        if self.endpoint is None and model != INKLING:
            raise ValueError(
                "For a different model, set a local --endpoint such as http://127.0.0.1:13305/api/v1"
            )

    def _inkling(self):
        # Ask Lemonade for the dynamic backend address. Use the same loaded
        # model, including its image projector. Never start a second server.
        health = send(LEMONADE + "/health")
        running = health.get("all_models_loaded", [])
        instance = next((m for m in running if m.get("model_name") == self.model), None)
        if not instance:
            if health.get("model_loaded"):
                raise InferenceError(
                    "Another LLM is loaded in Lemonade. Select it explicitly with --model and --endpoint, or use --mode route."
                )
            installed = send(LEMONADE + "/models").get("data", [])
            if not any(m["id"] == self.model and m.get("downloaded") for m in installed):
                raise InferenceError(
                    "Inkling is not installed. Supply --endpoint and --model for a local vision model."
                )
        # Register this request with the router even if already loaded. Its
        # idle timer cannot see native /completion traffic on the worker.
        send(LEMONADE + "/load", {"model_name": self.model})
        running = send(LEMONADE + "/health")["all_models_loaded"]
        instance = next((m for m in running if m.get("model_name") == self.model), None)
        if not instance or not instance.get("backend_url"):
            raise InferenceError("Lemonade did not report a running vision backend")
        self.backend = local_url(instance["backend_url"]).removesuffix("/v1")
        props = send(self.backend + "/props")
        if not props.get("media_marker") or "<|message_model|>" not in props.get(
            "chat_template", ""
        ):
            raise InferenceError(
                "Incompatible Inkling backend. Try --endpoint for chat completions."
            )
        self.marker = props["media_marker"]

    def _native(self, system, parts, schema, limit, seed):
        # Lemonade may idle-unload or change ports during a long playtest.
        # Re-resolve before sending pixels. A retry rebuilds the media markers.
        self._inkling()

        def clean(s):
            return s.replace("<|", "< |").replace(self.marker, "[image]")

        # This is the text-answer prefix from the local Inkling chat template.
        # Constrain the answer to the schema, even on a small token budget.
        prompt = (
            "<|message_system|><|content_text|>" + clean(system) + "<|end_message|>"
            "<|message_system|><|content_text|>Thinking effort level: 0<|end_message|>"
        )
        images = []
        for kind, value in parts:
            if kind == "image":
                prompt += "<|message_user|><|content_image|>" + self.marker + "<|end_message|>"
                images.append(value)
            else:
                prompt += "<|message_user|><|content_text|>" + clean(value) + "<|end_message|>"
        prompt += "<|message_model|><|content_text|>"
        result = send(
            self.backend + "/completion",
            {
                "prompt": {"prompt_string": prompt, "multimodal_data": images},
                "cache_prompt": False,
                "n_predict": limit,
                "seed": seed,
                "temperature": 0.15,
                "json_schema": schema,
            },
        )
        return result["content"]

    def _chat(self, system, parts, schema, limit, seed):
        content = [
            (
                {"type": "text", "text": value}
                if kind == "text"
                else {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + value}}
            )
            for kind, value in parts
        ]
        result = send(
            self.endpoint + "/chat/completions",
            {
                "model": self.model,
                "temperature": 0.15,
                "seed": seed,
                "max_tokens": limit,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": content},
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "playtest", "strict": True, "schema": schema},
                },
            },
        )
        return result["choices"][0]["message"]["content"]

    def ask(
        self,
        system: str,
        instructions: str,
        screens: list[tuple[str, Path]],
        schema: dict,
        *,
        limit=240,
        width=800,
        fixed_seed=False,
    ):
        parts = []
        for label, path in screens:
            if label:
                parts.append(("text", label))
            parts.append(("image", picture(path, width)))
        parts.append(("text", instructions))
        seed = self.seed if fixed_seed else self.seed + self.calls
        self.calls += 1
        try:
            call = self._chat if self.endpoint else self._native
            try:
                raw = call(system, parts, schema, limit, seed)
            except InferenceError as exc:
                if self.endpoint or not isinstance(
                    exc.__cause__, (ConnectionError, error.URLError)
                ):
                    raise
                raw = call(system, parts, schema, limit, seed)
            result = json.loads(raw)
        except (IndexError, KeyError, TypeError, ValueError) as exc:
            raise InferenceError(
                f"Model did not produce the requested JSON object ({exc})"
            ) from exc
        if not isinstance(result, dict) or result.keys() != schema["properties"].keys():
            raise InferenceError("Response fields did not match the requested schema")
        return result
