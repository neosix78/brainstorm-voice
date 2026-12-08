"""Regressione audio 25/11 (v0.4.3):
1) voce "none" = turno SOLO testo: nessuna sintesi, nessun filler, nessun audio.chunk;
2) timeout TTS per-engine: i cloni Qwen (3-6 s misurati) non vengono troncati;
3) un fallimento TTS isolato non zittisce il resto della risposta ("voce che
   arriva e poi non arriva piu'").
"""
from fastapi.testclient import TestClient


def test_timeout_tts_per_engine():
    from voicebox_client import VoiceBoxClient

    vb = VoiceBoxClient(base_url="http://localhost:1")
    # 07/12: tetto qwen abbassato da 20 s a 8 s — sotto carico i cloni Qwen
    # arrivavano a 10-20 s e il turno restava bloccato prima del fallback
    # su kokoro. Meglio ripiegare in fretta che marcire il turno.
    assert vb.tts_timeout_for("nicola") <= 8
    assert vb.tts_timeout_for("jerry") <= 8
    assert vb.tts_timeout_for("giorgetta") <= 8
    assert vb.is_silent("none") and not vb.is_silent("nicola")


def test_voice_none_shortcircuits_synthesis():
    import asyncio
    from voicebox_client import VoiceBoxClient

    vb = VoiceBoxClient(base_url="http://localhost:1")
    calls: list[str] = []

    async def inner(text, voice_key=None, timeout=8.0):
        calls.append(text)
        return b"\x01\x00" * 100, 24000

    vb._synthesize_pcm_inner = inner  # type: ignore[assignment]
    pcm, _ = asyncio.run(vb.synthesize_pcm("Ciao", "none"))
    assert pcm == b"" and calls == []
    pcm, _ = asyncio.run(vb.synthesize_pcm("Ciao", "nicola"))
    assert pcm and calls == ["Ciao"]


def test_voice_none_turn_is_text_only_and_filler_silent(monkeypatch):
    import asyncio
    import collections
    import app as gateway_app
    from fillers import FillerEngine

    def inner(text, voice_key=None, timeout=8.0):  # non deve MAI partire
        raise AssertionError(f"sintesi improvvisa con voice=none: {text!r}")

    monkeypatch.setattr(gateway_app.voicebox, "_synthesize_pcm_inner", inner)

    eng = FillerEngine(gateway_app.settings.fillers_file, gateway_app.voicebox)
    assert asyncio.run(
        eng.get_filler("none", "primary", collections.deque(maxlen=3))
    ) is None

    async def fake_transcribe(pcm_bytes, sample_rate=16000):
        return "Prova muto"

    async def fake_stream(messages, extra_context="", system_prompt="", max_tokens=360):
        yield "Risposta senza voce."

    async def fake_select(state):
        return None

    monkeypatch.setattr(gateway_app, "_select_local_model", fake_select)
    monkeypatch.setattr(gateway_app.providers["local_4090"], "stream_chat", fake_stream)
    monkeypatch.setattr(gateway_app.voicebox, "transcribe_pcm16", fake_transcribe)

    client = TestClient(gateway_app.app)
    with client.websocket_connect("/ws/session") as ws:
        assert ws.receive_json()["type"] == "session.ready"
        ws.send_json({"type": "session.config", "voice": "none", "provider": "local_4090"})
        cfg = ws.receive_json()
        assert cfg["type"] == "session.configured" and cfg["voice"] == "none"

        ws.send_json({"type": "turn.start"})
        ws.receive_json()
        ws.send_bytes(b"\x00\x00" * 4000)
        ws.send_json({"type": "turn.commit"})

        texts, audios, spoke_state = [], 0, False
        for _ in range(40):
            ev = ws.receive_json()
            t = ev.get("type")
            if t == "audio.chunk":
                audios += 1
            elif t == "state" and ev.get("state") == "speaking":
                spoke_state = True
            elif t == "transcript.assistant.done":
                texts.append(ev.get("text", ""))
            elif t == "state" and ev.get("state") == "idle":
                break
        assert audios == 0 and not spoke_state
        assert any("Risposta senza voce" in t for t in texts)


def test_single_tts_failure_does_not_silence_turn(monkeypatch):
    import app as gateway_app

    async def fake_transcribe(pcm_bytes, sample_rate=16000):
        return "Due frasi"

    calls = {"n": 0}

    async def fake_retry(text, voice_key=None, attempts=2, delay=0.6, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return None  # primo fallimento isolato (es. timeout su frase lunga)
        return b"\x01\x00" * 100, 24000

    async def fake_stream(messages, extra_context="", system_prompt="", max_tokens=360):
        yield "Prima frase lunga che salta. "
        yield "Seconda frase deve arrivare."

    async def fake_get_filler(*a, **k):
        return None

    async def fake_select(state):
        return None

    monkeypatch.setattr(gateway_app.voicebox, "transcribe_pcm16", fake_transcribe)
    monkeypatch.setattr(gateway_app.voicebox, "synthesize_pcm_retry", fake_retry)
    monkeypatch.setattr(gateway_app.filler_engine, "get_filler", fake_get_filler)
    monkeypatch.setattr(gateway_app, "_select_local_model", fake_select)
    monkeypatch.setattr(gateway_app.providers["local_4090"], "stream_chat", fake_stream)

    client = TestClient(gateway_app.app)
    with client.websocket_connect("/ws/session") as ws:
        assert ws.receive_json()["type"] == "session.ready"
        ws.send_json({"type": "turn.start"})
        ws.receive_json()
        ws.send_bytes(b"\x00\x00" * 4000)
        ws.send_json({"type": "turn.commit"})

        spoken_texts = []
        for _ in range(40):
            ev = ws.receive_json()
            if ev.get("type") == "audio.chunk":
                spoken_texts.append(ev.get("text", ""))
            elif ev.get("type") == "state" and ev.get("state") == "idle":
                break
        # La seconda frase DEVE arrivare: un solo fallimento non ammutolisce il turno.
        assert calls["n"] == 2
        assert any("Seconda" in t for t in spoken_texts)
