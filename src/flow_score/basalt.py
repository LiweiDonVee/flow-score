"""Optional target-token scoring with a locally installed Basalt runtime."""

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

from . import _basalt_qwen4 as qwen4
from .score import Data

GemmaBackend = Literal["basalt-gemma4-12b", "basalt-gemma4-26b"]
BasaltBackend = GemmaBackend | Literal["basalt-qwen4-35b-a3b-nvfp4"]
BACKENDS = (*get_args(GemmaBackend), qwen4.BACKEND)
CONTEXT = 1024
SCORE_WIDTH = 16
_LOCK = RLock()
_PROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
_EXE_NAME = "basalt.exe" if os.name == "nt" else "basalt"


class Qwen4Config(Data):
    runtime_dir: Path
    model: Path
    expert_profile: Path
    cuda_bins: list[Path] = Field(default_factory=list)
    co_resident_basalt: Path | None = None
    min_free_mib: int = Field(default=3200, ge=1, strict=True)


class BasaltConfig(Data):
    runtime_dir: Path | None = None
    models: dict[GemmaBackend, Path] = Field(default_factory=dict)
    scratch_dir: Path
    cuda_bin: Path | None = None
    gpu: int = Field(default=0, ge=0, strict=True)
    min_free_mib: int = Field(default=14000, ge=1, strict=True)
    vram_reserve_26b_mib: Literal[1024, 1536] = 1024
    idle_seconds: float = Field(default=0, ge=0, le=60)
    qwen4: Qwen4Config | None = None


@dataclass(frozen=True)
class _Runtime:
    directory: Path
    model: Path
    cuda_bins: tuple[Path, ...]
    min_free_mib: int
    version: str = "0.6.1"
    commit: str | None = None
    context: int = CONTEXT
    score_width: int = SCORE_WIDTH
    prompt_cache: int = 2
    token_separator: str = ","
    flags: tuple[str, ...] = ()
    co_resident_basalt: Path | None = None

    @property
    def executable(self) -> Path:
        return self.directory / "bin" / _EXE_NAME


def _runtime(config: BasaltConfig, backend: BasaltBackend) -> _Runtime:
    if backend == qwen4.BACKEND:
        setup = config.qwen4
        if setup is None:
            raise RuntimeError("Configure the qwen4 section of the local Basalt config")
        if not setup.expert_profile.is_file():
            raise RuntimeError("The configured Qwen4 expert profile does not exist")
        return _Runtime(
            setup.runtime_dir, setup.model, tuple(setup.cuda_bins), setup.min_free_mib,
            version="0.6.2", commit=qwen4.ENGINE_COMMIT, context=qwen4.CONTEXT, score_width=2,
            prompt_cache=0, token_separator=" ", co_resident_basalt=setup.co_resident_basalt,
            flags=("--prefill", "16", "--mmap-experts", "--ple-io", "direct", "--expert-profile",
                   str(setup.expert_profile), "--expert-cache", "8", "--adapt-every", "0"),
        )
    model = config.models.get(backend)
    if config.runtime_dir is None or model is None:
        raise RuntimeError(f"Configure a Basalt release and model file for {backend}")
    flags = ()
    if backend == "basalt-gemma4-26b":
        flags = ("--expert-cache", "auto", "--vram-reserve-mib", str(config.vram_reserve_26b_mib))
    return _Runtime(config.runtime_dir, model, (config.cuda_bin,) if config.cuda_bin else (),
                    config.min_free_mib, flags=flags)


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

    config.scratch_dir = resolve(config.scratch_dir)
    config.models = {name: resolve(path) for name, path in config.models.items()}
    if config.runtime_dir is not None:
        config.runtime_dir = resolve(config.runtime_dir)
    if config.cuda_bin is not None:
        config.cuda_bin = resolve(config.cuda_bin)
    if config.qwen4 is not None:
        setup = config.qwen4
        setup.runtime_dir = resolve(setup.runtime_dir)
        setup.model = resolve(setup.model)
        setup.expert_profile = resolve(setup.expert_profile)
        setup.cuda_bins = [resolve(path) for path in setup.cuda_bins]
        if setup.co_resident_basalt is not None:
            setup.co_resident_basalt = resolve(setup.co_resident_basalt)
    return config


def basalt_capabilities() -> dict:
    try:
        config = _load_config()
    except (RuntimeError, ValueError, OSError):
        return {"backends": list(BACKENDS), "status": "local_config_required"}
    result = {
        "backends": list(BACKENDS), "status": "configured",
        "engine_exists": config.runtime_dir is not None and (config.runtime_dir / "bin" / _EXE_NAME).is_file(),
        "model_files_exist": {name: name in config.models and config.models[name].is_file()
                              for name in get_args(GemmaBackend)},
    }
    setup = config.qwen4
    result["model_files_exist"][qwen4.BACKEND] = setup is not None and setup.model.is_file()
    if setup is not None:
        result["qwen4"] = {
            "engine_exists": (setup.runtime_dir / "bin" / _EXE_NAME).is_file(),
            "expert_profile_exists": setup.expert_profile.is_file(),
            "context_tokens": qwen4.CONTEXT, "max_input_tokens": qwen4.CONTEXT - 8, "prompt_cache_slots": 0,
        }
    return result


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


def _lyric_messages(intent: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": "You are an English songwriter. Write natural original English lyrics. "
                                     "Return only the lyric text requested, without explanation."},
        {"role": "user", "content": "Continue this lyric naturally."
                                   + (" Meaning and mood: " + intent if intent else "")},
    ]


def _lyric_prompt(template, intent: str) -> str:
    return template.render(_lyric_messages(intent), enable_thinking=False, bos_token="<bos>")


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


def _completion(tokenizer, prompt: str, left: str, candidate: str, right: str, *, context: int = CONTEXT,
                prompt_ids: list[int] | None = None) -> _Completion:
    completion, start_char = assemble_completion(left, candidate, right)
    text = prompt + completion
    start_byte = len((prompt + completion[:start_char]).encode("utf-8"))
    end_byte = start_byte + len(candidate.encode("utf-8"))
    ids = (tokenizer.encode(text, parse_special=True) if prompt_ids is None
           else prompt_ids + qwen4.encode_text(tokenizer, completion))
    if len(ids) + 8 > context:
        raise ValueError(f"Basalt input has {len(ids)} tokens; the {context}-token configuration allows "
                         f"{context - 8} input tokens. Shorten the context or completion.")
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


def _check_gpu(config: BasaltConfig, runtime: _Runtime) -> int:
    try:
        sample = subprocess.check_output(
            ["nvidia-smi", "-i", str(config.gpu), "-q", "-x"], timeout=8, creationflags=_PROCESS_FLAGS,
        )
        gpu = ElementTree.fromstring(sample).find("gpu")
        free = int(gpu.findtext("fb_memory_usage/free", "").split()[0])
    except (OSError, subprocess.SubprocessError, ElementTree.ParseError, AttributeError, IndexError, ValueError) as exc:
        raise RuntimeError(f"Cannot check free NVIDIA VRAM for Basalt GPU {config.gpu}: {exc}") from exc
    for name in gpu.findall("processes/process_info/process_name"):
        executable = Path(name.text or "")
        process = executable.name.lower().removesuffix(".exe")
        if process in {"basalt", "python", "pythonw"} or process.startswith("python3."):
            if process == "basalt" and executable == runtime.co_resident_basalt:
                continue
            raise RuntimeError(f"Basalt GPU {config.gpu} is already in use by {process}; wait for that job to finish")
    if free < runtime.min_free_mib:
        raise RuntimeError(
            f"Basalt GPU {config.gpu} has {free} MiB free, needs {runtime.min_free_mib} MiB before loading. "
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
    def __init__(self, config: BasaltConfig, backend: BasaltBackend, runtime: _Runtime, model_mtime_ns: int):
        self.config, self.backend, self.model_mtime_ns = config, backend, model_mtime_ns
        self.runtime = runtime
        self.resources = ExitStack()
        self.process = None
        self.reader = None
        self.messages = Queue()
        self.offset = 0
        self.info = {}
        self.expiry = None
        try:
            self.resources.enter_context(_gpu_lease(config))
            self.free_mib_before_load = _check_gpu(config, runtime)
            temp = Path(self.resources.enter_context(TemporaryDirectory(dir=config.scratch_dir, prefix="rank-")))
            self.scores = temp / "scores.tsv"
            self.errors = temp / "engine.log"
            log = self.resources.enter_context(self.errors.open("wb"))
            env = os.environ | {
                "TEMP": str(temp), "TMP": str(temp), "TMPDIR": str(temp),
                "CUDA_CACHE_PATH": str(config.scratch_dir / "cuda-cache"),
            }
            if runtime.cuda_bins:
                env["PATH"] = os.pathsep.join([*map(str, runtime.cuda_bins), env.get("PATH", "")])
            command = [
                str(runtime.executable), "--serve", "--model", str(runtime.model), "--gpu", str(config.gpu),
                "--max-context", str(runtime.context), "--kv", "fp16", "--spec", "0", "--prompt-cache",
                str(runtime.prompt_cache), "--ppl-out", str(self.scores), *runtime.flags,
            ]
            started = perf_counter()
            self.process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, cwd=runtime.directory,
                env=env, text=True, encoding="utf-8", errors="replace", creationflags=_PROCESS_FLAGS,
            )
            self.reader = Thread(target=self._read_stdout, daemon=True)
            self.reader.start()
            ready = self._receive("READY ", timeout=120)
            self.startup_ms = (perf_counter() - started) * 1000
            if self.info.get("engine") != runtime.version or ready[1:2] != [str(runtime.context)]:
                raise RuntimeError(f"Basalt scorer requires the tuned {runtime.version} protocol and context size")
            commit = self.info.get("commit", "")
            if runtime.commit and (len(commit) < 7 or not runtime.commit.startswith(commit)):
                raise RuntimeError(f"Basalt Qwen4 scoring requires the local engine at {runtime.commit[:7]}")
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

    def _request(self, completion: _Completion, score_top: int = 1) -> int:
        first = completion.targets[0].position
        token_ids = self.runtime.token_separator.join(map(str, completion.ids))
        command = f"GEN 1 score={first - 1} score_top={score_top} ppl_t={self.runtime.score_width} {token_ids}\n"
        try:
            self.process.stdin.write(command)
            self.process.stdin.flush()
        except OSError as exc:
            raise self._engine_error("failed to submit the score request") from exc
        done = self._receive("DONE ", timeout=60)
        if len(done) <= 8 or done[1:3] != [str(len(completion.targets)), str(first)] or done[5] != "length":
            raise self._engine_error("unexpected native scoring completion")
        return int(done[8])

    def score(self, completion: _Completion) -> dict:
        reused = self._request(completion)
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
            "prefix_tokens": completion.targets[0].position, "prefix_tokens_reused": reused,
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
    runtime = _runtime(config, backend)
    if not runtime.model.is_file():
        raise RuntimeError(f"Configure an existing .basalt model file for {backend}")
    if not runtime.executable.is_file():
        raise RuntimeError("Basalt executable is missing from the configured release bin directory")
    if any(not directory.is_dir() for directory in runtime.cuda_bins):
        raise RuntimeError("The configured Basalt CUDA runtime directory does not exist")
    model_mtime_ns = runtime.model.stat().st_mtime_ns
    with _LOCK:
        if _engine is not None and (
            _engine.config != config or _engine.backend != backend or _engine.model_mtime_ns != model_mtime_ns
        ):
            release_basalt()
        started = perf_counter()
        if backend == qwen4.BACKEND:
            tokenizer = qwen4.load_tokenizer(runtime.directory, runtime.model, model_mtime_ns)
            prompt, prompt_ids = qwen4.chat_prefix(tokenizer, _lyric_messages(intent))
        else:
            tokenizer, template = _tokenizer(runtime.directory, runtime.model, model_mtime_ns)
            prompt, prompt_ids = _lyric_prompt(template, intent), None
        completions = [
            _completion(tokenizer, prompt, left, text, right, context=runtime.context, prompt_ids=prompt_ids)
            for text in candidates
        ]
        tokenization_ms = (perf_counter() - started) * 1000
        warm = _engine is not None and _engine.process.poll() is None
        if not warm:
            release_basalt()
            _engine = _Engine(config, backend, runtime, model_mtime_ns)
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
                "model_file": runtime.model.name,
                "token_offsets": "UTF-8 bytes of the full templated input; end exclusive",
                "input_scores": rows,
                "runtime": {
                    "engine": engine.info, "warm": warm, "startup_ms": None if warm else engine.startup_ms,
                    "tokenization_ms": tokenization_ms, "score_batch_ms": batch_ms,
                    "free_mib_before_load": engine.free_mib_before_load, "idle_seconds": config.idle_seconds,
                    "context_tokens": runtime.context, "prompt_cache_slots": runtime.prompt_cache,
                    "score_window": runtime.score_width,
                },
            }
        except BaseException:
            release_basalt()
            raise
