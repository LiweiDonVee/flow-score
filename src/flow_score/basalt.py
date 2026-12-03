"""Optional target-token scoring with a locally installed Basalt 0.6.1."""

from __future__ import annotations

import atexit
import importlib
import json
import math
import os
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import RLock, Thread, Timer
from time import monotonic, perf_counter
from typing import Literal, get_args
from xml.etree import ElementTree

from mumble_rhyme.model import assemble_completion
from pydantic import Field

from .score import Data

BasaltBackend = Literal["basalt-gemma4-12b", "basalt-gemma4-26b"]
BACKENDS = get_args(BasaltBackend)
CONTEXT = 1024
SCORE_WIDTH = 16
_LOCK = RLock()
_PROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


class BasaltConfig(Data):
    runtime_dir: Path
    models: dict[BasaltBackend, Path]
    scratch_dir: Path
    cuda_bin: Path | None = None
    gpu: int = Field(default=0, ge=0, strict=True)
    min_free_mib: int = Field(default=14000, ge=1, strict=True)
    vram_reserve_26b_mib: Literal[1024, 1536] = 1024
    idle_seconds: float = Field(default=0, ge=0, le=60)

    @property
    def executable(self) -> Path:
        return self.runtime_dir / "bin" / ("basalt.exe" if os.name == "nt" else "basalt")


def _load_config() -> BasaltConfig:
    config_path = Path(os.getenv("FLOW_SCORE_BASALT_CONFIG", str(Path.home() / ".flow-score/basalt.json")))
    config_path = config_path.expanduser().resolve()
    if not config_path.is_file():
        raise RuntimeError(
            "Basalt needs a local config. Set FLOW_SCORE_BASALT_CONFIG or provide ~/.flow-score/basalt.json."
        )
    config = BasaltConfig.model_validate_json(config_path.read_text(encoding="utf-8-sig"))

    def resolve(path: Path) -> Path:
        return (config_path.parent / path.expanduser()).resolve()

    config.runtime_dir = resolve(config.runtime_dir)
    config.scratch_dir = resolve(config.scratch_dir)
    config.models = {name: resolve(path) for name, path in config.models.items()}
    if config.cuda_bin is not None:
        config.cuda_bin = resolve(config.cuda_bin)
    return config


def basalt_capabilities() -> dict:
    try:
        config = _load_config()
    except (RuntimeError, ValueError, OSError):
        return {"backends": list(BACKENDS), "status": "local_config_required"}
    return {
        "backends": list(BACKENDS), "status": "configured",
        "engine_exists": config.executable.is_file(),
        "model_files_exist": {
            name: name in config.models and config.models[name].is_file() for name in BACKENDS
        },
    }


@lru_cache(maxsize=2)
def _tokenizer(runtime: Path, model_path: Path, _model_mtime_ns: int):
    """Use the release's Python tools and the tokenizer sections from each model pack."""
    paths = sys.path[:]
    sys.path[:0] = [str(runtime), str(runtime / "tools")]
    try:
        modules = {}
        for name in ("model_file", "tokenizer", "serve.engine.modelfile", "serve.models.gemma4"):
            module = importlib.import_module(name)
            if not Path(module.__file__).resolve().is_relative_to(runtime):
                raise RuntimeError(f"Basalt's {name} module is already loaded from another location")
            modules[name] = module
        files = modules["serve.engine.modelfile"].tokenizer_files(
            modules["model_file"].ModelFile(str(model_path))
        )
        vocabulary = json.loads(files["vocab.json"])
        tokens = [""] * len(vocabulary)
        for text, index in vocabulary.items():
            tokens[index] = text
        tokenizer = modules["tokenizer"].Tokenizer(
            tokens, files["merges.txt"].decode("utf-8").split("\n"),
            json.loads(files["token_type.json"]), pre=json.loads(files["tokenizer.json"])["pre"],
        )
        template = modules["serve.models.gemma4"].Gemma4().template(files["chat_template.jinja"].decode("utf-8"))
        return tokenizer, template
    except KeyError as exc:
        raise RuntimeError(f"Basalt pack is missing a Gemma tokenizer field: {exc}") from exc
    finally:
        sys.path[:] = paths


def _lyric_prompt(template, intent: str) -> str:
    return template.render(
        [
            {"role": "system", "content": "You are an English songwriter. Write natural original English lyrics. "
                                         "Return only the lyric text requested, without explanation."},
            {"role": "user", "content": "Continue this lyric naturally."
                                       + (" Meaning and mood: " + intent if intent else "")},
        ],
        enable_thinking=False, bos_token="<bos>",
    )


@dataclass(frozen=True)
class _Token:
    position: int
    token_id: int
    start_byte: int
    end_byte: int
    section: Literal["candidate", "right"]


@dataclass(frozen=True)
class _Completion:
    ids: list[int]
    start_byte: int
    end_byte: int
    targets: list[_Token]


def _completion(tokenizer, prompt: str, left: str, candidate: str, right: str) -> _Completion:
    completion, start_char = assemble_completion(left, candidate, right)
    text = prompt + completion
    start_byte = len((prompt + completion[:start_char]).encode("utf-8"))
    end_byte = start_byte + len(candidate.encode("utf-8"))
    ids = tokenizer.encode(text, parse_special=True)
    if len(ids) + 8 > CONTEXT:
        raise ValueError(f"Basalt input exceeds {CONTEXT - 8} tokens; shorten the context or completion")
    pieces = [tokenizer.token_bytes(token_id) for token_id in ids]
    if b"".join(pieces) != text.encode("utf-8"):
        raise RuntimeError("Basalt tokenizer did not preserve the UTF-8 input")
    targets = []
    offset = 0
    for position, (token_id, piece) in enumerate(zip(ids, pieces)):
        end = offset + len(piece)
        if end > start_byte:
            targets.append(_Token(position, token_id, offset, end, "candidate" if offset < end_byte else "right"))
        offset = end
    if not targets or targets[0].position == 0 or targets[0].section != "candidate":
        raise ValueError("Basalt completion has no scoreable candidate tokens")
    return _Completion(ids, start_byte, end_byte, targets)


def _check_gpu(config: BasaltConfig) -> int:
    try:
        sample = subprocess.check_output(
            ["nvidia-smi", "-i", str(config.gpu), "-q", "-x"], timeout=8, creationflags=_PROCESS_FLAGS,
        )
        gpu = ElementTree.fromstring(sample).find("gpu")
        free = int(gpu.findtext("fb_memory_usage/free", "").split()[0])
    except (OSError, subprocess.SubprocessError, ElementTree.ParseError, AttributeError, IndexError, ValueError) as exc:
        raise RuntimeError(f"Cannot check free NVIDIA VRAM for Basalt GPU {config.gpu}: {exc}") from exc
    for name in gpu.findall("processes/process_info/process_name"):
        process = (name.text or "").replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
        if process in {"basalt", "python", "pythonw"} or process.startswith("python3."):
            raise RuntimeError(f"Basalt GPU {config.gpu} is already in use by {process}; wait for that job to finish")
    if free < config.min_free_mib:
        raise RuntimeError(
            f"Basalt GPU {config.gpu} has {free} MiB free, needs {config.min_free_mib} MiB before loading. "
            "Wait for the GPU to free up or explicitly choose another scoring backend."
        )
    return free


@contextmanager
def _gpu_lease(config: BasaltConfig):
    """Coordinate Flow Score CLI and MCP processes using the same scratch directory."""
    config.scratch_dir.mkdir(parents=True, exist_ok=True)
    with (config.scratch_dir / f"gpu-{config.gpu}.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                from msvcrt import LK_NBLCK, locking
                locking(lock.fileno(), LK_NBLCK, 1)
            else:
                from fcntl import LOCK_EX, LOCK_NB, flock
                flock(lock, LOCK_EX | LOCK_NB)
        except OSError as exc:
            raise RuntimeError(f"Another Flow Score scorer holds Basalt GPU {config.gpu}") from exc
        yield


def _read_scores(raw, targets: list[_Token]) -> list[dict]:
    rows = []
    for target in targets:
        fields = raw.readline().split()
        if len(fields) != 5:
            raise RuntimeError(f"Basalt did not return an exact score row at token {target.position}")
        try:
            source, token_id, logp = int(fields[0]), int(fields[1]), float(fields[2])
        except ValueError as exc:
            raise RuntimeError(f"Basalt returned an invalid score row at token {target.position}") from exc
        if (source, token_id) != (target.position - 1, target.token_id) or not math.isfinite(logp) or logp > 0:
            raise RuntimeError(f"Basalt score does not match the requested target at token {target.position}")
        rows.append(asdict(target) | {"logp": logp})
    if raw.read(1):
        raise RuntimeError("Basalt returned extra target scores")
    return rows


def _summary(rows: list[dict]) -> dict:
    total = math.fsum(row["logp"] for row in rows) if rows else None
    return {"tokens": len(rows), "sum_logp": total, "mean_logp": total / len(rows) if rows else None}


class _Engine:
    def __init__(self, config: BasaltConfig, backend: BasaltBackend, model_path: Path, model_mtime_ns: int):
        self.config, self.backend, self.model_mtime_ns = config, backend, model_mtime_ns
        self.resources = ExitStack()
        self.process = None
        self.reader = None
        self.messages = Queue()
        self.offset = 0
        self.info = {}
        self.expiry = None
        try:
            self.resources.enter_context(_gpu_lease(config))
            self.free_mib_before_load = _check_gpu(config)
            temp = Path(self.resources.enter_context(TemporaryDirectory(dir=config.scratch_dir, prefix="rank-")))
            self.scores = temp / "scores.tsv"
            self.errors = temp / "engine.log"
            log = self.resources.enter_context(self.errors.open("wb"))
            env = os.environ | {
                "TEMP": str(temp), "TMP": str(temp), "TMPDIR": str(temp),
                "CUDA_CACHE_PATH": str(config.scratch_dir / "cuda-cache"),
            }
            if config.cuda_bin is not None:
                env["PATH"] = str(config.cuda_bin) + os.pathsep + env.get("PATH", "")
            command = [
                str(config.executable), "--serve", "--model", str(model_path), "--gpu", str(config.gpu),
                "--max-context", str(CONTEXT), "--kv", "fp16", "--spec", "0", "--prompt-cache", "2",
                "--ppl-out", str(self.scores),
            ]
            if backend == "basalt-gemma4-26b":
                command += ["--expert-cache", "auto", "--vram-reserve-mib", str(config.vram_reserve_26b_mib)]
            started = perf_counter()
            self.process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, cwd=config.runtime_dir,
                env=env, text=True, encoding="utf-8", errors="replace", creationflags=_PROCESS_FLAGS,
            )
            self.reader = Thread(target=self._read_stdout, daemon=True)
            self.reader.start()
            ready = self._receive("READY ", timeout=120)
            self.startup_ms = (perf_counter() - started) * 1000
            if self.info.get("engine") != "0.6.1" or ready[1:2] != [str(CONTEXT)]:
                raise RuntimeError("Basalt scorer requires the tuned 0.6.1 protocol and context size")
        except BaseException:
            self.close()
            raise

    def _read_stdout(self) -> None:
        try:
            for line in self.process.stdout:
                self.messages.put(line)
        finally:
            self.messages.put(None)

    def _engine_error(self, problem: str) -> RuntimeError:
        with self.errors.open("rb") as log:
            log.seek(max(0, self.errors.stat().st_size - 4096))
            tail = log.read().decode("utf-8", errors="replace").splitlines()[-4:]
        detail = " | ".join(tail)
        return RuntimeError(f"Basalt {self.backend}: {problem}" + (f". Engine: {detail}" if detail else ""))

    def _receive(self, prefix: str, timeout: float) -> list[str]:
        deadline = monotonic() + timeout
        while True:
            try:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise Empty
                line = self.messages.get(timeout=remaining)
            except Empty as exc:
                raise self._engine_error(f"timed out waiting for {prefix.strip()}") from exc
            if line is None:
                raise self._engine_error(f"engine exited before {prefix.strip()}")
            if line.startswith("ERR"):
                raise self._engine_error(line.strip())
            if line.startswith(prefix):
                return line.split()
            if line.startswith("INFO "):
                self.info.update(word.split("=", 1) for word in line.split()[1:] if "=" in word)

    def score(self, completion: _Completion) -> dict:
        first = completion.targets[0].position
        token_ids = ",".join(map(str, completion.ids))
        try:
            self.process.stdin.write(f"GEN 1 score={first - 1} score_top=1 ppl_t={SCORE_WIDTH} {token_ids}\n")
            self.process.stdin.flush()
        except OSError as exc:
            raise self._engine_error("failed to submit the score request") from exc
        done = self._receive("DONE ", timeout=60)
        if len(done) <= 8 or done[1:3] != [str(len(completion.targets)), str(first)] or done[5] != "length":
            raise self._engine_error("unexpected native scoring completion")
        with self.scores.open("rb") as raw:
            raw.seek(self.offset)
            rows = _read_scores(raw, completion.targets)
            self.offset = raw.tell()
        return {
            "input_token_count": len(completion.ids),
            "candidate_byte_range": [completion.start_byte, completion.end_byte],
            "candidate": _summary([row for row in rows if row["section"] == "candidate"]),
            "right": _summary([row for row in rows if row["section"] == "right"]),
            "joint": _summary(rows),
            "tokens": rows,
            "prefix_tokens": first, "prefix_tokens_reused": int(done[8]),
        }

    def close(self) -> None:
        if self.expiry is not None:
            self.expiry.cancel()
        try:
            if self.process is not None:
                if self.process.poll() is None:
                    try:
                        self.process.stdin.write("QUIT\n")
                        self.process.stdin.flush()
                        self.process.wait(timeout=3)
                    except (OSError, subprocess.TimeoutExpired):
                        self.process.kill()
                        self.process.wait()
                self.process.stdin.close()
                if self.reader is not None:
                    self.reader.join(timeout=1)
                self.process.stdout.close()
        finally:
            self.resources.close()


_engine: _Engine | None = None


def release_basalt(engine: _Engine | None = None) -> None:
    global _engine
    with _LOCK:
        if _engine is not None and (engine is None or (
            _engine is engine and engine.expiry is not None and monotonic() >= engine.idle_deadline
        )):
            installed, _engine = _engine, None
            installed.close()


def score_basalt(backend: BasaltBackend, candidates: list[str], left: str, right: str, intent: str) -> dict:
    global _engine
    config = _load_config()
    model_path = config.models.get(backend)
    if model_path is None or not model_path.is_file():
        raise RuntimeError(f"Configure an existing .basalt model file for {backend}")
    if not config.executable.is_file():
        raise RuntimeError("Basalt executable is missing from the configured release bin directory")
    if config.cuda_bin is not None and not config.cuda_bin.is_dir():
        raise RuntimeError("The configured Basalt CUDA runtime directory does not exist")
    model_mtime_ns = model_path.stat().st_mtime_ns
    with _LOCK:
        if _engine is not None and (
            _engine.config != config or _engine.backend != backend or _engine.model_mtime_ns != model_mtime_ns
        ):
            release_basalt()
        started = perf_counter()
        tokenizer, template = _tokenizer(config.runtime_dir, model_path, model_mtime_ns)
        prompt = _lyric_prompt(template, intent)
        completions = [_completion(tokenizer, prompt, left, text, right) for text in candidates]
        tokenization_ms = (perf_counter() - started) * 1000
        warm = _engine is not None and _engine.process.poll() is None
        if not warm:
            release_basalt()
            _engine = _Engine(config, backend, model_path, model_mtime_ns)
            # Run before TemporaryDirectory's exit finalizer, after the engine closes its OS handles.
            atexit.unregister(release_basalt)
            atexit.register(release_basalt)
        engine = _engine
        if engine.expiry is not None:
            engine.expiry.cancel()
            engine.expiry = None
        try:
            started = perf_counter()
            rows = [
                {"input_index": index, "text": text} | engine.score(completion)
                for index, (text, completion) in enumerate(zip(candidates, completions))
            ]
            batch_ms = (perf_counter() - started) * 1000
            if config.idle_seconds:
                engine.idle_deadline = monotonic() + config.idle_seconds
                engine.expiry = Timer(config.idle_seconds, release_basalt, args=(engine,))
                engine.expiry.daemon = True
                engine.expiry.start()
            else:
                release_basalt()
            return {
                "model_file": model_path.name,
                "token_offsets": "UTF-8 bytes of the full templated input; end exclusive",
                "input_scores": rows,
                "runtime": {
                    "engine": engine.info, "warm": warm, "startup_ms": None if warm else engine.startup_ms,
                    "tokenization_ms": tokenization_ms, "score_batch_ms": batch_ms,
                    "free_mib_before_load": engine.free_mib_before_load, "idle_seconds": config.idle_seconds,
                },
            }
        except BaseException:
            release_basalt()
            raise
