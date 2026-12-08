"""Regressione: in Brainstorming la risposta NON deve essere pronunciata due volte
e i simboli markdown non devono mai finire in voce."""
import asyncio
from pathlib import Path

from fastapi.testclient import TestClient


def test_brainstorm_answers_are_spoken_once_without_markdown(monkeypatch, tmp_path: Path):
    import app as gateway_app

    spoken: list[str] = []

    async def fake_transcribe(pcm_bytes, sample_rate=16000):
        return "Dammi un'idea per il negozio"

    async def fake_synth(text, voice_key=None, **kwargs):
        spoken.append(text)
        return b"\x01\x00" * 100, 24000

    async def fake_stream(messages, extra_context="", system_prompt="", max_tokens=360):
        # Il modello risponde con markdown e la frase lunga verrebbe spezzata
        # dal SentenceStreamBuffer: a fine turno il vecchio codice RIPRONUNCIAVA
        # l'intero testo (con gli asterischi letti a voce).
        yield "Prima **idea**: allestisci una parete. "
        yield "Seconda idea: mostra i prezzi in vetrina."

    async def fake_get_filler(*a, **k):
        return None

    async def fake_select(state):
        return None

    monkeypatch.setattr(gateway_app.voicebox, "transcribe_pcm16", fake_transcribe)
    monkeypatch.setattr(gateway_app.voicebox, "synthesize_pcm", fake_synth)
    monkeypatch.setattr(gateway_app.voicebox, "synthesize_pcm_retry",
                        lambda text, voice_key=None, attempts=1, timeout=6.0, delay=0.5: fake_synth(text))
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

        done = False
        for _ in range(30):
            ev = ws.receive_json()
            if ev.get("type") == "state" and ev.get("state") == "idle":
                done = True
                break
        assert done

    # 1) Ogni parola pronunciata una volta sola: nessun blob finale = text_join
    joined = "Prima **idea**: allestisci una parete. Seconda idea: mostra i prezzi in vetrina."
    assert joined not in spoken
    assert not any(t.startswith("Prima **idea**: allestisci una parete. Seconda") for t in spoken)
    # 2) Niente asterischi (o altri simboli) sintetizzati
    assert spoken, "nessuna sintesi avvenuta"
    for t in spoken:
        assert "*" not in t and "[[" not in t, f"simboli in voce: {t!r}"
    # 3) I contenuti ci sono, una volta sola
    flat = " ".join(spoken).lower()
    assert flat.count("allestisci una parete") == 1
    assert flat.count("mostra i prezzi in vetrina") == 1
