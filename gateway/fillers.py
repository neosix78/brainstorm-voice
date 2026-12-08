from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import httpx

from voicebox_client import VOICES, VoiceBoxClient

log = logging.getLogger("brainstorm.fillers")


@dataclass(frozen=True)
class FillerClip:
    text: str
    pcm: bytes
    sample_rate: int
    bucket: str


class FillerEngine:
    """Pre-synthesizes and serves ultra-low-latency Italian conversational fillers."""

    def __init__(self, fillers_file: Path, voicebox: VoiceBoxClient) -> None:
        self.fillers_file = fillers_file
        self.voicebox = voicebox
        self._phrases: dict[str, list[str]] = {"primary": [], "extended": []}
        # Key: (voice_key, text) -> (pcm_bytes, sample_rate)
        self._cache: dict[tuple[str, str], tuple[bytes, int]] = {}
        self._warm_task: "asyncio.Task[int] | None" = None
        self._last_warm_try: float = 0.0
        # vkey -> monotonic time prima del quale NON riprovare il warm-up
        # (voce che sta fallendo: es. clone Qwen che carica).
        self._voice_cooldown: dict[str, float] = {}
        self.reload_phrases()

    def reload_phrases(self) -> None:
        if not self.fillers_file.exists():
            self._phrases = {
                "primary": ["Sì, aspetta un attimo solo.", "Allora, vediamo."],
                "extended": ["Ci sono quasi, un secondo."],
            }
            return
        data = json.loads(self.fillers_file.read_text(encoding="utf-8"))
        self._phrases = {
            "primary": [p.strip() for p in data.get("primary", []) if p.strip()],
            "extended": [p.strip() for p in data.get("extended", []) if p.strip()],
        }

    @property
    def cached_count(self) -> int:
        return len(self._cache)

    @staticmethod
    def _kokoro_voices() -> list[str]:
        """Voci usate dai filleri: solo kokoro (istantanee e in RAM). I cloni
        Qwen NON vengono scaldati ne' serviti per i filleri (#10.3): la loro
        sintesi (4-20 s di GPU remota) andava in gara con la TTS della
        risposta vera e con gli altri turni (log 07/12: filler e timeout jerry
        che si rincorrevano)."""
        return [k for k, spec in VOICES.items() if spec.get("engine") == "kokoro"]

    def ensure_warmed(self, cooldown_s: float = 30.0) -> None:
        """Riavvia il warm-up in background se la cache e' vuota (o vuota per
        qualche voce). Il warm-up all'avvio del servizio fallisce silenziosamente
        quando VoiceBox non e' ancora su (log 26/11: 0 clip, mai piu' riprovato):
        cosi' il primo utente che si connetta con VoiceBox viva se li ricostruisce.
        Le voci che stanno fallendo restano in cooldown: senza di che ogni
        richiesta rilancia un warm-up che picchia VoiceBox di 500 in 50 ms e
        interfere coi turni veri (log 02/12 07:59)."""
        if self._warm_task is not None and not self._warm_task.done():
            return
        now = time.monotonic()
        pending = [
            vkey for vkey in self._kokoro_voices()
            if not any(k[0] == vkey for k in self._cache)
            and now >= self._voice_cooldown.get(vkey, 0.0)
        ]
        if not pending:
            return
        if now - self._last_warm_try < cooldown_s:
            return
        self._last_warm_try = now
        self._warm_task = asyncio.create_task(self.warm_up(pending))

    async def warm_up(self, voices: list[str] | None = None) -> int:
        # Solo kokoro: i filleri sono serviti da questa cache e get_filler si
        # rifiuta esplicitamente per le voci qwen (#10.3), quindi scaldarle
        # sarebbe solo carico sprecato sul server remoto.
        target_voices = voices or self._kokoro_voices()
        warmed = 0
        for v in target_voices:
            vkey, _ = self.voicebox.resolve_voice(v)
            voice_warmed = 0
            voice_failures = 0
            for bucket in ("primary", "extended"):
                for phrase in self._phrases.get(bucket, []):
                    key = (vkey, phrase)
                    if key in self._cache:
                        continue
                    try:
                        pcm, sr = await self.voicebox.synthesize_pcm(phrase, vkey)
                        if pcm:
                            self._cache[key] = (pcm, sr)
                            warmed += 1
                            voice_warmed += 1
                    except (httpx.ConnectError, httpx.RemoteProtocolError) as exc:
                        # Host irraggiungibile: non ha senso iterare altre 50
                        # frasse con 5s di connect-timeout ciascuna (finding #10.2).
                        log.warning("Filler warm-up interrotto (%s): %s", vkey, exc)
                        self._voice_cooldown[vkey] = time.monotonic() + 120.0
                        log.info("Filler engine warmed up: %d clips ready in RAM", warmed)
                        return warmed
                    except Exception as exc:
                        # Un filler non sintetizzato non deve bloccare gli altri:
                        # passa alla frase successiva.
                        voice_failures += 1
                        log.warning("Filler warm-up failed (%s / %s): %s", vkey, phrase, exc)
                        continue
            if voice_warmed == 0 and voice_failures > 0:
                # Voce che sta fallendo in blocco (es. Qwen in caricamento):
                # cooldown, cosi' ensure_warmed non la rilancia a ogni richiesta.
                self._voice_cooldown[vkey] = time.monotonic() + 120.0
        log.info("Filler engine warmed up: %d clips ready in RAM", warmed)
        return warmed

    def choose_phrase(self, bucket: str, recent: deque[str]) -> str | None:
        pool = self._phrases.get(bucket) or self._phrases.get("primary") or []
        if not pool:
            return None
        candidates = [p for p in pool if p not in recent]
        if not candidates:
            candidates = list(pool)
        choice = random.choice(candidates)
        recent.append(choice)
        return choice

    async def get_filler(self, voice_key: str, bucket: str, recent: deque[str]) -> FillerClip | None:
        if self.voicebox.is_silent(voice_key):
            # Voce "none": nessun filler, il turno resta muto.
            return None
        vkey, _ = self.voicebox.resolve_voice(voice_key)
        phrase = self.choose_phrase(bucket, recent)
        if not phrase:
            return None

        cached = self._cache.get((vkey, phrase))
        if cached:
            pcm, sr = cached
            return FillerClip(text=phrase, pcm=pcm, sample_rate=sr, bucket=bucket)

        # Cache buca o voce mai scaldata: riprova il warm-up in background per
        # i filleri successivi, poi tenta la sintesi al volo.
        self.ensure_warmed()
        if VOICES.get(vkey, {}).get("engine") != "kokoro":
            # Qwen al volo = 4-20 s di GPU in GARA con la TTS della risposta
            # vera: meglio nessun filler che una risposta mezza muta (#10.3).
            return None
        # Fallback: synthesize on the fly and cache for next time
        try:
            pcm, sr = await self.voicebox.synthesize_pcm(phrase, vkey)
            if pcm:
                self._cache[(vkey, phrase)] = (pcm, sr)
                return FillerClip(text=phrase, pcm=pcm, sample_rate=sr, bucket=bucket)
        except Exception as exc:
            log.warning("On-the-fly filler synthesis failed: %s", exc)
        return None
