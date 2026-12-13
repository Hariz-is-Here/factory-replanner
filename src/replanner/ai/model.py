import hashlib
import json
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import openai
from openai import OpenAI

from replanner.ai import tracing
from replanner.settings import PROJECT_DIR

PRICES_USD_PER_MILLION = {
    "gpt-6-luna": (Decimal("0.10"), Decimal("0.50")),
    "gpt-5.6-luna": (Decimal("0.20"), Decimal("1.20")),
    "gpt-4.1-mini": (Decimal("0.40"), Decimal("1.60")),
}
PROMPTS = PROJECT_DIR / "prompts"
RUN_LOG = PROJECT_DIR / "logs" / "runs.jsonl"
MAX_AT_ONCE = 4
SKIP_SECONDS = 60
OUTAGE = (openai.APIConnectionError, openai.APITimeoutError, openai.InternalServerError, openai.RateLimitError)

_slots = threading.BoundedSemaphore(MAX_AT_ONCE)
_log_lock = threading.Lock()


@dataclass
class Reply:
    data: dict | None
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    error: str = ""
    cached: bool = False


def prompt(name: str) -> str:
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8")


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> Decimal:
    for name, (price_in, price_out) in PRICES_USD_PER_MILLION.items():
        if model == name or model.startswith(name + "-"):
            return ((input_tokens * price_in + output_tokens * price_out) / 1_000_000).quantize(Decimal("0.000001"))
    return Decimal(0)


def log_run(entry: dict, path: Path = RUN_LOG) -> None:
    entry = {"time": datetime.now().isoformat(timespec="seconds"), **entry}
    path.parent.mkdir(parents=True, exist_ok=True)
    with _log_lock, path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def error_text(error: Exception) -> str:
    if isinstance(error, openai.AuthenticationError):
        return "the API key was not accepted"
    if isinstance(error, openai.NotFoundError):
        return "this model is not available"
    if isinstance(error, openai.RateLimitError):
        return "rate limit or quota reached"
    if isinstance(error, openai.APITimeoutError):
        return "no answer in time"
    if isinstance(error, openai.APIConnectionError):
        return "could not reach the AI service"
    if isinstance(error, openai.APIStatusError):
        return f"the AI service returned an error ({error.status_code})"
    return "the AI service failed"


class Model:
    def __init__(self, base_url: str, api_key: str, name: str, timeout: float = 45, log: bool = True):
        self.name = name
        self.log = log
        self.timeout = timeout
        self.client = OpenAI(base_url=base_url, api_key=api_key or "none", timeout=timeout, max_retries=1)
        self.cache: dict[str, Reply] = {}
        self.down_until = 0.0

    @property
    def local(self) -> bool:
        return ":" in self.name

    def ask(self, task: str, prompt_name: str, user_input: str, schema: dict, use_cache: bool = True) -> Reply:
        key = hashlib.sha256(f"{self.name}\n{prompt_name}\n{user_input}".encode("utf-8")).hexdigest()
        entry = {"task": task, "prompt_version": prompt_name, "model": self.name, "input_sha256": key[:16]}
        if use_cache and key in self.cache:
            hit = self.cache[key]
            self._write({**entry, "outcome": "cache"})
            return Reply(hit.data, hit.model, cached=True)
        if time.monotonic() < self.down_until:
            self._write({**entry, "outcome": "skipped"})
            return Reply(None, self.name, error=f"the AI service failed a moment ago, so it is skipped for up to {SKIP_SECONDS} seconds")
        with tracing.observe(task, as_type="generation", model=self.name, version=prompt_name, input=user_input) as generation:
            reply = self._call(task, prompt_name, user_input, schema)
            self._trace(generation, reply)
        if reply.data is not None:
            self.cache[key] = reply
        self._write(entry, reply)
        return reply

    def talk(self, task: str, prompt_name: str, messages: list[dict], tools: list[dict]) -> Reply:
        if time.monotonic() < self.down_until:
            return Reply(None, self.name, error="the AI service failed a moment ago, try again in a minute")
        with tracing.observe(task, as_type="generation", model=self.name, version=prompt_name, input=messages) as generation:
            response, reply = self._create([{"role": "system", "content": prompt(prompt_name)}, *messages], tools=tools)
            if response is not None:
                message = response.choices[0].message
                reply.data = {"content": message.content or "", "tool_calls": [c.model_dump(include={"id", "type", "function"}) for c in message.tool_calls or []]}
            self._trace(generation, reply)
        self._write({"task": task, "prompt_version": prompt_name, "model": self.name}, reply)
        return reply

    def _trace(self, generation, reply: Reply) -> None:
        if generation is not None:
            generation.update(
                output=reply.data,
                usage_details={"input": reply.input_tokens, "output": reply.output_tokens},
                cost_details={"total": float(cost_usd(self.name, reply.input_tokens, reply.output_tokens))},
                level="ERROR" if reply.error else "DEFAULT",
                status_message=reply.error,
            )

    def _write(self, entry: dict, reply: Reply | None = None) -> None:
        if not self.log:
            return
        if reply is not None:
            entry = {
                **entry,
                "outcome": "error" if reply.error else "ok",
                "error": reply.error,
                "input_tokens": reply.input_tokens,
                "output_tokens": reply.output_tokens,
                "cost_usd": str(cost_usd(self.name, reply.input_tokens, reply.output_tokens)),
                "seconds": round(reply.seconds, 2),
            }
        log_run(entry)

    def _options(self, with_tools: bool) -> dict:
        if self.name.startswith(("gpt-4", "llama")):
            return {}
        return {"reasoning_effort": "none" if self.local or with_tools else "low"}

    def _create(self, messages: list[dict], **extra) -> tuple[object | None, Reply]:
        options = self._options(with_tools="tools" in extra)
        started = time.perf_counter()
        try:
            with _slots:
                response = self.client.chat.completions.create(
                    model=self.name,
                    messages=messages,
                    max_completion_tokens=1500,
                    **({"temperature": 0} if self.local or self.name.startswith("gpt-4") else {}),
                    **options,
                    **extra,
                )
        except openai.OpenAIError as error:
            if isinstance(error, OUTAGE):
                self.down_until = time.monotonic() + SKIP_SECONDS
            return None, Reply(None, self.name, seconds=time.perf_counter() - started, error=error_text(error))
        usage = response.usage
        reply = Reply(None, self.name, usage.prompt_tokens if usage else 0, usage.completion_tokens if usage else 0, time.perf_counter() - started)
        if response.choices[0].finish_reason == "length":
            reply.error = "the answer was cut off"
            return None, reply
        return response, reply

    def _call(self, task: str, prompt_name: str, user_input: str, schema: dict) -> Reply:
        messages = [{"role": "system", "content": prompt(prompt_name)}, {"role": "user", "content": user_input}]
        wanted = {"type": "json_schema", "json_schema": {"name": task.replace("-", "_"), "strict": not self.local, "schema": schema}}
        response, reply = self._create(messages, response_format=wanted)
        if response is not None:
            try:
                reply.data = json.loads(response.choices[0].message.content)
            except (TypeError, ValueError):
                reply.error = "the answer was not valid JSON"
        return reply
