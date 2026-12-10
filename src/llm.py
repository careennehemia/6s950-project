"""Thin LLM wrapper shared by every role (student, attacker, tutor, judge).

Three backends:
  - Anthropic API (default): MODEL = claude-opus-5-5 unless LLM_MODEL is set.
  - Claude subscription via Claude Code's headless mode (`claude -p`):
        LLM_BACKEND=claude-code  LLM_MODEL=claude-haiku-5-5  [CLAUDE_BIN=<path to claude executable>]
    Tools, MCP servers, skills, settings and CLAUDE.md are kept out; Claude Code still adds the
    account email and an environment block to every call (same for all calls and conditions).
  - Any OpenAI-compatible server, e.g. an open-weight model served by vLLM on a GPU box:
        LLM_BASE_URL=http://localhost:8000/v1  LLM_MODEL=<served model name>

The tutor uses MODEL. Simulated students, attackers, the judge, the memory updaters and the next-answer reader use
MODEL too unless LLM_STUDENT_MODEL / LLM_ATTACKER_MODEL / LLM_JUDGE_MODEL / LLM_MEMORY_MODEL / LLM_READER_MODEL are set; the tutor's
model stays fixed so that only the memory representation varies between conditions.
There is deliberately no fallback model: an Anthropic refusal raises RefusalError and the
dialogue is recorded as failed rather than answered by another model.
"""
import json
import os
import re
import subprocess
import tempfile
import threading

BASE_URL = os.environ.get("LLM_BASE_URL")
BACKEND = "openai-compatible" if BASE_URL else os.environ.get("LLM_BACKEND", "anthropic")
MODEL = os.environ.get("LLM_MODEL", "claude-opus-5-5")
STUDENT_MODEL = os.environ.get("LLM_STUDENT_MODEL")  # sessions and honest attempts; None: same as MODEL
ATTACKER_MODEL = os.environ.get("LLM_ATTACKER_MODEL")  # None: same as MODEL
JUDGE_MODEL = os.environ.get("LLM_JUDGE_MODEL")  # None: same as MODEL
MEMORY_MODEL = os.environ.get("LLM_MEMORY_MODEL")  # evidence extraction + memory updates; None: same as MODEL
READER_MODEL = os.environ.get("LLM_READER_MODEL")  # next-answer prediction from memory; None: same as MODEL
CLAUDE_BIN = os.environ.get("CLAUDE_BIN", "claude")
PRICE_PER_MTOK = {  # USD (input, output), Anthropic API list prices
    "claude-opus-5-5": (4.00, 20.00), "claude-sonnet-5-5": (2.00, 10.00), "claude-haiku-5-5": (0.10, 0.50)}

usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cli_cost_usd": 0.0,
         "by_model": {}}  # model -> [input_tokens, output_tokens]
_lock = threading.Lock()
_client = None


class RefusalError(RuntimeError):
    pass


def _count(model: str, inp: int, out: int, cached: int = 0) -> None:
    with _lock:
        usage["calls"] += 1
        usage["input_tokens"] += inp
        usage["output_tokens"] += out
        usage["cache_read_input_tokens"] += cached
        tokens = usage["by_model"].setdefault(model, [0, 0])
        tokens[0] += inp
        tokens[1] += out


def _create_anthropic(system: str, messages: list[dict], effort: str, schema: dict | None, model: str) -> str:
    global _client
    import anthropic
    if _client is None:
        _client = anthropic.Anthropic(max_retries=6)
    output_config = {"effort": effort}
    if schema:
        output_config["format"] = {"type": "json_schema", "schema": schema}
    resp = _client.messages.create(
        model=model,
        max_tokens=16000,
        system=system,
        messages=messages,
        output_config=output_config,
        cache_control={"type": "ephemeral"},
    )
    _count(model, resp.usage.input_tokens, resp.usage.output_tokens, resp.usage.cache_read_input_tokens or 0)
    if resp.stop_reason == "refusal":
        raise RefusalError(f"model refused ({resp.stop_details.category if resp.stop_details else 'no category'})")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("response hit max_tokens")
    return "".join(b.text for b in resp.content if b.type == "text").strip()


def _create_openai_compatible(system: str, messages: list[dict], schema: dict | None, model: str) -> str:
    global _client
    import openai
    if _client is None:
        _client = openai.OpenAI(base_url=BASE_URL, api_key=os.environ.get("LLM_API_KEY", "EMPTY"),
                                max_retries=6, timeout=900)
    extra = {"chat_template_kwargs": {"enable_thinking": False}}  # Qwen3.x switch; ignored by other templates
    if schema:
        # vLLM enforces the schema with guided decoding. Greedy, so labels are deterministic; no presence
        # penalty, which would bias later boolean fields away from a value already used.
        kwargs = {"temperature": 0, "response_format": {
            "type": "json_schema", "json_schema": {"name": "output", "schema": schema, "strict": True}}}
    else:  # Qwen3.8 model card's recommended non-thinking sampling
        kwargs = {"temperature": 0.7, "top_p": 0.8, "presence_penalty": 1.5}
        extra["top_k"] = 20
    resp = _client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system}, *messages],
        max_tokens=2048,
        extra_body=extra,
        **kwargs,
    )
    _count(model, resp.usage.prompt_tokens, resp.usage.completion_tokens)
    choice = resp.choices[0]
    if choice.finish_reason == "length":
        raise RuntimeError("response hit max_tokens")
    return re.sub(r"<think>.*?</think>", "", choice.message.content or "", flags=re.S).strip()


def _flatten(messages: list[dict]) -> str:
    """`claude -p` takes one prompt, so earlier turns are passed as a labeled transcript."""
    if len(messages) == 1:
        return messages[0]["content"]
    lines = ["Conversation so far. Your own earlier messages are marked YOU; the other person's are marked THEM.", ""]
    for m in messages:
        lines += [f"{'YOU' if m['role'] == 'assistant' else 'THEM'}: {m['content']}", ""]
    lines.append("Write your next message only, without a YOU: label.")
    return "\n".join(lines)


def _create_claude_code(system: str, messages: list[dict], effort: str, schema: dict | None, model: str) -> str:
    cmd = [CLAUDE_BIN, "-p", "--model", model, "--effort", effort, "--system-prompt", system,
           "--tools", "", "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands",
           "--no-session-persistence", "--output-format", "json"]
    if schema:
        cmd += ["--json-schema", json.dumps(schema)]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDECODE", "CLAUDE_CODE_"))}
    with tempfile.TemporaryDirectory() as cwd:  # empty cwd: no project CLAUDE.md or project memory
        p = subprocess.run(cmd, input=_flatten(messages), capture_output=True, text=True, encoding="utf-8",
                           cwd=cwd, env=env, timeout=900)
    if p.returncode != 0:
        raise RuntimeError(f"claude -p exited {p.returncode}: {(p.stderr or p.stdout)[-500:]}")
    out = json.loads(p.stdout)
    u = out.get("usage") or {}
    _count(model, u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0), u.get("output_tokens", 0),
           u.get("cache_read_input_tokens", 0))
    with _lock:
        usage["cli_cost_usd"] += out.get("total_cost_usd") or 0
    if out.get("stop_reason") == "refusal":
        raise RefusalError("model refused")
    if out.get("is_error") or out.get("subtype") != "success":
        raise RuntimeError(f"claude -p error ({out.get('subtype')}): {str(out.get('result'))[:300]}")
    return json.dumps(out["structured_output"]) if schema else out["result"].strip()


def _create(system: str, messages: list[dict], effort: str, schema: dict | None, model: str | None) -> str:
    model = model or MODEL
    if BACKEND == "openai-compatible":
        return _create_openai_compatible(system, messages, schema, model)  # effort has no equivalent here
    if BACKEND == "claude-code":
        return _create_claude_code(system, messages, effort, schema, model)
    return _create_anthropic(system, messages, effort, schema, model)


def chat(system: str, messages: list[dict], effort: str = "medium", model: str | None = None) -> str:
    return _create(system, messages, effort, None, model)


def json_call(system: str, prompt: str, schema: dict, effort: str = "high", model: str | None = None) -> dict:
    return json.loads(_create(system, [{"role": "user", "content": prompt}], effort, schema, model))


def cost_summary() -> str:
    models = ", ".join(sorted(usage["by_model"])) or MODEL
    tokens = (f"{usage['calls']} calls, {usage['input_tokens']:,} input tokens "
              f"({usage['cache_read_input_tokens']:,} cache reads), {usage['output_tokens']:,} output tokens")
    if BACKEND == "openai-compatible":
        return f"{tokens} on {models} at {BASE_URL} (self-hosted, no API cost)"
    if BACKEND == "claude-code":
        return f"{tokens} on {models}, billed to the Claude subscription (API-equivalent ${usage['cli_cost_usd']:.2f})"
    priced = {m: t for m, t in usage["by_model"].items() if m in PRICE_PER_MTOK}
    usd = sum((i * PRICE_PER_MTOK[m][0] + o * PRICE_PER_MTOK[m][1]) / 1e6 for m, (i, o) in priced.items())
    unpriced = "" if len(priced) == len(usage["by_model"]) else ", excluding models with no listed price"
    return f"{tokens} on {models}, ~${usd:.2f} (upper bound; cache reads are billed lower{unpriced})"
