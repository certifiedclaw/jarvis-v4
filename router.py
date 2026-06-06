"""
router.py — JARVIS v3 LLM Router
Wraps Ollama with smart model routing, streaming, vision support.
Merges: llm_router.py + llm_router(2).py + llmrouter.py from jarvis-v2
"""
from __future__ import annotations
import json, logging, subprocess
from typing import Generator
import requests

logger = logging.getLogger(__name__)

_DEEP_KEYWORDS = {
    "explain", "analyze", "analyse", "compare", "design", "architecture",
    "write", "create", "generate", "essay", "code", "debug", "fix",
    "summarize", "summarise", "plan", "strategy", "research", "why",
    "implement", "refactor", "optimize", "document", "evaluate",
}


class LLMRouter:
    def __init__(self, config=None) -> None:
        from config import get_config
        self._cfg = config or get_config()
        self.ollama_url    = self._cfg.ollama_url
        self.fast_model    = self._cfg.fast_model
        self.deep_model    = self._cfg.deep_model
        self.vision_model  = self._cfg.vision_model
        self.auto_route    = bool(self._cfg.get("llm.auto_route", True))
        self.route_threshold = int(self._cfg.get("llm.route_threshold", 400))
        self.temperature   = float(self._cfg.get("llm.temperature", 0.7))
        self.num_ctx       = int(self._cfg.get("llm.num_ctx", 8192))
        self.timeout       = int(self._cfg.get("llm.timeout_seconds", 120))

    # ── Health ────────────────────────────────────────────────────────────────
    def is_online(self) -> bool:
        try:
            return requests.get(f"{self.ollama_url}/api/tags", timeout=3).status_code == 200
        except Exception:
            return False

    def get_available_models(self) -> list[str]:
        try:
            r = requests.get(f"{self.ollama_url}/api/tags", timeout=4)
            return [m["name"] for m in r.json().get("models", [])]
        except Exception:
            return []

    def pull_model(self, model: str, progress_cb=None) -> bool:
        try:
            result = subprocess.run(["ollama", "pull", model],
                                    capture_output=False, timeout=600)
            return result.returncode == 0
        except Exception as e:
            logger.warning("Pull failed %s: %s", model, e)
            return False

    # ── Routing ───────────────────────────────────────────────────────────────
    def route(self, prompt: str) -> str:
        if not self.auto_route:
            return self.fast_model
        words = set(prompt.lower().split())
        score = (len(prompt)
                 + prompt.count(",") * 10
                 + len(words & _DEEP_KEYWORDS) * 100
                 + (50 if "?" in prompt and len(prompt) > 80 else 0))
        return self.deep_model if score > self.route_threshold else self.fast_model

    # ── Chat ──────────────────────────────────────────────────────────────────
    def chat(self, messages: list[dict], model: str | None = None,
             stream: bool = True) -> Generator[str, None, None]:
        if model is None:
            last = next((m["content"] for m in reversed(messages)
                         if m["role"] == "user"), "")
            model = self.route(last)

        payload = {
            "model": model, "messages": messages, "stream": stream,
            "options": {"temperature": self.temperature, "num_ctx": self.num_ctx},
        }
        try:
            resp = requests.post(f"{self.ollama_url}/api/chat",
                                 json=payload, stream=stream, timeout=self.timeout)
            resp.raise_for_status()
            if stream:
                for raw in resp.iter_lines():
                    if not raw:
                        continue
                    data = json.loads(raw)
                    tok = data.get("message", {}).get("content", "")
                    if tok:
                        yield tok
                    if data.get("done"):
                        break
            else:
                yield resp.json()["message"]["content"]
        except requests.exceptions.ConnectionError:
            yield ("\n⚠️  Ollama not running.\n"
                   "Fix: open a terminal and run:  ollama serve\n"
                   "Then pull a model:  ollama pull qwen3:8b")
        except requests.exceptions.Timeout:
            yield "\n⚠️  Ollama timed out — model may still be loading."
        except Exception as e:
            logger.error("LLM error: %s", e)
            yield f"\n⚠️  LLM error: {e}"

    def chat_sync(self, messages: list[dict], model: str | None = None) -> str:
        return "".join(self.chat(messages, model=model, stream=False))

    def describe_image(self, image_b64: str, prompt: str = "Describe this image.") -> Generator[str, None, None]:
        msgs = [{"role": "user", "content": prompt, "images": [image_b64]}]
        yield from self.chat(msgs, model=self.vision_model)
