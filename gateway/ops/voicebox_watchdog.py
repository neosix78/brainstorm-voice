#!/usr/bin/env python3
"""Watchdog VoiceBox: verifica che la TTS SIA DAVVERO viva e la riavvia se appesa.

Lezione 2026-11-24: /health risponde "healthy" anche quando il motore e' impallato
(le generazioni restano in status=generating per sempre). Quindi il test di
vivacita' reale e' UNA SINTESI REALE via /generate/stream con timeout stretto
(l'endpoint scavalca la coda seriale, quindi un podcast in corso non da' falsi
positivi). Due probe fallite -> riavvio del container via SSH -> attesa recovery
-> notifica Telegram.

Eseguito dal timer systemd utente `voicebox-watchdog.timer` (ogni 2 minuti).
Uscita: 0 = sana (o ripresa), 2 = ancora giu' dopo il riavvio.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import httpx

VOICEBOX_URL = os.getenv("VOICEBOX_URL", "http://127.0.0.1:17493").rstrip("/")
SSH_HOST = os.getenv("VOICEBOX_SSH_HOST", "localhost")
CONTAINER = os.getenv("VOICEBOX_CONTAINER", "voicebox")
PROFILE_ID = os.getenv("VOICEBOX_PROFILE_ID", "")  # profile ID del tuo VoiceBox (env VOICEBOX_PROFILE_ID)
ENGINE = os.getenv("VOICEBOX_ENGINE", "kokoro")
PROBE_TIMEOUT = float(os.getenv("VOICEBOX_PROBE_TIMEOUT", "12"))
# Il riavvio reale del container + caricamento kokoro puo' superare i 150 s
# (misurato 2026-11-24: ~2,5 min). 240 s di finestra di recovery.
RECOVER_TIMEOUT = float(os.getenv("VOICEBOX_RECOVER_TIMEOUT", "240"))
COOLDOWN_S = float(os.getenv("VOICEBOX_RESTART_COOLDOWN", "300"))
TELEGRAM_SCRIPT = os.getenv("TELEGRAM_SCRIPT", ""  # script invio Telegram (env TELEGRAM_SCRIPT); vuoto = nessun alert esterno)
TELEGRAM_CHAT = os.getenv("TELEGRAM_CHAT", "")
STATE_FILE = Path(os.getenv("VOICEBOX_WD_STATE", str(Path.home() / ".state/voicebox_watchdog.last_restart")))

log = lambda *a: print(datetime.now().isoformat(timespec="seconds"), *a, flush=True)


def probe() -> bool:
    """Una sintesi reale, breve, con timeout stretto. True se torna audio WAV."""
    try:
        r = httpx.post(
            f"{VOICEBOX_URL}/generate/stream",
            json={"profile_id": PROFILE_ID, "text": "ping watchdog",
                  "language": "it", "engine": ENGINE},
            timeout=httpx.Timeout(PROBE_TIMEOUT, connect=4.0),
        )
        return r.status_code == 200 and r.content.startswith(b"RIFF")
    except Exception as exc:  # noqa: BLE001
        log("probe fallita:", type(exc).__name__, str(exc)[:80])
        return False


def health_loaded() -> bool:
    try:
        r = httpx.get(f"{VOICEBOX_URL}/health", timeout=5.0)
        return bool(r.json().get("model_loaded"))
    except Exception:  # noqa: BLE001
        return False


def restart_container() -> tuple[int, str]:
    p = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", SSH_HOST,
         f"docker restart {CONTAINER}"],
        capture_output=True, text=True, timeout=90,
    )
    return p.returncode, (p.stdout + p.stderr).strip()[:200]


def notify(text: str) -> None:
    if not TELEGRAM_SCRIPT or not TELEGRAM_CHAT:
        return  # alert esterno non configurato
    try:
        subprocess.run(
            [sys.executable, TELEGRAM_SCRIPT, "--chat-id", TELEGRAM_CHAT, "--text", text],
            capture_output=True, text=True, timeout=30,
        )
    except Exception as exc:  # noqa: BLE001
        log("notify fallita:", exc)


def last_restart_age() -> float:
    try:
        return time.time() - STATE_FILE.stat().st_mtime
    except FileNotFoundError:
        return 1e9


def main() -> int:
    if probe():
        return 0

    time.sleep(3.0)
    if probe():
        log("probe 2 ok: hiccup transitorio, nessun riavvio")
        return 0

    age = last_restart_age()
    if age < COOLDOWN_S:
        log(f"ancora giu', ma riavvio fatto {int(age)}s fa (cooldown {int(COOLDOWN_S)}s): passo")
        return 2

    log("sintesi morta x2: riavvio container", CONTAINER, "su", SSH_HOST)
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.touch()
    rc, out = restart_container()
    if rc != 0:
        log("ssh/docker restart fallito:", out)
        notify("⚠️ VoiceBox giù e il watchdog NON è riuscito a riavviarla via SSH. Intervento manuale.")
        return 2

    t0 = time.monotonic()
    while time.monotonic() - t0 < RECOVER_TIMEOUT:
        time.sleep(5.0)
        # Solo la probe (sintesi reale) e' il segnale di readiness: /health
        # riporta model_loaded=false finche' la voce kokoro non viene usata.
        if probe():
            log(f"VoiceBox recuperata in {time.monotonic()-t0:.0f}s")
            notify(f"✅ VoiceBox era impallata (sintesi morta). Il watchdog l'ha riavviato: di nuovo operativa in {time.monotonic()-t0:.0f}s.")
            return 0

    log("VoiceBox NON recuperata dopo il riavvio")
    notify("❌ VoiceBox giù: il watchdog l'ha riavviata ma non è tornata operativa. Serve intervento manuale (ssh sul server VoiceBox; docker logs voicebox).")
    return 2


if __name__ == "__main__":
    sys.exit(main())
