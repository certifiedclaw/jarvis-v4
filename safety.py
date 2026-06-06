"""
safety.py — JARVIS v3 Safety & Verification Layer
Merges: jarvis_safety.py + core_verifier.py from jarvis-v2
"""
from __future__ import annotations
import logging, os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)
_HIGH_RISK = {"delete", "shell", "write_file", "rm", "rmdir", "run_shell"}


@dataclass
class VerificationResult:
    success: bool
    message: str = ""
    details: dict = field(default_factory=dict)


class SafetyLayer:
    def __init__(self, config=None) -> None:
        from config import get_config
        self._cfg = config or get_config()
        self._confirm_cb: Callable[[str], bool] | None = None

    def set_confirm_callback(self, cb: Callable[[str], bool]) -> None:
        self._confirm_cb = cb

    def is_path_allowed(self, path: str | Path) -> bool:
        try:
            target = Path(os.path.expanduser(str(path))).resolve()
            for allowed in self._cfg.allowed_paths:
                try:
                    target.relative_to(Path(allowed).resolve())
                    return True
                except ValueError:
                    continue
        except Exception:
            pass
        return False

    def requires_confirmation(self, operation: str) -> bool:
        return operation.lower() in (set(self._cfg.confirm_on) | _HIGH_RISK)

    def request_confirmation(self, operation: str, detail: str = "") -> bool:
        msg = f"JARVIS wants to perform: {operation}"
        if detail:
            msg += f"\n\n{detail}"
        if self._confirm_cb:
            return self._confirm_cb(msg)
        logger.warning("High-risk op '%s' denied (no UI callback)", operation)
        return False

    def verify_tool_result(self, tool: str, args: dict, result: str) -> VerificationResult:
        if not result or not result.strip():
            return VerificationResult(False, "Empty result")
        failure_phrases = [
            "error:", "traceback", "exception", "not found",
            "permission denied", "failed:", "no such file", "timed out", "⚠️",
        ]
        lower = result.lower()
        for phrase in failure_phrases:
            if phrase in lower:
                return VerificationResult(False, f"Failure phrase: '{phrase}'",
                                          {"tool": tool})
        return VerificationResult(True, "OK")


_safety: SafetyLayer | None = None

def get_safety(config=None) -> SafetyLayer:
    global _safety
    if _safety is None:
        _safety = SafetyLayer(config)
    return _safety
