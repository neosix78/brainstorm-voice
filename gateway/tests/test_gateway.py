from __future__ import annotations

import asyncio
from collections import deque
from pathlib import Path

from fillers import FillerEngine
from notes_manager import (
    NotesManager,
    classify_write_intent,
    detect_save_intent,
)
from providers import SentenceStreamBuffer, ThinkTagFilter
from voicebox_client import is_hallucination, pcm16_to_wav, wav_to_pcm16_mono


def test_sentence_stream_buffer_splits_and_cleans_markdown():
    buf = SentenceStreamBuffer()
    out = []
    for tok in ["**Ottima** ", "idea! ", "Possiamo ", "partire ", "subito? ", "Sì"]:
        out.extend(buf.feed(tok))
    tail = buf.flush()
    if tail:
        out.append(tail)
    assert out == ["Ottima idea!", "Possiamo partire subito?", "Sì"]


def test_think_tag_filter_strips_cross_chunk_reasoning():
    f = ThinkTagFilter()
    parts = [
        f.feed("<thi"),
        f.feed("nk>ragionamento interno"),
        f.feed(" lungo</thi"),
        f.feed("nk>Ciao!"),
        f.flush(),
    ]
    assert "".join(parts) == "Ciao!"


def test_detect_save_intent_italian_commands():
    assert detect_save_intent("Salva i punti salienti di questa sessione")[0] is True
    assert detect_save_intent("Ok segnati questo concetto")[0] is True
    assert detect_save_intent("Salva tutto")[0] is True
    assert detect_save_intent("Secondo me conviene usare WebRTC in fase due")[0] is False


def test_wav_roundtrip_and_hallucinations():
    pcm = b"\x01\x00\x02\x00" * 100
    wav = pcm16_to_wav(pcm, sample_rate=16000, channels=1)
    pcm_out, sr = wav_to_pcm16_mono(wav)
    assert sr == 16000
    assert pcm_out == pcm
    assert is_hallucination("Sottotitoli creati dalla comunità Amara.org") is True
    assert is_hallucination("Facciamo un'app Android") is False


def test_filler_engine_avoids_immediate_repeats(tmp_path: Path):
    fjson = tmp_path / "fillers.json"
    fjson.write_text('{"primary": ["Uno.", "Due.", "Tre.", "Quattro."], "extended": ["Attendi."]}', encoding="utf-8")

    class DummyVoiceBox:
        default_voice = "nicola"

        def resolve_voice(self, v):
            return "nicola", {}

        async def synthesize_pcm(self, text, voice_key=None):
            return b"\x00\x00" * 10, 24000

    engine = FillerEngine(fjson, DummyVoiceBox())  # type: ignore[arg-type]
    recent: deque[str] = deque(maxlen=3)
    picks = [engine.choose_phrase("primary", recent) for _ in range(4)]
    assert len(set(picks)) == 4


def test_notes_manager_saves_markdown(tmp_path: Path):
    mgr = NotesManager(tmp_path)
    saved = asyncio.run(
        mgr.save_session(
            messages=[
                {"role": "user", "content": "Voglio un'app vocale veloce."},
                {"role": "assistant", "content": "Partiamo da tap-to-talk con 4090 e Kokoro."},
            ],
            provider=None,
            instruction="salva i punti salienti",
        )
    )
    out_file = tmp_path / saved.filename
    assert out_file.exists()
    content = out_file.read_text(encoding="utf-8")
    assert "Voglio un'app vocale veloce." in content
    assert "source: android-brainstorming" in content


def test_websocket_turn_triggers_filler_when_slow(monkeypatch, tmp_path: Path):
    from fastapi.testclient import TestClient
    import app as gateway_app
    from fillers import FillerClip

    async def fake_transcribe(pcm_bytes, sample_rate=16000):
        return "Dammi un'idea veloce per migliorare il negozio"

    async def fake_synth(text, voice_key=None, **kwargs):
        return b"\x01\x00" * 400, 24000

    async def fake_stream(messages, extra_context="", system_prompt="", max_tokens=360):
        await asyncio.sleep(0.18)
        yield "Prima idea concreta. "
        yield "Seconda idea subito dopo."

    async def fake_get_filler(voice_key, bucket, recent):
        return FillerClip(text="Sì, aspetta un attimo solo.", pcm=b"\x02\x00" * 200, sample_rate=24000, bucket=bucket)

    monkeypatch.setattr(gateway_app.voicebox, "transcribe_pcm16", fake_transcribe)
    monkeypatch.setattr(gateway_app.voicebox, "synthesize_pcm", fake_synth)
    monkeypatch.setattr(gateway_app.filler_engine, "get_filler", fake_get_filler)
    monkeypatch.setattr(gateway_app.providers["local_4090"], "stream_chat", fake_stream)
    monkeypatch.setattr(gateway_app, "settings", gateway_app.settings.__class__(filler_delay_ms=50, filler_min_gap_ms=5000, notes_dir=tmp_path))

    client = TestClient(gateway_app.app)
    with client.websocket_connect("/ws/session") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "session.ready"

        ws.send_json({"type": "turn.start"})
        assert ws.receive_json()["state"] == "listening"
        ws.send_bytes(b"\x00\x00" * 4000)
        ws.send_json({"type": "turn.commit"})

        events = []
        for _ in range(20):
            ev = ws.receive_json()
            events.append(ev)
            if ev.get("type") == "state" and ev.get("state") == "idle":
                break

        audio_kinds = [e["kind"] for e in events if e.get("type") == "audio.chunk"]
        assert "filler" in audio_kinds
        assert "response" in audio_kinds
        assert audio_kinds.index("filler") < audio_kinds.index("response")


def test_websocket_no_filler_when_response_fast(monkeypatch, tmp_path: Path):
    from fastapi.testclient import TestClient
    import app as gateway_app
    from fillers import FillerClip

    async def fake_transcribe(pcm_bytes, sample_rate=16000):
        return "Dammi un'idea"

    async def fake_synth(text, voice_key=None, **kwargs):
        return b"\x01\x00" * 400, 24000

    async def fake_stream(messages, extra_context="", system_prompt="", max_tokens=360):
        # Risposta rapidissima: molto sotto la soglia, nessun filler deve partire.
        yield "Istantanea."

    async def fake_get_filler(voice_key, bucket, recent):
        return FillerClip(text="Sì, aspetta.", pcm=b"\x02\x00" * 200, sample_rate=24000, bucket=bucket)

    monkeypatch.setattr(gateway_app.voicebox, "transcribe_pcm16", fake_transcribe)
    monkeypatch.setattr(gateway_app.voicebox, "synthesize_pcm", fake_synth)
    monkeypatch.setattr(gateway_app.filler_engine, "get_filler", fake_get_filler)
    monkeypatch.setattr(gateway_app.providers["local_4090"], "stream_chat", fake_stream)
    # Soglia alta: su una risposta veloce nessun filler deve partire, mai.
    monkeypatch.setattr(gateway_app, "settings", gateway_app.settings.__class__(filler_delay_ms=5000, filler_min_gap_ms=9000, notes_dir=tmp_path))

    client = TestClient(gateway_app.app)
    with client.websocket_connect("/ws/session") as ws:
        ws.receive_json()
        ws.send_json({"type": "turn.start"})
        ws.receive_json()
        ws.send_bytes(b"\x00\x00" * 4000)
        ws.send_json({"type": "turn.commit"})

        audio_kinds = []
        for _ in range(20):
            ev = ws.receive_json()
            if ev.get("type") == "audio.chunk":
                audio_kinds.append(ev["kind"])
            if ev.get("type") == "state" and ev.get("state") == "idle":
                break
        assert "response" in audio_kinds
        assert "filler" not in audio_kinds


def test_filler_threshold_is_adaptive():
    import app as g
    from app import SessionState, _filler_threshold_seconds

    floor = g.settings.filler_delay_ms / 1000.0
    s = SessionState()
    # Senza storia -> vale il floor (nessun filler su modelli veloci).
    assert _filler_threshold_seconds(s) == floor
    # Storia veloce -> il floor domina comunque.
    s.recent_ttfa.extend([0.05, 0.1, 0.08])
    assert _filler_threshold_seconds(s) == floor
    # Storia lenta -> mediana * factor, sopra il floor.
    s.recent_ttfa.clear()
    s.recent_ttfa.extend([3.0, 4.0, 5.0])
    assert abs(_filler_threshold_seconds(s) - 4.0 * g.settings.filler_adaptive_factor) < 1e-9


def test_classify_write_intent_journal_project_none():
    import datetime as _dt

    idx = [
        {"slug": "centralinista-ai", "title": "Centralinista AI", "path": "/x/centralinista-ai.md"},
        {"slug": "gb10-monetizzazione", "title": "GB10 Monetizzazione", "path": "/x/gb10-monetizzazione.md"},
    ]

    j = classify_write_intent("salva nel journal questa sessione")
    assert j is not None and j.action == "journal"
    assert j.target == _dt.datetime.now().strftime("%Y-%m-%d")
    assert classify_write_intent("aggiorna il progetto gb10 monetizzazione", idx).action == "project"
    assert classify_write_intent("salva sul progetto centralinista", idx).action == "project"
    # "parliamo del progetto X" NON e' un comando di scrittura (fix 2026-11-23)
    assert classify_write_intent("parliamo del progetto centralinista", idx) is None
    assert classify_write_intent("mi spieghi il progetto centralinista", idx) is None
    assert classify_write_intent("secondo me usiamo WebRTC") is None


def test_write_propose_and_execute_journal(tmp_path, monkeypatch):
    import notes_manager as nm

    monkeypatch.setattr(nm, "JOURNAL_DIR", tmp_path)

    mgr = NotesManager(tmp_path / "notes")
    intent = classify_write_intent("salva nel journal questa sessione")
    proposal = asyncio.run(
        mgr.write_propose(
            messages=[
                {"role": "user", "content": "Facciamo un jingle per le offerte."},
                {"role": "assistant", "content": "Bene, ti propongo due idee."},
            ],
            provider=None,
            intent=intent,
        )
    )
    assert proposal.action == "journal"
    assert proposal.mode == "append"

    result = asyncio.run(mgr.write_execute(proposal))
    assert result.created is True
    out = tmp_path / f"{intent.target}.md"
    assert out.exists()
    text = out.read_text(encoding="utf-8")
    assert "### Sessione Brainstorm" in text
    assert "**Fatto**:" in text

    # append secondo turno
    proposal2 = asyncio.run(
        mgr.write_propose(
            messages=[{"role": "user", "content": "Poi il prezzo."}], provider=None, intent=intent
        )
    )
    result2 = asyncio.run(mgr.write_execute(proposal2))
    assert result2.created is False
    assert text.count("### Sessione Brainstorm") == 1  # prima entry ancora presente


def test_websocket_second_commit_queues_behind_active_turn(monkeypatch, tmp_path):
    """Regressione 25/11: una nuova utteranza durante l'elaborazione NON deve piu'
    annullare il turno in corso (era il lifestuck per cui 'la voce non risponde
    piu': ogni voce di fondo azzerava la risposta prima della pronuncia).
    Entrambi i turni devono completarsi, in ordine."""
    from fastapi.testclient import TestClient
    import app as gateway_app

    texts = ["Prima domanda vera.", "Seconda domanda a coda."]
    calls = {"n": 0}

    async def fake_transcribe(pcm_bytes, sample_rate=16000):
        i = calls["n"]
        calls["n"] += 1
        return texts[min(i, len(texts) - 1)]

    async def fake_synth(text, voice_key=None, **kwargs):
        return b"\x01\x00" * 400, 24000

    async def fake_stream(messages, extra_context="", system_prompt="", max_tokens=360):
        await asyncio.sleep(0.25)
        yield "Risposta pronta."

    monkeypatch.setattr(gateway_app.voicebox, "transcribe_pcm16", fake_transcribe)
    monkeypatch.setattr(gateway_app.voicebox, "synthesize_pcm", fake_synth)
    monkeypatch.setattr(gateway_app.providers["local_4090"], "stream_chat", fake_stream)
    # Soglia filler alta: qui ci interessano solo i due turni, non i filler.
    monkeypatch.setattr(
        gateway_app, "settings",
        gateway_app.settings.__class__(filler_delay_ms=9000, filler_min_gap_ms=9000, notes_dir=tmp_path),
    )

    client = TestClient(gateway_app.app)
    with client.websocket_connect("/ws/session") as ws:
        ws.receive_json()  # session.ready
        ws.send_json({"type": "turn.start"})
        ws.receive_json()  # listening
        ws.send_bytes(b"\x00\x00" * 4000)
        ws.send_json({"type": "turn.commit"})
        # Il turno 1 e' in "thinking" (0.25 s): arriva il parlato n.2.
        ws.send_json({"type": "turn.start"})
        ws.receive_json()  # listening
        ws.send_bytes(b"\x00\x00" * 4000)
        ws.send_json({"type": "turn.commit"})

        user_texts: list[str] = []
        idles = 0
        for _ in range(80):
            ev = ws.receive_json()
            if ev.get("type") == "transcript.user":
                user_texts.append(ev["text"])
            if ev.get("type") == "state" and ev.get("state") == "idle":
                idles += 1
                if idles >= 2:
                    break
        assert calls["n"] == 2, "il secondo commit non deve far perdere il primo turno"
        assert user_texts == texts
        assert idles == 2
