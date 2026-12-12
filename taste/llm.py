"""A small JSON-in-a-schema adapter over the OpenAI-compatible client (LM Studio), shared
by the taste features. Background threads only, except with a short per-call `timeout`
(vibes.map_words): never call it unbounded on a turn's path."""
import base64
import json
import threading

# Model calls that can wait (a seed's tagging, discovery's prefetch, a new playlist's fill)
# start this long after they're asked for: the turn that asked is still generating Appy's
# reply on the same model server
BACKGROUND_DELAY_S = 30.0


def run_later(fn, delay: float = BACKGROUND_DELAY_S) -> None:
    """Run `fn` on a daemon timer thread `delay` seconds from now."""
    timer = threading.Timer(delay, fn)
    timer.daemon = True
    timer.start()


class LLMError(Exception):
    """The model call failed: transport, unparseable JSON, or not an object."""


class LLMCutOff(LLMError):
    """The reply ran past max_tokens."""


class JsonLLM:
    def __init__(self, client, model: str, max_tokens: int = 4000):
        self._client = client
        self._model = model
        self._max_tokens = max_tokens  # ~60 tokens per artist for a batch of 40, with headroom

    def complete_json(self, prompt: str, schema: dict, timeout: float | None = None,
                      images: list[bytes] | None = None) -> dict:
        """`images`: JPEGs sent with the prompt (the model is loaded as a vision model)."""
        extra = {} if timeout is None else {"timeout": timeout}
        content = prompt
        if images:
            content = [{"type": "text", "text": prompt}] + [
                {"type": "image_url", "image_url": {
                    "url": "data:image/jpeg;base64," + base64.b64encode(img).decode("ascii")}}
                for img in images]
        try:
            resp = self._client.chat.completions.create(
                model=self._model,
                messages=[{"role": "user", "content": content}],
                response_format={"type": "json_schema",
                                 "json_schema": {"name": "result", "strict": True, "schema": schema}},
                temperature=0.1,
                max_tokens=self._max_tokens,
                reasoning_effort="none",
                **extra,
            )
            choice = resp.choices[0]
            cut = getattr(choice, "finish_reason", None) == "length"
            data = None if cut else json.loads(choice.message.content)
        except Exception as e:  # transport, bad JSON, empty reply: one type for callers
            raise LLMError(f"{type(e).__name__}: {e}") from e
        if cut:
            raise LLMCutOff("ValueError: the reply was cut off at max_tokens")
        if not isinstance(data, dict):
            raise LLMError("the model didn't answer with a JSON object")
        return data
