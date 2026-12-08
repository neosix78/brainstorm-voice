#!/usr/bin/env python3
"""Sonda end-to-end del gateway vocale: parla, ascolta e verifica i comportamenti
su istanza VIVA (STT Whisper reale, LLM reale, TTS reale).

Uso:  .venv/bin/python ops/e2e_probe.py [--ws ws://127.0.0.1:8795/ws/session]
Esito: tabella PASS/FAIL + exit code 0/1. Nessua scrittura: sola lettura/LLM.
Nota: i turni LLM locali possono richiedere ~30 s (4090 in wake).
"""
from __future__ import annotations

import asyncio
import base64
import json
import math
import struct
import sys
from pathlib import Path

import websockets

GATEWAY_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(GATEWAY_DIR))

from config import settings  # noqa: E402
from voicebox_client import VoiceBoxClient  # noqa: E402

VOICE = "nicola"
FORBIDDEN_SUPPLIERS = (
    "eurocom", "alongi", "eds", "elerama", "newtop", "sg1shop", "erregame",
    "elettrodomestici", "danea", "amazon", "ebay",
)

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))


def resample_to_16k(pcm: bytes, src_rate: int) -> bytes:
    n = len(pcm) // 2
    src = struct.unpack(f"<{n}h", pcm[: n * 2])
    if src_rate == 16000:
        return pcm
    dst_n = int(n * 16000 / src_rate)
    out = []
    step = n / dst_n
    for i in range(dst_n):
        pos = i * step
        i0 = int(pos)
        i1 = min(i0 + 1, n - 1)
        frac = pos - i0
        out.append(int(src[i0] * (1 - frac) + src[i1] * frac))
    return struct.pack(f"<{dst_n}h", *out)


class Prober:
    def __init__(self, ws_url: str):
        self.ws_url = ws_url
        self.vb = VoiceBoxClient(settings.voicebox_url)

    async def speech(self, text: str) -> bytes:
        # VoiceBox risponde 500 TRANOTORI quando la GPU e' impegnata (es. warm-up
        # dei filler in corso subito dopo il restart): due tentativi con backoff
        # evitano che la sonda crashi su una sintesi invece di riportare un FAIL.
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                pcm, sr = await self.vb.synthesize_pcm(text, VOICE)
                return resample_to_16k(pcm, sr)
            except Exception as exc:  # noqa: BLE001 - la sonda deve sopravvivere
                last_exc = exc
                await asyncio.sleep(3.0 * (attempt + 1))
        raise RuntimeError(f"TTS di servizio fallito per '{text[:40]}': {last_exc}")

    async def collect_until_idle(self, ws, timeout=150.0):
        events = []
        deadline = asyncio.get_event_loop().time() + timeout
        while True:
            left = deadline - asyncio.get_event_loop().time()
            if left <= 0:
                return events, False
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=left)
            except asyncio.TimeoutError:
                return events, False
            try:
                ev = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                continue
            events.append(ev)
            if ev.get("type") == "state" and ev.get("state") == "idle":
                return events, True

    async def speak_turn(self, ws, text: str):
        await ws.send(json.dumps({"type": "turn.start"}))
        await asyncio.sleep(0.2)
        await ws.send(await self.speech(text))
        await ws.send(json.dumps({"type": "turn.commit"}))
        events, ok = await self.collect_until_idle(ws)
        return events, ok

    async def aclose(self):
        await self.vb.close()


def response_audio(events):
    return [e for e in events if e.get("type") == "audio.chunk" and e.get("kind") == "response"]


def peak_of_chunk(ev) -> float:
    pcm = base64.b64decode(ev.get("pcm_base64", ""))
    n = len(pcm) // 2
    if n == 0:
        return 0.0
    samples = struct.unpack(f"<{n}h", pcm[: n * 2])
    return max(abs(s) for s in samples) / 32767


def done_text(events) -> str:
    for ev in reversed(events):
        if ev.get("type") == "transcript.assistant.done":
            return str(ev.get("text") or "")
    return ""


def stt_text(events) -> str:
    for ev in events:
        if ev.get("type") == "transcript.user":
            return str(ev.get("text") or "")
    return ""


def symbols_in(text: str) -> str:
    return "".join(ch for ch in ("*", "`", "[", "]", "#") if ch in text)


async def main() -> int:
    ws_url = "ws://127.0.0.1:8795/ws/session"
    if "--ws" in sys.argv:
        ws_url = sys.argv[sys.argv.index("--ws") + 1]
    p = Prober(ws_url)
    print(f"Sonda E2E -> {ws_url}\n")

    async with websockets.connect(ws_url, max_size=64 * 1024 * 1024) as ws:
        ready = json.loads(await ws.recv())
        check("session.ready", ready.get("type") == "session.ready")
        await ws.send(json.dumps({"type": "session.config", "voice": VOICE, "fillers_enabled": False}))
        cfg = json.loads(await ws.recv())
        check("session.config", cfg.get("type") == "session.configured")

        # ---- T1: turno brainstorming contestuale ----
        print("\nT1 Brainstorming (contesto)")
        ev, ok = await p.speak_turn(ws, "Riprendiamo il discorso sul fornitore Mario Rossi. Cosa sai?")
        check("turno si chiude (idle)", ok)
        stt = stt_text(ev)
        check("STT riconosce il contesto", "rossi" in stt.lower(), stt[:60])
        chunks = response_audio(ev)
        check("audio di risposta presente", len(chunks) >= 1, f"{len(chunks)} chunk")
        peaks = [peak_of_chunk(c) for c in chunks]
        check("livello audio udibile (picco>=0.5)", all(pk >= 0.5 for pk in peaks), f"max={max(peaks or [0]):.2f}")
        texts = [c["text"] for c in chunks]
        dirty = [t for t in texts if symbols_in(t)]
        check("nessun simbolo markdown in voce", not dirty, "; ".join(dirty)[:60])
        check("nessuna frase ripetuta", len(texts) == len(set(texts)))
        d = done_text(ev)
        check("risposta usa il contesto (Rossi citato)", "rossi" in d.lower())
        words = len(d.split())
        check("risposta sintetica (<=50 parole)", words <= 50, f"{words} parole")

        # ---- T2: eco (la propria risposta rimessa nel micro) ----
        print("\nT2 Eco-testuale (risposta rimessa come input)")
        if d:
            ev2, ok2 = await p.speak_turn(ws, d[:220])
            echo_chunks = response_audio(ev2)
            check("eco scartato: nessuna nuova risposta", not echo_chunks and ok2,
                  f"{len(echo_chunks)} chunk risposta")
        else:
            check("eco scartato (skip: nessuna T1 done)", True, "skipped")

        # ---- T3: Coach, mossa singola ----
        print("\nT3 Coach (obiezione Amazon)")
        await ws.send(json.dumps({"type": "coach.toggle", "on": True}))
        coach_events, _ = await p.collect_until_idle(ws, timeout=10)
        check("coach.state on", any(e.get("type") == "coach.state" and e.get("coach_mode") for e in coach_events))
        ev3, ok3 = await p.speak_turn(ws, "Il cliente alla cassa ti dice: su Amazon lo trovi a meno.")
        d3 = done_text(ev3)
        chunks3 = response_audio(ev3)
        check("coach risponde o tace (OK)", (d3 == "" and not chunks3) or bool(chunks3), f"done='{d3[:40]}'")
        if d3 and d3.strip().upper() != "OK":
            check("mossa <=16 parole", len(d3.split()) <= 16, f"{len(d3.split())} parole")
            check("mossa senza prefisso 'Mossa:'", not d3.lower().startswith("mossa"))
        if chunks3:
            check("coach audio unico chunk di mossa", len(chunks3) <= 2, f"{len(chunks3)} chunk")

        # ---- T4: Coach CERCA (schede + voce senza nomi) ----
        print("\nT4 Coach CERCA (Galaxy A55)")
        ev4, ok4 = await p.speak_turn(ws, "Quanto viene il Samsung Galaxy A55?")
        search_evs = [e for e in ev4 if e.get("type") == "search.results"]
        check("search.results arrivato", bool(search_evs))
        if search_evs:
            cards = search_evs[0].get("cards", [])
            check("schede prodotto presenti", len(cards) > 0, f"{len(cards)} card")
            # ProductCard usa net_cost/gross_price, non "price": col campo wrong
            # il check di ordinamento non girava MAI (finding #21.2).
            prices = [c["net_cost"] for c in cards if isinstance(c.get("net_cost"), (int, float))]
            if len(prices) >= 2:
                check("prezzi in ordine crescente", prices == sorted(prices))
        chunks4 = response_audio(ev4)
        spoken4 = " ".join(c["text"] for c in chunks4).lower()
        leaked = [s for s in FORBIDDEN_SUPPLIERS if s in spoken4]
        check("voce senza nomi di fornitori/marketplace", not leaked, ",".join(leaked))

        # Coach off
        await ws.send(json.dumps({"type": "coach.toggle", "on": False}))
        await p.collect_until_idle(ws, timeout=10)

        # ---- T5: Modalita Cliente search.start ----
        print("\nT5 Cliente (lavastoviglie 45cm)")
        await ws.send(json.dumps({"type": "search.start", "query": "lavastoviglie incasso 45 cm"}))
        ev5, _ = await p.collect_until_idle(ws, timeout=60)
        s5 = [e for e in ev5 if e.get("type") == "search.results"]
        check("search.results cliente", bool(s5))
        if s5:
            cards5 = s5[0].get("cards", [])
            check("almeno una scheda", len(cards5) > 0, f"{len(cards5)} card")

    await p.aclose()

    failed = [r for r in RESULTS if not r[1]]
    print(f"\n===== SONDA E2E: {len(RESULTS) - len(failed)}/{len(RESULTS)} PASS =====")
    for name, _, detail in failed:
        print(f"  FAIL: {name} {detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
