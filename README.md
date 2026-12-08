# 🎙️ Brainstorm Voice — assistente vocale Android per il lavoro

Assistente vocale **tap-to-talk e mani libere** per chi ha un negozio e vuole parlare
col proprio sistema mentre lavora: chiedi dati reali (vendite, incassi, journal,
progetti), ricevi risposte pronunciate in streaming, salva note a voce, oppure
attiva il **Coach vendite** che suggerisce una mossa pratica per cliente.

Stack: **app Android nativa** (Kotlin + Jetpack Compose) ⇄ WebSocket ⇄ **gateway
FastAPI** su server locale → provider LLM pluggabili → **VoiceBox** (Whisper Turbo
STT + Kokoro/Qwen TTS). Dati reali facoltativi via **server MCP in sola lettura**.

## Funzionalità

- **Tap-to-Talk** e **mani libere** (VAD on-device), barge-in: puoi interrompere la risposta
- **TTS in streaming frase-per-frase** (bassa latenza percepita) + **filler conversazionali**
  con timer adattivo e anti-ripetizione durante le attese
- **Provider LLM pluggabili** (scelta a caldo dall'app):
  - `local_4090` (default): modello locale su GPU, nessuna API esterna
  - `cloud`: qualsiasi endpoint OpenAI-compatibile
  - `antigravity` (opzionale): CLI a abbonamento, **zero API a pagamento**, con
    lockdown di sessione e fallback automatico al modello locale
- **Modalità Coach vendite**: ascolta la conversazione col cliente e suggerisce UNA
  mossa pratica (obiezioni, prezzi, concorrenti); marcatore `CERCA:` → schede
  prodotto aggregate a schermo, senza mai pronunciare nomi di fornitori
- **Ricerca prodotti** con schede da API fornitori
- **Note a comando vocale**: "salva nel journal…" → proposta di scrittura con conferma
- **Dati reali via MCP sola lettura** (vedi sotto): ERP sqlite, journal/progetti,
  regole di negozio — senza comandi, senza scritture, allowlist esplicita
- **Fallback resiliente**: se un provider fallisce (timeout/errore/risposta vuota),
  il turno riparte sul modello locale sullo stesso messaggio, con frase-ponte

## Architettura

```
App Android (Kotlin/Compose, VAD + AudioRecord 16 kHz)
   │  WebSocket (audio PCM + eventi JSON)
Gateway FastAPI (server locale/LAN)
   ├─ STT: VoiceBox (Whisper Turbo)          ├─ Provider LLM: local / cloud / antigravity
   ├─ TTS streaming: VoiceBox (Kokoro, cloni Qwen opzionali)
   ├─ Filler engine (clip precaricate, timer adattivo)
   ├─ Notes manager (scrittura solo su conferma)
   └─ MCP brainstorm-readonly (stdio, 5 tool sola lettura)
```

## Avvio rapido

### Gateway
```bash
cd gateway
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # poi configura: VoiceBox, provider LLM, (opzionale) AGY_*
.venv/bin/uvicorn app:app --host 0.0.0.0 --port 8795
```

### App Android
```bash
cd android
./gradlew assembleDebug        # debug (firma di build, da disinstallare se c'è la release)
# Firma release: keystore.properties fuori dal repo (vedi android/app/build.gradle.kts)
./gradlew assembleRelease
```
Nell'app: **Impostazioni** → URL del gateway + motore AI + voce + fillers.

### MCP sola lettura (facoltativo, per provider con tool)
```bash
cd mcp-readonly
PYTHON=/percorso/venv/con/fastmcp ./run_all.sh   # 20 test offline, fixture sintetiche
# Registra il server nel workspace del tuo CLI agy (.agents/mcp_config.json)
```
I 5 tool: `context_search` (journal/progetti, con `recent=true` per "ultimi
aggiornamenti"), `read_note` (allowlist esplicita), `danea_sales_totals`
(vendite/incassi di banco per metodo di pagamento), `danea_payments`
(movimenti crediti/bancari, subtotali per segno), `danea_stock` (giacenze).
Modello di sicurezza: nessun comando, nessuna scrittura, SQL fissi parametrizzati
su DB in sola lettura, output capped, gate esplicito per la modalità reale.

## Test

```bash
cd gateway && pytest tests/ -q        # unit test gateway (provider, eco, fillers, TTS)
cd mcp-readonly && ./run_all.sh       # 20 test MCP offline (zero rete, zero dati reali)
```

## Privacy e sicurezza

- Credenziali **fuori dal repo**: `.env` gitignored, keystore in `~/`, token solo via env
- Il server MCP è **sola lettura per costruzione**: nessun tool di comando/scrittura esiste nel codice
- Le voci clonate Qwen sono opzionali e configurabili via env (profile ID tuoi)
- Nessun dato dell'utente nel repo: le fixture dei test sono **sintetiche**

## Documentazione

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — architettura dettagliata
- [`docs/ROADMAP.md`](docs/ROADMAP.md) — roadmap e lezioni apprese

## Licenza

MIT — vedi [LICENSE](LICENSE).
