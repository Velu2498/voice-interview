"""Factories for the three models. To swap one, change only its create_* function.

Each factory returns a Pipecat service, so main.py never needs to know which
model is behind it.
"""

import asyncio
import dataclasses
import importlib.util
import platform
import sys
import types
from functools import lru_cache

import aiohttp
import numpy as np
from faster_whisper import WhisperModel
from loguru import logger
from pipecat.services.llm_service import LLMService
from pipecat.services.ollama.llm import OLLamaLLMService
from pipecat.services.stt_service import STTService
from pipecat.services.tts_service import TTSService
from pipecat.utils.text.transforms.strip_markdown import strip_markdown

from config import Config

# On Apple silicon, Pipecat's Whisper module imports mlx_whisper, a large package that only
# its separate MLX service uses. This app uses faster-whisper, so an empty stand-in is enough.
if (
    platform.system() == "Darwin"
    and platform.machine() == "arm64"
    and importlib.util.find_spec("mlx_whisper") is None
):
    sys.modules["mlx_whisper"] = types.ModuleType("mlx_whisper")

from pipecat.services.whisper.stt import WhisperSTTService  # noqa: E402

# --- Speech to text ---------------------------------------------------------


@lru_cache(maxsize=1)
def _whisper_model(name: str, device: str, compute_type: str) -> WhisperModel:
    logger.info(f"Loading Whisper {name} on {device} ({compute_type})")
    return WhisperModel(name, device=device, compute_type=compute_type)


class _SharedWhisperSTTService(WhisperSTTService):
    """Pipecat's Whisper service, using one model for every interview.

    The stock service loads the model again for each connection.
    """

    def _load(self):
        self._model = _whisper_model(self._settings.model, self._device, self._compute_type)


def create_stt(cfg: Config) -> STTService:
    return _SharedWhisperSTTService(
        device=cfg.stt_device,
        compute_type=cfg.stt_compute_type,
        ttfs_p99_latency=cfg.stt_p99_secs,
        settings=WhisperSTTService.Settings(model=cfg.stt_model),
    )


# --- Language model ---------------------------------------------------------


def create_llm(cfg: Config, system_prompt: str) -> LLMService:
    # A thin subclass of Pipecat's OpenAI service, pointed at Ollama's /v1 API.
    return OLLamaLLMService(
        base_url=cfg.llm_base_url,
        settings=OLLamaLLMService.Settings(
            model=cfg.llm_model,
            system_instruction=system_prompt,
            temperature=cfg.llm_temperature,
            max_tokens=cfg.llm_max_tokens,
        ),
    )


# --- Text to speech ---------------------------------------------------------

# Removes any markdown the LLM writes in spite of the prompt.
_TRANSFORMS = [("*", strip_markdown)]


def _create_kokoro(cfg: Config) -> TTSService:
    import pipecat.services.kokoro.tts as kokoro

    # As with Whisper: load the model once rather than once per interview.
    if not hasattr(kokoro.Kokoro, "cache_info"):
        kokoro.Kokoro = lru_cache(maxsize=1)(kokoro.Kokoro)

    return kokoro.KokoroTTSService(
        text_transforms=_TRANSFORMS,
        settings=kokoro.KokoroTTSService.Settings(voice=cfg.kokoro_voice, speed=cfg.kokoro_speed),
    )


def _create_piper(cfg: Config) -> TTSService:
    from pipecat.services.piper.tts import PiperTTSService

    return PiperTTSService(
        use_cuda=cfg.piper_use_cuda,
        text_transforms=_TRANSFORMS,
        settings=PiperTTSService.Settings(voice=cfg.piper_voice),
    )


_TTS = {"kokoro": _create_kokoro, "piper": _create_piper}


def create_tts(cfg: Config) -> TTSService:
    return _TTS[cfg.tts_provider](cfg)


# --- Startup ----------------------------------------------------------------


async def _run_tts_once(cfg: Config) -> None:
    async for frame in create_tts(cfg).run_tts("Ready.", "warmup"):
        if error := getattr(frame, "error", None):
            raise RuntimeError(error)


async def preload(cfg: Config) -> Config:
    """Download, load and run every model once, so the first turn is not slow.

    Returns the config with any fallback applied.
    """

    def run_whisper(c: Config):
        model = _whisper_model(c.stt_model, c.stt_device, c.stt_compute_type)
        segments, _ = model.transcribe(np.zeros(16000, dtype=np.float32), language="en")
        list(segments)

    try:
        await asyncio.to_thread(run_whisper, cfg)
    except Exception as e:
        if cfg.stt_device != "cuda":
            raise
        logger.warning(f"Whisper failed on the GPU, using small.en on the CPU instead: {e}")
        cfg = dataclasses.replace(
            cfg,
            stt_device="cpu",
            stt_model="small.en",
            stt_compute_type="int8",
            stt_p99_secs=max(cfg.stt_p99_secs, 2.5),
        )
        await asyncio.to_thread(run_whisper, cfg)

    logger.info(f"Loading {cfg.tts_provider} voice")
    try:
        await _run_tts_once(cfg)
    except Exception as e:
        if cfg.tts_provider == "piper":
            raise
        logger.warning(f"Kokoro failed, using Piper instead: {e}")
        cfg = dataclasses.replace(cfg, tts_provider="piper")
        await _run_tts_once(cfg)

    if problem := await llm_problem(cfg):
        logger.warning(problem)
    else:
        logger.info(f"Loading {cfg.llm_model} in Ollama")
        await _load_ollama_model(cfg)
    return cfg


def _ollama_url(cfg: Config) -> str:
    return cfg.llm_base_url.removesuffix("/v1")


async def _load_ollama_model(cfg: Config) -> None:
    """A generate request without a prompt makes Ollama load the model."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=300)) as http:
            async with http.post(
                f"{_ollama_url(cfg)}/api/generate", json={"model": cfg.llm_model}
            ) as response:
                response.raise_for_status()
                await response.read()
    except Exception as e:
        logger.warning(f"Could not preload the LLM, so the first turn will be slower: {e!r}")


async def llm_problem(cfg: Config) -> str | None:
    """Say what stops the LLM from answering, or None if it is ready."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as http:
            async with http.get(f"{_ollama_url(cfg)}/api/tags") as response:
                response.raise_for_status()
                models = {m["name"] for m in (await response.json())["models"]}
    except Exception:
        return f"Can't reach Ollama at {_ollama_url(cfg)}. Start it with: ollama serve"

    wanted = cfg.llm_model if ":" in cfg.llm_model else f"{cfg.llm_model}:latest"
    if wanted not in models:
        return f"The model {cfg.llm_model} isn't installed. Run: ollama pull {cfg.llm_model}"
    return None
