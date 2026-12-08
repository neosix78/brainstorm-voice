from __future__ import annotations

import array
import asyncio
import io
import logging
import os
import struct
import time
import wave
from typing import Any

import httpx

log = logging.getLogger("brainstorm.voicebox")

# Picco digitale target (0..1) dopo il guadagno: normalizza il volume perché i
# profili RVC/Kokoro escono bassi (picco ~0.10), evitando al tempo stesso la
# saturazione (clamp int16).
_VOLUME_PEAK = float(os.getenv("VOICEBOX_VOLUME_PEAK", "0.85"))

# Timeout di sintesi per engine: Kokoro risponde in <1 s, i cloni Qwen zero-shot
# stanno 3-6 s a voce libera ma sotto carico arrivano a 10-20 s (misurato 07/12:
# turno bloccato 20 s prima del fallback su kokoro). Tetto qwen a 8 s: meglio
# ripiegare su kokoro in fretta che far marcire il turno.
_TTS_TIMEOUT = float(os.getenv("VOICEBOX_TTS_TIMEOUT", "8"))
_TTS_TIMEOUT_QWEN = float(os.getenv("VOICEBOX_TTS_TIMEOUT_QWEN", "8"))

VOICES: dict[str, dict[str, Any]] = {
    # Voce "silenzio": il turno risponde SOLO in testo (transcript), nessuna
    # sintesi né filler. I punti di sintesi sono cortocircuitati qui e nei
    # chiamanti che controllano `if pcm:`.
    "none": {
        "profile_id": None,
        "engine": "none",
        "label": "Nessuna voce (solo testo)",
    },
    "nicola": {
        "profile_id": os.getenv("VOICEBOX_NICOLA_PROFILE", ""),
        "engine": "kokoro",
        "label": "Nicola (Kokoro veloce)",
    },
    "sara": {
        "profile_id": os.getenv("VOICEBOX_SARA_PROFILE", ""),
        "engine": "kokoro",
        "label": "Sara (Kokoro veloce)",
    },
    # Voci Qwen zero-shot personalizzate (sample propri). Timbro = voce reale,
    # pronuncia = modello base -> correggere nel testo se serve.
    "jerry": {
        "profile_id": os.getenv("VOICEBOX_JERRY_PROFILE", ""),
        "engine": "qwen",
        "label": "Jerry (voce Qwen personalizzata)",
    },
    # Voce Qwen zero-shot personalizzata (sample propri).
    # Pronuncia = modello base -> correggere nel testo.
    "giorgetta": {
        "profile_id": os.getenv("VOICEBOX_GIORGETTA_PROFILE", ""),
        "engine": "qwen",
        "label": "Giorgetta (voce Qwen personalizzata)",
    },
}

_WHISPER_HALLUCINATIONS = {
    "sottotitoli",
    "sottotitoli creati dalla comunità amara.org",
    "sottotitoli e revisione a cura di qtss",
    "grazie per la visione",
    "grazie per aver guardato",
    "iscriviti al canale",
    "thank you",
    "thanks for watching",
    "you",
    "bye",
    "...",
    ".",
    "",
}


def pcm16_to_wav(pcm_bytes: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def wav_to_pcm16_mono(wav_bytes: bytes) -> tuple[bytes, int]:
    """Extract raw 16-bit signed LE mono PCM and sample_rate from a WAV payload."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        sample_rate = wf.getframerate()
        frames = wf.readframes(wf.getnframes())

    if sampwidth != 2:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth} bytes")

    if channels == 1:
        return frames, sample_rate

    # Downmix multi-channel PCM16 to mono safely using stdlib struct
    sample_count = len(frames) // 2
    samples = struct.unpack(f"<{sample_count}h", frames)
    mono = [
        int(sum(samples[i : i + channels]) / channels)
        for i in range(0, sample_count - (channels - 1), channels)
    ]
    return struct.pack(f"<{len(mono)}h", *mono), sample_rate


def is_hallucination(text: str) -> bool:
    cleaned = text.strip().lower().strip(".,!?;:\"'()[]")
    return cleaned in _WHISPER_HALLUCINATIONS or len(cleaned) < 2


def _normalize_wav_peak(wav_bytes: bytes, target_peak: float = 0.85) -> bytes:
    """Riscalta un WAV PCM 16-bit mono finché il picco non si avvicina a target_peak.

    Clampando a int16 non satura. No-op se il già sufficientemente alto o se il
    formato non è supportato. Serve a portare a livello udibile profili che escono
    bassi (RVC/Kokoro ~0.10).
    """
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            channels = wf.getnchannels()
            sample_rate = wf.getframerate()
            frames = wf.readframes(wf.getnframes())
        if channels != 1 or len(frames) < 2 or len(frames) % 2 != 0:
            return wav_bytes
        samples = array.array("h")
        samples.frombytes(frames)
        peak = max((s if s >= 0 else -s) for s in samples)
        if peak == 0:
            return wav_bytes
        target = int(target_peak * 32767)
        if peak >= target:
            return wav_bytes
        factor = min(target / peak, 64.0)
        scaled = array.array("h", (max(-32768, min(32767, int(s * factor))) for s in samples))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(scaled.tobytes())
        return buf.getvalue()
    except ValueError:
        return wav_bytes


class VoiceBoxClient:
    def __init__(
        self,
        base_url: str,
        language: str = "it",
        whisper_model: str = "turbo",
        default_voice: str = "nicola",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.language = language
        self.whisper_model = whisper_model
        self.default_voice = default_voice if default_voice in VOICES else "nicola"
        # keepalive_expiry basso: VoiceBox remoto chiude le connessioni
        # idle e il pool le ricaricava "a meta'": RemoteProtocolError "Server
        # disconnected without sending a response" a meta' turno (log 02/12).
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(45.0, connect=5.0),
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=4, keepalive_expiry=8.0),
        )

    async def close(self) -> None:
        await self._client.aclose()

    def resolve_voice(self, requested: str | None) -> tuple[str, dict[str, Any]]:
        key = (requested or "").strip().lower()
        if key in VOICES:
            return key, VOICES[key]
        return self.default_voice, VOICES[self.default_voice]

    def is_silent(self, voice_key: str | None) -> bool:
        """True se la voce richiesta è "none": il turno deve restare muto."""
        return self.resolve_voice(voice_key)[0] == "none"

    def tts_timeout_for(self, voice_key: str | None) -> float:
        _, spec = self.resolve_voice(voice_key)
        return _TTS_TIMEOUT_QWEN if spec["engine"] == "qwen" else _TTS_TIMEOUT

    async def health(self) -> bool:
        try:
            resp = await self._client.get(f"{self.base_url}/health", timeout=3.0)
            return resp.status_code == 200
        except Exception:
            return False

    async def transcribe_pcm16(self, pcm_bytes: bytes, sample_rate: int = 16000) -> str:
        if len(pcm_bytes) < sample_rate * 2 * 0.2:  # < 200ms audio
            return ""
        # Un calo di connessione transitorio (hiccup di rete, riavvio del
        # container) non deve ammazzare l'intero turno: un retry su errore di
        # trasporto, poi l'errore risale al chiamante come prima.
        last_exc: Exception | None = None
        for attempt in (1, 2):
            try:
                return await self._transcribe_inner(pcm_bytes, sample_rate)
            except (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError) as exc:
                last_exc = exc
                log.warning("STT tent.%d/2 errore di trasporto: %s", attempt, type(exc).__name__)
                if attempt == 1:
                    await asyncio.sleep(0.4)
            except httpx.HTTPStatusError as exc:
                last_exc = exc
                if exc.response.status_code < 500:
                    raise
                # 5xx di VoiceBox = il piu' delle volte Whisper che sta caricando
                # il modello on-demand o la GPU impegnata col TTS: transitorio.
                log.warning("STT tent.%d/2 HTTP %d da VoiceBox, riprovo", attempt, exc.response.status_code)
                if attempt == 1:
                    await asyncio.sleep(1.5)
        raise last_exc  # type: ignore[misc]

    async def _transcribe_inner(self, pcm_bytes: bytes, sample_rate: int = 16000) -> str:
        wav_bytes = pcm16_to_wav(pcm_bytes, sample_rate=sample_rate, channels=1)
        t0 = time.monotonic()
        files = {"file": ("speech.wav", wav_bytes, "audio/wav")}
        data = {"language": self.language, "model": self.whisper_model}
        resp = await self._client.post(f"{self.base_url}/transcribe", files=files, data=data)
        resp.raise_for_status()
        text = (resp.json().get("text") or "").strip()
        log.info("STT [whisper-%s] %.2fs: %r", self.whisper_model, time.monotonic() - t0, text)
        return "" if is_hallucination(text) else text

    async def synthesize_pcm(
        self,
        text: str,
        voice_key: str | None = None,
        timeout: float | None = None,
    ) -> tuple[bytes, int]:
        """Sintesi con limite di tempo rigido.

        Non aspetta più di `timeout` secondi (auto per-engine se None): se
        VoiceBox è sotto pressione di memoria (condivide la GPU) la sintesi può
        non tornare. Un timeout rapido evita che un turno resti in "elaborando"
        40s; il tetto per-engine evita invece di troncare i cloni Qwen, che di
        loro stanno 3-6 s.

        Con voce "none" non sintetizza nulla: ritorna PCM vuoto (il chiamante
        controlla `if pcm:`) così il turno resta solo testo.
        """
        if self.is_silent(voice_key):
            return b"", 24000
        effective = timeout if timeout is not None else self.tts_timeout_for(voice_key)
        try:
            return await asyncio.wait_for(
                self._synthesize_pcm_inner(text, voice_key, timeout=effective),
                timeout=effective,
            )
        except asyncio.TimeoutError as exc:
            raise TimeoutError(f"VoiceBox synthesis timeout dopo {effective}s") from exc

    async def synthesize_pcm_retry(
        self,
        text: str,
        voice_key: str | None = None,
        attempts: int = 2,
        delay: float = 0.6,
        timeout: float | None = None,
    ) -> tuple[bytes, int] | None:
        """Sintesi con retry per fallimenti transitori.

        Ritorna None se nessun tentativo ce la fa, così il chiamante può
        saltare la frase senza bloccare l'intero turno.
        """
        last_exc: Exception | None = None
        for i in range(attempts):
            try:
                return await self.synthesize_pcm(text, voice_key, timeout=timeout)
            except Exception as exc:  # noqa: BLE001 - qualsiasi errore TTS è retryable
                last_exc = exc
                log.warning("TTS tent.%d/%d fallito per %r: %s", i + 1, attempts, text[:50], exc)
                if i < attempts - 1:
                    await asyncio.sleep(delay)
        log.error("TTS mollato dopo %d tentativi per %r: %s", attempts, text[:50], last_exc)
        return None

    async def _synthesize_pcm_inner(
        self, text: str, voice_key: str | None = None, timeout: float = 8.0
    ) -> tuple[bytes, int]:
        vkey, spec = self.resolve_voice(voice_key)
        payload: dict[str, Any] = {
            "profile_id": spec["profile_id"],
            "text": text,
            "language": self.language,
            "engine": spec["engine"],
        }
        t0 = time.monotonic()
        # /generate/stream salta la coda seriale di VoiceBox (es. podcast Qwen
        # in corso) e non salva record nella history.
        resp = await self._client.post(
            f"{self.base_url}/generate/stream",
            json=payload,
            timeout=httpx.Timeout(timeout, connect=5.0),
        )
        resp.raise_for_status()
        audio = resp.content
        if not audio or not audio.startswith(b"RIFF"):
            raise ValueError("VoiceBox non ha restituito un WAV")
        audio = _normalize_wav_peak(audio, _VOLUME_PEAK)
        pcm, sr = wav_to_pcm16_mono(audio)
        log.info("TTS [%s/%s] %.2fs (%d bytes @ %dHz): %s", vkey, spec["engine"], time.monotonic() - t0, len(pcm), sr, text[:70])
        return pcm, sr
