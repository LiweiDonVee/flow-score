"""Local, host-configured Gemma 4 E2B lyric scoring. No weights or torch in the host."""

from __future__ import annotations

import atexit
import json
import os
import subprocess
import sys
import unicodedata
from pathlib import Path
from queue import Empty, Queue
from threading import RLock, Thread, Timer, current_thread
from typing import Literal
from functools import lru_cache

from mumble_rhyme.model import assemble_completion
from pydantic import Field, ValidationError

from .score import Data

BACKEND = "gemma4-e2b-rap"
CONFIG_ENV = "FLOW_SCORE_SCORING_CONFIG"
MAX_TOKENS = 256
_LOCK = RLock()
_worker = None


class Settings(Data):
    english_rap_default: bool = Field(default=False, strict=True)
    python: Path | None = None
    base: Path | None = None
    adapter: Path | None = None
    dependencies: Path | None = None
    scratch_dir: Path | None = None
    adapter_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    preference: Path | None = None
    preference_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    continuation: Path | None = None
    continuation_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    device: Literal["cpu", "cuda"] = "cpu"
    threads: int = Field(default=6, ge=1, le=64, strict=True)


def settings() -> Settings:
    override = os.getenv(CONFIG_ENV)
    path = Path(override).expanduser() if override else Path(sys.prefix) / "flow-score-scoring.json"
    if not override and not path.exists():
        return Settings()
    try:
        stat = path.stat()
        config = _read_settings(str(path), stat.st_mtime_ns, stat.st_size)
    except (OSError, ValidationError, UnicodeError) as exc:
        raise RuntimeError(f"Check the local Flow Score scoring configuration ({CONFIG_ENV})") from exc
    return config


@lru_cache(maxsize=8)
def _read_settings(path_name: str, mtime_ns: int, size: int) -> Settings:
    """Parse a config once per file revision while preserving live replacement."""
    path = Path(path_name)
    config = Settings.model_validate_json(path.read_text(encoding="utf-8-sig"))
    for key in ("python", "base", "adapter", "dependencies", "scratch_dir", "preference", "continuation"):
        value = getattr(config, key)
        if value is not None:
            setattr(config, key, (path.parent / value.expanduser()).resolve())
    return config


def _configured(config: Settings) -> bool:
    return bool(
        config.python and config.python.is_file() and config.scratch_dir and config.adapter_sha256
        and config.base and (config.base / "model.safetensors").is_file()
        and (config.base / "tokenizer.json").is_file() and (config.base / "config.json").is_file()
        and config.adapter and (config.adapter / "adapter_model.safetensors").is_file()
        and (config.adapter / "adapter_config.json").is_file()
        and (not config.dependencies or config.dependencies.is_dir())
        and ((config.preference is None and config.preference_sha256 is None)
             or (config.preference and config.preference_sha256 and config.preference.is_file()))
        and ((config.continuation is None and config.continuation_sha256 is None)
             or (config.preference and config.continuation and config.continuation_sha256
                 and config.continuation.is_file()))
    )


def capabilities() -> dict:
    config = settings()
    return {
        "english_rap_default": BACKEND if config.english_rap_default else "mumble-rhyme",
        "selection": "auto routes Latin-script lyric candidates and context on this English rap host",
        "legacy": "mumble-rhyme", "generation": "mumble-rhyme",
        BACKEND: {"configured": _configured(config), "device": config.device,
                  "adapter_sha256": config.adapter_sha256, "max_text_tokens": MAX_TOKENS,
                  "scope": "score_only", "status_check": "paths_only",
                  **({"preference_sha256": config.preference_sha256} if config.preference_sha256 else {}),
                  **({"continuation_sha256": config.continuation_sha256, "continuation_scope": "left_only"}
                     if config.continuation_sha256 else {})},
    }


def default_for(texts: list[str], left: str, right: str) -> bool:
    """Script guard, not a genre or language classifier. Intent may be in another language."""
    if not settings().english_rap_default:
        return False
    if not all(any(ch.isalpha() for ch in text) for text in texts):
        return False
    return all("LATIN" in unicodedata.name(ch, "") for text in [*texts, left, right]
               for ch in text if ch.isalpha())


class _Worker:
    def __init__(self, config: Settings):
        self.config = config
        scratch = config.scratch_dir
        scratch.mkdir(parents=True, exist_ok=True)
        env = {k: v for k, v in os.environ.items() if "TOKEN" not in k.upper() and "API_KEY" not in k.upper()}
        env.update({k: str(scratch) for k in ("TEMP", "TMP", "TMPDIR", "HF_HOME", "HF_HUB_CACHE",
                                                "TORCH_HOME", "TORCHINDUCTOR_CACHE_DIR", "CUDA_CACHE_PATH")})
        env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                   HF_HUB_DISABLE_PROGRESS_BARS="1", TOKENIZERS_PARALLELISM="false")
        if config.device == "cpu":
            env["CUDA_VISIBLE_DEVICES"] = "-1"
        self.proc = subprocess.Popen(
            [str(config.python), "-I", "-B", "-u", "-X", "utf8", str(Path(__file__).with_name("_e2b_worker.py"))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, cwd=scratch,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        self.replies = Queue()
        self.timer = None
        Thread(target=self._read, daemon=True).start()
        self._send(config.model_dump(mode="json") | {"max_tokens": MAX_TOKENS})

    def _read(self):
        try:
            for line in self.proc.stdout:
                self.replies.put(line)
        finally:
            self.replies.put(None)

    def _send(self, data):
        self.proc.stdin.write((json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
        self.proc.stdin.flush()

    def score(self, batch):
        if self.timer:
            self.timer.cancel()
        self._send(batch)
        try:
            line = self.replies.get(timeout=240)
        except Empty as exc:
            raise RuntimeError(f"{BACKEND} timed out after 240 s") from exc
        if line is None:
            raise RuntimeError(f"{BACKEND} worker exited. Check the configured Python, dependencies and RAM.")
        try:
            reply = json.loads(line)
        except ValueError as exc:
            raise RuntimeError(f"Invalid {BACKEND} worker response") from exc
        if "error" in reply:
            kind = ValueError if reply.get("invalid_request") else RuntimeError
            raise kind(f"{BACKEND}: {reply['error']}")
        self.timer = Timer(60, release_e2b, args=(self,))
        self.timer.daemon = True
        self.timer.start()
        return reply

    def close(self):
        if self.timer:
            self.timer.cancel()
        if self.proc.poll() is None:
            self.proc.terminate()
        self.proc.wait()
        self.proc.stdout.close()
        try:
            self.proc.stdin.close()
        except OSError:
            pass


def release_e2b(expired=None):
    global _worker
    with _LOCK:
        if _worker is not None and (expired is None or (
            expired is _worker and _worker.timer is not None and _worker.timer is current_thread()
        )):
            closing, _worker = _worker, None
            closing.close()


atexit.register(release_e2b)


def score_e2b(candidates: list[str], left: str, right: str, intent: str) -> dict:
    global _worker
    config = settings()
    if not _configured(config):
        raise RuntimeError(f"Configure the local Python, Gemma base and pinned rap adapter via {CONFIG_ENV}. "
                           "No substitute model was used.")
    prefix = (intent + "\n" if intent else "") + left
    batch = []
    for text in candidates:
        full, start = assemble_completion(prefix, text, right)
        batch.append({"full": full, "start": start, "end": start + len(text)})
    with _LOCK:
        try:
            if _worker is None or _worker.config != config:
                release_e2b()
                _worker = _Worker(config)
            # Intent alone is not preceding lyrics. Even punctuation on the right uses the R2 path.
            use_continuation = bool(config.continuation and left.strip() and not right)
            payload = {"items": batch, "continuation": True} if use_continuation else batch
            result = _worker.score(payload)
            if len(result["input_scores"]) != len(candidates):
                raise RuntimeError("Gemma changed the number of candidates")
            if config.preference_sha256 and (
                result.get("preference_sha256") != config.preference_sha256 or any(
                    "context_adjustment" not in row for row in result["input_scores"]
                )
            ):
                raise RuntimeError("Gemma did not return the configured context preference evidence")
            expected = config.continuation_sha256 if use_continuation else None
            if (result.get("continuation_sha256") != expected or
                    result.get("continuation_scope") != ("left_only" if expected else None) or any(
                        ("continuation" in row.get("context_components", {})) != use_continuation
                        for row in result["input_scores"]
                    )):
                raise RuntimeError("Gemma returned inconsistent continuation evidence")
            for index, (row, text) in enumerate(zip(result["input_scores"], candidates)):
                row.update(input_index=index, text=text)
            result["intent_mode"] = "plain_text_preceding_line" if intent else "none"
            return result
        except BaseException:
            release_e2b()
            raise
