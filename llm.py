"""Step 1: one place for every LLM call (NVIDIA or any OpenAI-compatible API).

Settings come from environment variables or .env next to this file:
  F2S_LLM_BASE_URL, F2S_MODEL, F2S_LLM_API_KEY, F2S_MODEL_FALLBACKS (comma list), F2S_LLM_EXTRA_BODY (JSON)
The Streamlit page can pass its own key with set_key(); the key is never printed or saved.

    python llm.py      -> prints provider/model (not the key) and makes one test call
"""
import base64, json, os, pathlib, re, time
import imageio.v3 as iio
import requests


def _load_dotenv(path=pathlib.Path(__file__).with_name(".env")):
    if path.exists():
        for line in path.read_text().splitlines():
            k, sep, v = line.partition("=")
            if sep and not k.strip().startswith("#"):
                os.environ.setdefault(k.strip(), v.strip().strip("'\""))


_load_dotenv()

# Providers that speak the OpenAI-style chat API. The model must accept images (the diagnosis sends video frames).
# Only "nvidia" has been tested end to end in this project; the others are untested defaults (override with env vars
# F2S_<PROVIDER>_MODEL, e.g. F2S_OPENAI_MODEL).
PROVIDERS = {
    "nvidia": {"label": "NVIDIA", "prefixes": ["nvapi-"], "base": "https://integrate.api.nvidia.com/v1",
               "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
               "extra": {"reasoning_effort": "none", "response_format": {"type": "json_object"}}, "tested": True},
    "anthropic": {"label": "Anthropic (Claude)", "prefixes": ["sk-ant-"], "base": "https://api.anthropic.com/v1",
                  "model": "claude-sonnet-5-5", "extra": {}, "tested": False},
    "openrouter": {"label": "OpenRouter", "prefixes": ["sk-or-"], "base": "https://openrouter.ai/api/v1",
                   "model": "anthropic/claude-sonnet-5-5", "extra": {}, "tested": False},
    "openai": {"label": "OpenAI", "prefixes": ["sk-"], "base": "https://api.openai.com/v1",
               "model": "gpt-5", "extra": {}, "tested": False},
    "gemini": {"label": "Google Gemini", "prefixes": ["AIza"], "base": "https://generativelanguage.googleapis.com/v1beta/openai",
               "model": "gemini-3.6-flash", "extra": {}, "tested": False},
}


def detect_provider(key: str) -> str | None:
    """Recognise the provider from the key's prefix (more specific prefixes first: sk-ant- before sk-)."""
    for name, p in sorted(PROVIDERS.items(), key=lambda kv: -max(len(x) for x in kv[1]["prefixes"])):
        if any(key.startswith(x) for x in p["prefixes"]):
            return name
    return None


_ENV = {"base": os.environ.get("F2S_LLM_BASE_URL", "").rstrip("/"), "model": os.environ.get("F2S_MODEL", ""),
        "fallbacks": [m.strip() for m in os.environ.get("F2S_MODEL_FALLBACKS", "").split(",") if m.strip()],
        "extra": json.loads(os.environ.get("F2S_LLM_EXTRA_BODY") or "{}")}
RETRYABLE = {429, 500, 502, 503, 504}
BASE_URL, MODEL, FALLBACKS, EXTRA_BODY, PROVIDER = "", "", [], {}, None
_key = ""
last_model = None


def set_key(key: str, provider: str | None = None):
    """Use a key (typed into the web page or from .env; kept in memory only) and configure its provider.
    provider=None -> detect from the key. A key matching .env's own key keeps the .env settings."""
    global _key, BASE_URL, MODEL, FALLBACKS, EXTRA_BODY, PROVIDER
    _key = (key or "").strip()
    name = provider if provider in PROVIDERS else detect_provider(_key)
    if _key and _key == os.environ.get("F2S_LLM_API_KEY", "") and _ENV["base"] and (provider in (None, name)):
        BASE_URL, MODEL, FALLBACKS, EXTRA_BODY = _ENV["base"], _ENV["model"], _ENV["fallbacks"], _ENV["extra"]
        PROVIDER = name or "custom (.env)"
        return
    p = PROVIDERS.get(name) if name else None
    if p:
        BASE_URL, MODEL = p["base"], os.environ.get(f"F2S_{name.upper()}_MODEL", p["model"])
        FALLBACKS, EXTRA_BODY, PROVIDER = [], dict(p["extra"]), name
    else:                                               # unknown key format: fall back to the .env endpoint, if any
        BASE_URL, MODEL, FALLBACKS, EXTRA_BODY = _ENV["base"], _ENV["model"], _ENV["fallbacks"], _ENV["extra"]
        PROVIDER = "custom (.env)" if _ENV["base"] else None


def provider_label() -> str:
    return PROVIDERS[PROVIDER]["label"] if PROVIDER in PROVIDERS else (PROVIDER or "unknown")


set_key(os.environ.get("F2S_LLM_API_KEY", ""))


def has_llm() -> bool:
    return bool(_key and BASE_URL and MODEL)


def _call(content: list, max_tokens: int) -> str:
    global last_model
    errors = []
    for model in [MODEL] + FALLBACKS:
        body = {"model": model, "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": content}], **EXTRA_BODY}
        for attempt in range(2):
            try:
                r = requests.post(f"{BASE_URL}/chat/completions", json=body, timeout=90,
                                  headers={"Authorization": f"Bearer {_key}"})
            except requests.RequestException as e:
                errors.append(f"{model}: {type(e).__name__}")
                break
            if r.ok:
                last_model = model
                return r.json()["choices"][0]["message"].get("content") or ""
            errors.append(f"{model}: HTTP {r.status_code} {r.text[:120]}")
            if r.status_code not in RETRYABLE:
                break
            time.sleep(2)
    raise RuntimeError(f"all models failed: {errors}")


def _parse_json(text: str):
    m = re.search(r"[\{\[].*[\}\]]", text, re.S)
    if not m:
        raise ValueError(f"no JSON in LLM reply: {text[:200]!r}")
    return json.loads(m.group(0))


def llm_json(prompt: str, images: list | None = None, max_tokens: int = 2048):
    """Send text (+ optional [(caption, HxWx3 uint8 image)]) and return the parsed JSON object.
    If the reply is not valid JSON, ask once more with the error."""
    if not has_llm():
        raise RuntimeError("no LLM key set")
    content = []
    for caption, img in images or []:
        b64 = base64.b64encode(iio.imwrite("<bytes>", img, extension=".jpg")).decode()
        content += [{"type": "text", "text": caption},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}]
    content.append({"type": "text", "text": prompt + "\n\nReply with ONE JSON object only, no prose."})
    out = _call(content, max_tokens)
    try:
        return _parse_json(out)
    except (ValueError, json.JSONDecodeError) as e:
        content[-1]["text"] += f"\n\nYour previous reply was not valid JSON ({e}). Send valid JSON only."
        return _parse_json(_call(content, max_tokens))


if __name__ == "__main__":
    print(f"provider={provider_label()}  base_url={BASE_URL}  model={MODEL}  key found: {'yes' if _key else 'no'}")
    for k in ("nvapi-abc", "sk-ant-abc", "sk-or-abc", "sk-proj-abc", "AIzaabc", "weird"):
        print(f"  detect({k!r}) -> {detect_provider(k)}")
    if has_llm():
        t = time.time()
        print(llm_json('Return {"ok": true, "model": "<your model name>"}'), f"({time.time() - t:.1f} s, {last_model})")
