# Architettura — Android Brainstorming

## 1. Pipeline End-to-End (Ottimizzata per Latenza)

```text
[Smartphone Android — Kotlin/Compose]
   │  AudioRecord (PCM 16kHz, mono, 16-bit)
   │  WebSocket binario (chunk 40ms) + eventi JSON
   ▼
[Voice Gateway — FastAPI su server locale :8795]
   │
   ├── 1. STT: VoiceBox remoto (<voicebox-host>:17493 /transcribe, Whisper Turbo)
   │      • Filtra allucinazioni Whisper sul silenzio
   │      • Controlla se il turno è un comando vocale di salvataggio nota
   │
   ├── 2. Timer Filler Parallelo (FILLER_DELAY_MS = 650ms)
   │      • Parte appena termina la registrazione utente
   │      • Se il primo chunk audio reale NON è pronto entro 650ms:
   │        invia subito un clip WAV pre-sintetizzato dalla cache RAM (Kokoro stessa voce)
   │      • Se il modello supera FILLER_SECOND_DELAY_MS (4500ms, es. cold wake 4090):
   │        invia un secondo breve filler di attesa
   │      • Appena arriva l'audio reale, il client lo accoda senza sovrapposizioni
   │
   ├── 3. LLM Streaming (Provider Pluggable)
   │      • local_4090 (default): RTX 4090 (qwen3.6-fast / Gemma 4 26B-A4B QAT)
   │      • cloud (opzionale): OpenAI / endpoint compatibile configurato in .env
   │      • System prompt ottimizzato per parlato naturale italiano (niente markdown)
   │      • Sentence Splitter in tempo reale: emette ogni frase appena chiusa (. ? ! ;)
   │
   └── 4. TTS Streaming per Frase: VoiceBox remoto (/generate/stream, Kokoro)
          • Sintetizza frase 1 mentre la 4090 sta ancora generando frase 2
          • Invia subito i frame WAV/PCM al client Android (TTFA ~1.0–1.5s)
```

## 2. Protocollo WebSocket (`/ws/session`)

### Client → Server
- **Frame binari**: chunk grezzi PCM 16-bit LE, 16 kHz, mono durante la registrazione.
- **Frame JSON**:
  - `{"type": "session.config", "provider": "local_4090"|"cloud", "voice": "nicola"|"sara", "fillers_enabled": true}`
  - `{"type": "turn.start"}` — inizia registrazione tap-to-talk (azzera buffer audio turno).
  - `{"type": "turn.commit"}` — chiude registrazione e avvia STT → Filler timer → LLM → TTS.
  - `{"type": "turn.cancel"}` — interrompe la riproduzione / generazione corrente (base per barge-in).
  - `{"type": "note.save", "instruction": "opzionale"}` — genera e salva nota Markdown della sessione.
  - `{"type": "session.reset"}` — pulisce la cronologia in memoria per un nuovo brainstorming.

### Server → Client
- `{"type": "session.ready", "session_id": "...", "providers": [...], "voices": [...], "fillers_cached": 10}`
- `{"type": "state", "state": "idle"|"listening"|"thinking"|"speaking"}`
- `{"type": "transcript.user", "text": "..."}`
- `{"type": "transcript.assistant.delta", "text": "..."}`
- `{"type": "transcript.assistant.done", "text": "..."}`
- `{"type": "audio.chunk", "kind": "filler"|"response", "turn_id": "...", "text": "...", "sample_rate": 24000, "pcm_base64": "..."}`
- `{"type": "note.saved", "filename": "...", "path": "...", "title": "...", "summary": "..."}`
- `{"type": "error", "message": "..."}`

> Nota sulla codifica audio in uscita: il gateway converte il WAV di VoiceBox in PCM 16-bit mono (24 kHz) e lo invia con `sample_rate` esplicito; il client Android lo riproduce in coda sequenziale via `AudioTrack` in modalità `MODE_STREAM`, garantendo **zero gap e zero sovrapposizioni** tra un filler e la prima frase della risposta.

## 3. Conversational Filler Engine (`gateway/fillers.py`)
- All'avvio (background warm-up) sintetizza le frasi in `gateway/fillers.json` tramite VoiceBox Kokoro e le tiene in RAM come PCM pronto all'invio.
- Mantiene una coda LRU delle ultime 3 frasi usate per sessione per evitare ripetizioni meccaniche.
- Due categorie di frasi:
  - `primary`: usate al primo superamento di `FILLER_DELAY_MS` (650 ms), es. *"Sì, aspetta un attimo solo..."*, *"Allora, vediamo..."*.
  - `extended`: usate solo se il modello supera `FILLER_SECOND_DELAY_MS` (4500 ms), es. *"Ci sono quasi, dammi un altro secondo..."*.
- **Regola di pulizia**: i filler **non** entrano nella cronologia LLM né nelle note salvate. Sono puramente conversazionali lato audio.

## 4. Salvataggio Note su Richiesta (`gateway/notes_manager.py`)
- **Trigger vocale**: pattern naturali italiani (es. *"salva i punti salienti"*, *"salva questa nota"*, *"segnati questo"*, *"salva il riassunto"*) rilevati subito dopo STT.
- **Trigger UI fine sessione**: quando l'utente chiude la sessione e ci sono almeno 2 scambi non salvati, l'app propone la finestra *"Salvare i punti chiave?"* (**Salva / Scarta**).
- **Output**: file Markdown in `NOTES_DIR` (default `Android_Brainstorming/notes/YYYY-MM-DD-HHMM-slug.md`) con frontmatter YAML, punti salienti, decisioni, domande aperte e trascrizione pulita.
