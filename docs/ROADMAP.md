# Roadmap — Android Brainstorming

## Fase 1 — MVP Tap-to-Talk ultra-veloce (Implementazione corrente)
- [x] Blueprint architetturale e protocollo WebSocket
- [x] **Gateway FastAPI** (`gateway/`):
  - [x] Client VoiceBox remoto (Whisper Turbo STT + Kokoro `nicola`/`sara` TTS)
  - [x] Provider LLM pluggable (`local_4090` default + `cloud` opzionale) con streaming frase-per-frase
  - [x] **Conversational Filler Engine** con pre-cache Kokoro, timer adattivo e anti-ripetizione
  - [x] **Notes Manager** con salvataggio a comando vocale + richiesta esplicita fine sessione in `notes/`
  - [x] Suite unit test automatici
- [x] **App Android nativa** (`android/`):
  - [x] UI scura ultra-snella Jetpack Compose (singolo pulsante centrale Tap-to-Talk)
  - [x] `AudioRecord` 16 kHz PCM + `AudioTrack` playback sequenziale senza sovrapposizioni
  - [x] Switch motore `4090 Locale / Cloud`, scelta voce `Nicola / Sara`, toggle frasi riempitive
  - [x] Pulsante rapido salva nota + dialogo di conferma a fine sessione
  - [x] Compilazione APK debug verificata su server Linux

## Fase 2 — Full-Duplex (Mani libere & Barge-in)
- [x] Streaming audio continuo con **VAD lato client** (Silero VAD v5 ONNX, 512 campioni/frame; asset `silero_vad.onnx` + onnxruntime-android) — 2026-11-23
- [x] Attivazione hardware **`AcousticEchoCanceler` + `NoiseSuppressor`** (`VOICE_COMMUNICATION` già usato; effetti ora creati e abilitati esplicitamente) — 2026-11-23
- [x] **Barge-in reale**: modalità "Mani libere" con gating severo durante thinking/playback (soglia 0.62 + ~416 ms voce continua), `stopPlayback` client + `turn.cancel` gateway, nuovo turno avviato con pre-roll — 2026-11-23 (IN ATTESA DI PROVA SU DEVICE: l'efficacia dipende dall'AEC del telefono)
- [ ] Supporto **WebRTC** (riutilizzando/integrando il pattern `aiortc`)
- [ ] Integrazione opzionale **OpenAI Realtime / Gemini Live** speech-to-speech nativo nel provider `cloud`
- [ ] Sync opzionale delle note salvate anche verso `<vault>/idee/`

### Note implementazione mani libere (2026-11-23)
- Chip **MANI LIBERE** nell'UI; micro sempre aperto, VAD pilota `turn.start`/`turn.commit`; pre-roll ~600 ms per non tagliare la prima parola; scarti <300 ms annullati (anti tosse/eco).
- Pulsante centrale: MUT/ON in mani libere; invariato il tap-to-talk.
- Nuovo pulsante **Nuova** in alto: reset sessione senza dialogo (il "Fine" chiede ancora di salvare).
- Fix intent gateway: `classify_write_intent` ora esige un verbo esplicito ("salva/aggiorna/scrivi…") vicino a journal/diario/progetto — "parliamo del progetto X" non attiva più la proposta di salvataggio. Matching progetto a token su indice vault.

## Fase 3 — Estetica / Interfaccia (Futuro)
- [ ] **Sfondo personalizzato** nell'interfaccia (attualmente sfondo scuro neutro)
- [ ] **Redesign visivo generale**: render l'app più carica e curata esteticamente
- [ ] Eventuale branding PrezziPiù (colori/loghi) in linea con il resto dei prodotti
- [ ] Feedback visivi durante lo stato della chiamata (in ascolto / in elaborazione / in riproduzione)

## Fase 4 — Modalità "Chiamata Live" (Futuro)
- [ ] Trasformare la tap-to-talk in una **vera e propria chiamata in corso**, con UI dedicata (tipo chiamata telefonica)
- [ ] Stato chiamata visibile (chi parla, durata, connettività)
- [ ] Transizione fluida tra stato "conversazione" e stato "chiamata"
- [ ] Possibile integrazione con le fasi 2 (full-duplex / barge-in) per un'esperienza chiamata reale

## Fase 5 — Modalità Cliente & Coach (Implementazione corrente)
- [x] **Tre modalità** (Brainstorming / Cliente / Coach) con drawer di selezione — Material3 1.4.0 (drawer manuale, senza `DrawerItem`)
- [x] **Passi 1–8 Modalità Cliente** (`ProductCardController` + `ProductCardScreen`: schede, ricerca testuale `search.start`, arricchimento `product.update`)
- [x] **Coach**: toggle terzo pulsante, audio turno corretto (fix `UnboundLocalError` su `filler_task` in `_run_turn`)
- [x] **Passo 9 — ricerca vocale** (`search.voice.*`): mic nella search bar, estrazione filtri via LLM, risultato filtrato a valle, ranking prezzo crescente, feedback «In ricerc…» prima del LLM lento
- [x] **v0.3.4 — TTS inudibile (2026-11-25)**: la voce usciva bassissima perche' il playback `USAGE_VOICE_COMMUNICATION`, senza cuffie, finisce nell'**auricolare** (ricevitore) a volume chiamata. `AudioEngine` ora prende il `Context` e a ogni pacchetto applica `ensureAudibleRouting()`: senza periferiche esterne forza `isSpeakerphoneOn` e porta `STREAM_VOICE_CALL` ad almeno il 70% del massimo (con cuffie/SCO lasciato routing e volume utente). APK firmata `PrezziSmartBrainstorm-v0.3.4.apk`
- [x] **Conversazione continua (2026-11-25, v0.4.0)**: due fix richiesti durante i test: 1) **cattura passiva** — mentre il TTS legge (barge-in inibito) l'utente ora viene SENTITO lo stesso: l'audio viene accumulato e consegnato come turno non appena la lettura finisce (`passiveFlush` polls `isPlaying()`); le catture fatte solo dalla propria voce le smista il gateway con l'eco-testuale; 2) **trailing silence 700→1200 ms**: si può pensare a metà frase senza venire troncati (costo ~0.5 s/turno). Niente messaggio di stato all'avvio passivo (l'eco lo innescerebbe a ogni turno)
- [x] **Sopravvive allo schermo spento (2026-11-25, v0.3.9, chiesta "entrambi")**: 1) `FLAG_KEEP_SCREEN_ON` — display sempre acceso con l'app davanti (lo spegnimento accidentale bloccava la sessione); 2) **`VoiceSessionService`** foreground service tipo `microphone` + `PARTIAL_WAKE_LOCK` (cap 10 h), START_STICKY, notifica ongoing a bassa priorità: parte quando mani libere o Coach sono attivi e la sessione è connessa, si ferma altrimenti — con schermo spento/lock manuale il microfono resta legale (FGS while-in-use) e la CPU non sospende. Permessi: FOREGROUND_SERVICE(_MICROPHONE), POST_NOTIFICATIONS, WAKE_LOCK. ⚠️ Il vero uso in auricolare a schermo spento va validato su device (battery optimization del produttore alla prova)
- [x] **"Si interrompe a metà lettura" (2026-11-25, v0.3.8)**: log 09:39 — durante la lettura il micro sentiva l'eco (barge-in 0.62 bastava, l'eco è voce pulita), l'app faceva `stopPlayback` + `turn.cancel` e il gateway scartava l'eco → pausa e mai ripresa. Soglia 0.90 della 0.3.7 NON basta. Ora: **barge-in vocale disabilitato mentre il TTS parla in OGNI modalità** (`p.bargeInEnabled = !playing`); interruzione vocale preservata durante il THINKING (eco impossibile) e STOP a mano sempre attivo. APK firmata
- [x] **Eco di ritorno (2026-11-25, v0.3.7)**: col TTS forte sul canale media l'AEC non ha il riferimento e in mani libere l'app **sentiva la propria risposta** come frase dell'utente. Doppio layer: **gateway** (subito, senza APK) — `SessionState.remember_spoken`/`is_probable_echo`: se lo STT di un commit coincide ≥60% (token, finestra 30 s, ≥3 token) con testo appena pronunciato (risposte, filler, welcome) è eco → turno scartato in silenzio + log; **app v0.3.7** — soglia barge-in mentre il TTS parla alzata a 0.90 + ~608 ms (durante il solo THINKING resta 0.62/416 ms). +5 test (`test_echo_cancel.py`). APK firmata
- [x] **APK v0.3.0** (bundle Coach + Passo 9) compilata e inviata su Telegram
- [x] **v0.3.3 — drawer + contestovault totale (2026-11-25)**: `AppDrawer` ora ha `statusBarsPadding()`/`navigationBarsPadding()` (l'header navy finiva sotto orologio/notifiche); retrieval per-turno **multi-ambito** `context+personal+history` con dedup e tetti per fonte (~150 ms) — ora il brainstorming sa di progetti e decisioni passate; progetti base fino a 30. APK firmata col cert storico, `PrezziSmartBrainstorm-v0.3.3.apk`
- [x] **Brainstorming contestualizzato (2026-11-25)** — fix «risposte generiche, non usa i miei dati»: il filtro status ammetteva solo `active/onhiatus/in corso` e scartava quasi tutti i progetti del vault → ora è una **denylist** (`done/fatto/backlog/archiviato…`) e entrano `live/in-progress/working/idea/brainstorming`; ogni progetto porta la **sintesi** (frontmatter `summary`, poi H1, poi prima riga vera — niente più `date:`/`type:` sversati); aggiunto blocco **ATTUALITÀ** dai 2 journal più recenti; retrieval per-turno attivato con `CONTEXT_MODE=base_plus_search` (fts5, ~70 ms, excerpt limitato a 500 char); `SYSTEM_PROMPT` intima di collegarsi a progetti/dati dell'utente e non rispondere da manuale. Titolo fallback: frontmatter → H1 → nome file. +4 unit test (`tests/test_context_retriever.py`)
- [x] **v0.3.1 — fix Coach**: il turno non risponde più da brainstorming (riarmo `coach.toggle` a ogni riconnessione ws; prompt coach senza contesto store) + Coach **sempre in mani libere** (ingresso forza hands-free, uscita ripristina)
- [x] **v0.3.2 — Coach tarato sulle tecniche**: `COACH_SYSTEM_PROMPT` con cassetta attrezzi Cialdini/Voss/PNL/Hormozi (1 mossa, max 16 parole, mai inventare prezzi); «OK» mai pronunciato/salvato; barge-in disattivato in Coach durante la riproduzione del suggerimento
- [ ] Prova su device v0.3.2: mani libere Coach dal vivo + qualità consigli

## Appendice — Tech debt / Manutenzione
- [ ] **RVC (voce personalizzata) sensibile alla memoria GPU**: il servizio RVC condivide con VoiceBox una RTX 3060 12 GB. Se si carica il modello Qwen3-TTS 1.7B (~9 GiB) il RVC va in OOM. Attualmente il servizio RVC gira con `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True` (riavviato il 2026-11-23). Valutare servizio systemd per partenza automatica e/o carico GPU più leggero.
- [ ] **VoiceBox può restare appeso in `generating`** (lezione 2026-11-24): con generazione Qwen/podcast in corso sulla 3060, `POST /generate` seriale non completava e il turno audio moriva dopo 40 s (→ "elaborando" infinito nell'app). Mitigato il 2026-11-24: il gateway usa `POST /generate/stream` (scavalca la coda, test 0,17 s anche con podcast attivo) + timeout 8 s + retry + turno non mortale. **WATCHDOG FATTO 2026-11-24**: `gateway/ops/voicebox_watchdog.py` + timer systemd utente ogni 2 min. Probe = sintesi reale via `/generate/stream` (/health è inaffidabile: dice healthy da impallata e model_loaded=false da sana). 2 probe fallite -> `ssh <host-voicebox> docker restart voicebox` -> recovery fino a 240 s -> notifica Telegram. Test end-to-end: stop controllato -> recuperata in 13 s. Cooldown riavvii 5 min.
- [ ] Provider `cloud` (gpt-4o-mini) mai configurato: per il Coach i consigli gioverebbero di un LLM più forte del locale quando disponibile.
