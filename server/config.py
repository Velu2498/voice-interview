"""All settings, read from environment variables or server/.env."""

import os
from dataclasses import dataclass
from pathlib import Path

import ctranslate2
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))


def _str(name: str, default: str) -> str:
    # An empty value in .env means "use the default".
    return os.getenv(name, "").strip() or default


def _number(name: str, default, cast):
    raw = _str(name, str(default))
    try:
        return cast(raw)
    except ValueError:
        raise SystemExit(f"Invalid {name}={raw!r} in .env: expected a number") from None


def _choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
    value = _str(name, default).lower()
    if value not in allowed:
        raise SystemExit(f"Invalid {name}={value!r} in .env: use one of {', '.join(allowed)}")
    return value


def _cuda_available() -> bool:
    try:
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def _ice_servers() -> tuple[dict, ...]:
    """STUN and TURN servers, in the form that browsers use."""
    servers = []
    for url in filter(None, (u.strip() for u in _str("ICE_SERVERS", "").split(","))):
        server = {"urls": url}
        if url.startswith("turn"):
            server["username"] = _str("TURN_USERNAME", "")
            server["credential"] = _str("TURN_PASSWORD", "")
        servers.append(server)
    return tuple(servers)


@dataclass(frozen=True)
class Config:
    # Server
    host: str
    port: int
    log_level: str
    ice_servers: tuple[dict, ...]
    # Speech to text
    stt_model: str
    stt_device: str  # "cuda" or "cpu", already resolved from "auto"
    stt_compute_type: str
    stt_p99_secs: float
    # Language model
    llm_base_url: str
    llm_model: str
    llm_temperature: float
    llm_max_tokens: int
    # Text to speech
    tts_provider: str
    kokoro_voice: str
    kokoro_speed: float
    piper_voice: str
    piper_use_cuda: bool
    # Conversation
    max_questions: int
    vad_stop_secs: float
    turn_max_silence_secs: float


def load_config() -> Config:
    device = _choice("STT_DEVICE", "auto", ("auto", "cuda", "cpu"))
    if device == "auto":
        device = "cuda" if _cuda_available() else "cpu"
    gpu = device == "cuda"

    return Config(
        host=_str("HOST", "127.0.0.1"),
        port=_number("PORT", 7860, int),
        log_level=_str("LOG_LEVEL", "INFO").upper(),
        ice_servers=_ice_servers(),
        stt_model=_str("STT_MODEL", "distil-large-v3" if gpu else "small.en"),
        stt_device=device,
        stt_compute_type=_str("STT_COMPUTE_TYPE", "float16" if gpu else "int8"),
        stt_p99_secs=_number("STT_P99_SECS", 1.0 if gpu else 2.5, float),
        llm_base_url=_str("LLM_BASE_URL", "http://localhost:11434/v1").rstrip("/"),
        llm_model=_str("LLM_MODEL", "llama3.1:8b"),
        llm_temperature=_number("LLM_TEMPERATURE", 0.6, float),
        llm_max_tokens=_number("LLM_MAX_TOKENS", 200, int),
        tts_provider=_choice("TTS_PROVIDER", "kokoro", ("kokoro", "piper")),
        kokoro_voice=_str("KOKORO_VOICE", "af_heart"),
        kokoro_speed=_number("KOKORO_SPEED", 1.0, float),
        piper_voice=_str("PIPER_VOICE", "en_US-ryan-medium"),
        piper_use_cuda=_choice("PIPER_USE_CUDA", "false", ("true", "false")) == "true",
        max_questions=max(1, _number("MAX_QUESTIONS", 7, int)),
        vad_stop_secs=_number("VAD_STOP_SECS", 0.5, float),
        turn_max_silence_secs=_number("TURN_MAX_SILENCE_SECS", 3.0, float),
    )
