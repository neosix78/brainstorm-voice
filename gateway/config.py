from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

GATEWAY_DIR = Path(__file__).resolve().parent
load_dotenv(GATEWAY_DIR / ".env")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    host: str = os.getenv("GATEWAY_HOST", "0.0.0.0")
    port: int = int(os.getenv("GATEWAY_PORT", "8795"))

    voicebox_url: str = os.getenv("VOICEBOX_URL", "http://127.0.0.1:17493").rstrip("/")
    whisper_model: str = os.getenv("VOICEBOX_WHISPER_MODEL", "turbo")
    language: str = os.getenv("VOICEBOX_LANGUAGE", "it")
    default_voice: str = os.getenv("DEFAULT_VOICE", "nicola").strip().lower()

    llm_local_url: str = os.getenv("LLM_LOCAL_URL", "http://127.0.0.1:8183/v1").rstrip("/")
    llm_local_model: str = os.getenv("LLM_LOCAL_MODEL", "gemma200k")
    llm_local_api_key: str = os.getenv("LLM_LOCAL_API_KEY", "").strip()
    llm_wake_status_url: str = os.getenv("LLM_WAKE_STATUS_URL", "http://127.0.0.1:8083/wake/status").rstrip("/")

    llm_cloud_url: str = os.getenv("LLM_CLOUD_URL", "https://api.openai.com/v1").rstrip("/")
    llm_cloud_model: str = os.getenv("LLM_CLOUD_MODEL", "gpt-4o-mini")
    llm_cloud_api_key: str = os.getenv("LLM_CLOUD_API_KEY", "").strip()

    fillers_enabled_default: bool = _env_bool("FILLERS_ENABLED_DEFAULT", True)
    # Soglia MINIMA (in ms) prima di un filler. Il modello veloce non deve essere interrotto:
    # i filleri si attivano SOLO quando la risposta tarda più di questo.
    filler_delay_ms: int = int(os.getenv("FILLER_DELAY_MS", "2500"))
    # Fattore adattivo: la soglia reale è max(filler_delay_ms, mediana TTFA recente * factor).
    # Più il modello è lento, più il filler aspetta; se è veloce, vale il floor sopra.
    filler_adaptive_factor: float = float(os.getenv("FILLER_ADAPTIVE_FACTOR", "1.5"))
    # Attesa ADDIZIONALE dopo il filler "primary" prima del "extended" (turni davvero bloccati).
    filler_min_gap_ms: int = int(os.getenv("FILLER_MIN_GAP_MS", "6000"))
    fillers_file: Path = Path(os.getenv("FILLERS_FILE", str(GATEWAY_DIR / "fillers.json")))

    notes_dir: Path = (GATEWAY_DIR / os.getenv("NOTES_DIR", "../notes")).resolve()
    obsidian_mirror_dir: Path | None = (
        Path(os.getenv("OBSIDIAN_MIRROR_DIR", "").strip()).expanduser().resolve()
        if os.getenv("OBSIDIAN_MIRROR_DIR", "").strip()
        else None
    )

    # Context retrieval (SecondBrain): base sempre veloce; base_plus_search fa retrieval per turno.
    context_enabled: bool = _env_bool("CONTEXT_ENABLED", True)
    context_mode: str = os.getenv("CONTEXT_MODE", "base")
    context_max_results: int = int(os.getenv("CONTEXT_MAX_RESULTS", "3"))

    # --- Provider Antigravity (agy CLI, Google AI Pro) — fase 4 ---------------
    # Default OFF: abilitato solo da .env (AGY_ENABLED=true). Rollback: rimettere false.
    agy_enabled: bool = _env_bool("AGY_ENABLED", False)
    agy_bin: str = os.getenv("AGY_BIN", str(Path.home() / ".local/bin/agy"))
    agy_model: str = os.getenv("AGY_MODEL", "gemini-4-carbon-low")
    agy_effort: str = os.getenv("AGY_EFFORT", "low")
    # Cutoff duro client (decisione A1 §14.9): i turni MCP reali misurano 39-63 s.
    agy_print_timeout_s: int = int(os.getenv("AGY_PRINT_TIMEOUT_S", "75"))
    agy_workspace_dir: str = os.getenv(
        "AGY_WORKSPACE_DIR", str(Path.home() / "brainstorm-agy-ws")
    )
    # Monitor quota: soglie di disabilitazione automatica del provider.
    agy_quota_poll_min: int = int(os.getenv("AGY_QUOTA_POLL_MIN", "15"))
    agy_quota_weekly_floor: float = float(os.getenv("AGY_QUOTA_WEEKLY_FLOOR", "0.15"))
    agy_quota_5h_floor: float = float(os.getenv("AGY_QUOTA_5H_FLOOR", "0.10"))
    # Fallback: dopo N errori consecutivi agy la sessione passa a Qwen (decisione A1 §14.5).
    agy_max_errors: int = int(os.getenv("AGY_MAX_ERRORS", "2"))


settings = Settings()
