"""A small JSON-in-a-schema adapter over the OpenAI-compatible client (LM Studio), shared
by the taste features. Background threads only: never call it on a turn's path."""
import json


class LLMError(Exception):
    """The model call failed: transport, unparseable JSON, or not an object."""


class JsonLLM:
    def __init__(self, client, model: str, max_tokens: int = 4000):
        self._client = client
        self._model = model
        self._max_tokens = max_tokens  # ~60 tokens per artist for a batch of 40, with headroom

    def complete_json(self, prompt: str, schema: dict) -> dict:
        try:
            resp = self._client.chat.completions.create(
                model=self._model,
                messages=[{"role": "user", "content": prompt}],
                response_format={"type": "json_schema",
                                 "json_schema": {"name": "result", "strict": True, "schema": schema}},
                temperature=0.1,
                max_tokens=self._max_tokens,
                reasoning_effort="none",
            )
            choice = resp.choices[0]
            if getattr(choice, "finish_reason", None) == "length":
                raise ValueError("the reply was cut off at max_tokens")
            data = json.loads(choice.message.content)
        except Exception as e:  # transport, bad JSON, empty reply: one type for callers
            raise LLMError(f"{type(e).__name__}: {e}") from e
        if not isinstance(data, dict):
            raise LLMError("the model didn't answer with a JSON object")
        return data
