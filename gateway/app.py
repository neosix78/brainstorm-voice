from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
import uuid

import httpx
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from config import settings
from context_retriever import build_prompt_context_async
from fillers import FillerEngine
from notes_manager import (
    NotesManager,
    WriteIntent,
    WriteProposal,
    classify_write_intent,
    detect_save_intent,
)
from providers import OpenAICompatibleProvider, SentenceStreamBuffer, COACH_SYSTEM_PROMPT, clean_for_speech
from antigravity_provider import AntigravityProvider, AntigravityError, BRIDGE_PHRASE
from voicebox_client import _TTS_TIMEOUT_QWEN
from search_products import run_search
from search_filters import extract_search_filters
from product_enricher import enrich_cards
from voicebox_client import VOICES, VoiceBoxClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("brainstorm.gateway")

voicebox = VoiceBoxClient(
    base_url=settings.voicebox_url,
    language=settings.language,
    whisper_model=settings.whisper_model,
    default_voice=settings.default_voice,
)
filler_engine = FillerEngine(settings.fillers_file, voicebox)
notes_manager = NotesManager(settings.notes_dir, settings.obsidian_mirror_dir)

providers: dict[str, OpenAICompatibleProvider] = {
    "local_4090": OpenAICompatibleProvider(
        provider_id="local_4090",
        label="RTX 4090 Locale (veloce)",
        base_url=settings.llm_local_url,
        model=settings.llm_local_model,
        api_key=settings.llm_local_api_key,
        disable_thinking=True,
    ),
    "cloud": OpenAICompatibleProvider(
        provider_id="cloud",
        label="Cloud API",
        base_url=settings.llm_cloud_url,
        model=settings.llm_cloud_model,
        api_key=settings.llm_cloud_api_key,
        disable_thinking=False,
    ),
}

# Provider Antigravity (agy CLI, Google AI Pro): registrato SOLO se abilitato in
# .env (AGY_ENABLED=true) E binario+workspace presenti. Rollback: AGY_ENABLED=false.
if settings.agy_enabled:
    _agy = AntigravityProvider(
        agy_bin=settings.agy_bin,
        workspace_dir=settings.agy_workspace_dir,
        model=settings.agy_model,
        effort=settings.agy_effort,
        print_timeout_s=settings.agy_print_timeout_s,
    )
    if _agy.configured:
        providers["antigravity"] = _agy
        log.info("Provider antigravity registrato (model=%s)", settings.agy_model)
    else:
        log.warning(
            "AGY_ENABLED=true ma provider non configurato (bin=%s ws=%s): skip",
            settings.agy_bin, settings.agy_workspace_dir,
        )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    warm_task = asyncio.create_task(filler_engine.warm_up())
    quota_task: asyncio.Task[None] | None = None
    if "antigravity" in providers:
        quota_task = asyncio.create_task(_agy_quota_monitor())
    yield
    if quota_task is not None:
        quota_task.cancel()
        try:
            await quota_task
        except asyncio.CancelledError:
            pass
    warm_task.cancel()
    if filler_engine._warm_task and not filler_engine._warm_task.done():
        filler_engine._warm_task.cancel()
    await voicebox.close()
    for p in providers.values():
        await p.close()


async def _agy_quota_monitor() -> None:
    """Monitor quota agy (zero consumo modello): sotto soglia il provider viene
    disabilitato da solo e riabilitato al risorgere della quota (A1 §14)."""
    agy = providers.get("antigravity")
    if agy is None:
        return
    period = max(1, settings.agy_quota_poll_min) * 60
    while True:
        await asyncio.sleep(period)
        try:
            weekly, h5 = await agy.check_quota()
            low = (
                (weekly is not None and weekly < settings.agy_quota_weekly_floor)
                or (h5 is not None and h5 < settings.agy_quota_5h_floor)
            )
            if low and not agy.quota_disabled:
                log.warning(
                    "Quota agy bassa (weekly=%s 5h=%s): provider antigravity DISABILITATO",
                    weekly, h5,
                )
            elif not low and agy.quota_disabled:
                log.info("Quota agy risalita (weekly=%s 5h=%s): provider RIABILITATO", weekly, h5)
            agy.quota_disabled = low
        except Exception as exc:
            log.warning("Monitor quota agy: %s", exc)


app = FastAPI(title="Android Brainstorming Voice Gateway", version="0.1.0", lifespan=lifespan)


@app.get("/health")
async def health() -> JSONResponse:
    vb_ok = await voicebox.health()
    return JSONResponse(
        {
            "status": "ok",
            "voicebox_url": settings.voicebox_url,
            "voicebox_ok": vb_ok,
            "fillers_cached": filler_engine.cached_count,
            "providers": {
                pid: {
                    "label": p.label,
                    "model": p.model,
                    "configured": p.configured,
                }
                for pid, p in providers.items()
            },
            "voices": {k: v["label"] for k, v in VOICES.items()},
            "notes_dir": str(settings.notes_dir),
        }
    )


@app.get("/notes")
async def list_notes() -> JSONResponse:
    return JSONResponse({"notes": notes_manager.list_notes()})


@app.get("/notes/{filename}")
async def read_note(filename: str) -> JSONResponse:
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")
    path = settings.notes_dir / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail="Note not found")
    return JSONResponse({"filename": filename, "content": path.read_text(encoding="utf-8")})


_ACCENT_RE = re.compile(r"[^\w ]+", re.UNICODE)


def _norm_tokens(text: str) -> list[str]:
    """Token minuscoli senza accenti/punteggiatura, per il confronto eco."""
    import unicodedata

    decomposed = unicodedata.normalize("NFD", text.lower())
    stripped = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    stripped = _ACCENT_RE.sub(" ", stripped)
    return [t for t in stripped.split() if t]


@dataclass
class SessionState:
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    provider_id: str = "local_4090"
    voice: str = settings.default_voice
    fillers_enabled: bool = settings.fillers_enabled_default
    sample_rate: int = 16000
    audio_buffer: bytearray = field(default_factory=bytearray)
    messages: list[dict[str, str]] = field(default_factory=list)
    recent_fillers: deque[str] = field(default_factory=lambda: deque(maxlen=3))
    recent_ttfa: deque[float] = field(default_factory=lambda: deque(maxlen=12))
    saved_turns_count: int = 0
    active_turn_task: asyncio.Task[None] | None = None
    # Prossimo utteranza gia' committata: attende il proprio turno SENZA uccidere
    # quello in corso (vedi schedule_turn).
    queued_pcm: bytes | None = None
    pending_writes: dict[str, WriteProposal] = field(default_factory=dict)
    coach_mode: bool = False
    # Errori consecutivi del provider antigravity in QUESTA sessione (A1 §14.5:
    # N=2 → la sessione passa a Qwen; il contatore vive qui, si azzera a
    # riconnessione perché SessionState è per-sessione).
    agy_errors: int = 0

    def schedule_turn(self, ws: WebSocket, pcm: bytes) -> None:
        """Commit NON cancella piu' il turno attivo. Una frase arrivata mentre il
        modello sta rispondendo (barge-in o voce di fondo in mani libere) lo
        azzerava prima della pronuncia: con voci ogni ~10 s nessun turno arrivava
        mai in fondo e l'app 'non rispondeva piu'' (log 25/11 20:06-20:07).
        Il nuovo audio va in una coda a slot singolo: se arrivano piu' utteranze
        mentre il turno corrente lavora, ne resta l'ultima, che parte appena
        quello finisce."""
        if self.active_turn_task and not self.active_turn_task.done():
            self.queued_pcm = pcm
            return
        self.active_turn_task = asyncio.create_task(self._turn_then_drain(ws, pcm))

    async def _turn_then_drain(self, ws: WebSocket, pcm: bytes) -> None:
        try:
            await _run_turn(ws, self, pcm)
        except asyncio.CancelledError:
            # Turno cancellato (turn.cancel / disconnect / session.reset): NON
            # drenare l'audio accodato, o nasce un task orfano che scrive su un
            # socket chiuso o in gara con una ricerca vocale (finding #11).
            raise
        except Exception:
            log.exception("Turn task: errore inatteso")
        if self.queued_pcm is not None:
            nxt, self.queued_pcm = self.queued_pcm, None
            self.active_turn_task = asyncio.create_task(self._turn_then_drain(ws, nxt))

    # Cancellazione eco testuale: testo (token normalizzati) di cio' che l'app ha
    # pronunciato di recente. Con il TTS sul canale MEDIA l'AEC non lo sente, e il
    # microfono in mani libere a volume alto trascrive la PROPRIA risposta come
    # frase dell'utente. Se una commit coincide troppo con un utterance recente,
    # e' eco: si scarta in silenzio.
    spoken_recent: deque[tuple[float, list[str]]] = field(default_factory=lambda: deque(maxlen=24))

    def remember_spoken(self, text: str) -> None:
        toks = _norm_tokens(text)
        if toks:
            self.spoken_recent.append((time.monotonic(), toks))

    def is_probable_echo(self, text: str, window_s: float = 30.0, ratio: float = 0.6) -> bool:
        toks = _norm_tokens(text)
        if len(toks) < 3:  # conferme brevi ("si", "grazie"): mai scartare
            return False
        now = time.monotonic()
        user = set(toks)
        # Token delle frasi pronunciate nella finestra, in ordine. L'eco reale e'
        # spesso l'inizio della risposta = DUE o TRE frasi consecutive, mentre il
        # ricordo e' per-sentenza: da sole non raggiungono il 60% di overlap e
        # l'eco passa da turno legittimo -> turno fantasma che annulla la lettura
        # in corso ("la voce si ferma / non arriva"). Confrontiamo quindi anche
        # le finestre scorrevoli di 2-3 frasi consecutive.
        recent = [
            set(spoken)
            for ts, spoken in self.spoken_recent
            if now - ts <= window_s and spoken
        ]
        for i, spoken_set in enumerate(recent):
            candidates = set(spoken_set)
            for extra in recent[i + 1 : i + 3]:
                candidates |= extra
                if len(user & candidates) / len(user) >= ratio:
                    return True
            if len(user & candidates) / len(user) >= ratio:
                return True
        return False

    def get_provider(self) -> OpenAICompatibleProvider:
        p = providers.get(self.provider_id)
        if p and p.configured:
            # Antigravity: disponibile solo se quota OK e sotto la soglia errori.
            if isinstance(p, AntigravityProvider):
                if p.quota_disabled:
                    return providers["local_4090"]
                if self.agy_errors >= settings.agy_max_errors:
                    return providers["local_4090"]
            return p
        return providers["local_4090"]


async def _select_local_model(state: SessionState) -> None:
    """Scegli il modello del provider locale per questo turno.

    Logica (la 4090 unisce un solo modello alla volta):
    - se la 4090 sta già girando UN altro modello -> USALO (fallback, zero switch,
      non disturba la sessione/altro carico in corso);
    - altrimenti resta il default dell'app (gemma200k = gemma-4-26B @ 200K),
      che si attiva non appena la 4090 è libera.

    Tocca SOLO il provider locale (local_4090): mai il cloud.
    """
    provider = state.get_provider()
    if provider.provider_id != "local_4090":
        return
    # Default SEMPRE dalle settings: provider.model e' un singleton condiviso tra
    # sessioni e il fallback sotto lo sovrascrive a ogni turno (finding #8).
    preferred = settings.llm_local_model
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(2.0, connect=1.0)) as client:
            r = await client.get(
                settings.llm_wake_status_url,
                headers={"Authorization": f"Bearer {settings.llm_local_api_key}"},
            )
            r.raise_for_status()
            running = r.json().get("current_model")
    except Exception as exc:
        log.warning("Selezione modello: wake-status non disponibile, uso default (%s)", exc)
        provider.model = preferred
        return
    if running:
        provider.model = running
        log.info(
            "Turn %s: fallback a modello caldo '%s' (4090 occupata; favorito '%s')",
            state.session_id, running, preferred,
        )
    else:
        provider.model = preferred


async def _send_json(ws: WebSocket, payload: dict[str, Any]) -> None:
    await ws.send_text(json.dumps(payload, ensure_ascii=False))


async def _send_audio_chunk(
    ws: WebSocket,
    *,
    kind: str,
    turn_id: str,
    text: str,
    pcm: bytes,
    sample_rate: int,
) -> None:
    await _send_json(
        ws,
        {
            "type": "audio.chunk",
            "kind": kind,
            "turn_id": turn_id,
            "text": text,
            "sample_rate": sample_rate,
            "pcm_base64": base64.b64encode(pcm).decode("ascii"),
        },
    )


async def _handle_save_note(
    ws: WebSocket,
    state: SessionState,
    turn_id: str,
    instruction: str = "",
    speak_confirmation: bool = True,
) -> None:
    if not state.messages:
        if speak_confirmation:
            msg = "Non ci sono ancora appunti da salvare in questa sessione."
            await _send_json(ws, {"type": "transcript.assistant.done", "text": msg})
            await _say(ws, state, turn_id, msg)
        return

    saved = await notes_manager.save_session(state.messages, state.get_provider(), instruction=instruction)
    state.saved_turns_count = len(state.messages)
    await _send_json(
        ws,
        {
            "type": "note.saved",
            "filename": saved.filename,
            "path": saved.path,
            "title": saved.title,
            "summary": saved.summary,
        },
    )
    if speak_confirmation:
        confirm = f"Fatto, ho salvato i punti salienti nella nota {saved.title}."
        await _send_json(ws, {"type": "transcript.assistant.done", "text": confirm})
        await _say(ws, state, turn_id, confirm)


async def _handle_write_proposal(
    ws: WebSocket,
    state: SessionState,
    turn_id: str,
    intent: WriteIntent,
    user_text: str = "",
) -> None:
    """Genera una proposta di scrittura (journal/progetto), la mostra in app e attende conferma."""
    messages = list(state.messages)
    if user_text and (not messages or messages[-1].get("role") != "user"):
        messages.append({"role": "user", "content": user_text})
    if not messages:
        msg = "Non ci sono ancora scambi da salvare. Parlami e poi chiedimi di nuovo di salvare."
        await _send_json(ws, {"type": "transcript.assistant.done", "text": msg})
        await _say(ws, state, turn_id, msg)
        return

    provider = state.get_provider()
    try:
        proposal = await notes_manager.write_propose(messages, provider, intent)
    except Exception as exc:
        log.exception("write_propose failed")
        await _send_json(ws, {"type": "error", "message": f"Errore generazione: {exc}"})
        return

    token = uuid.uuid4().hex[:12]
    state.pending_writes[token] = proposal

    kind_label = "journal" if proposal.action == "journal" else f"progetto {proposal.title}"
    await _send_json(
        ws,
        {
            "type": "write.proposal",
            "token": token,
            "action": proposal.action,
            "target": proposal.target,
            "title": proposal.title,
            "content": proposal.content,
            "new": proposal.mode == "create",
        },
    )
    msg = f"Ti mostro il testo da salvare in {kind_label}. Confermi o annulli."
    await _send_json(ws, {"type": "transcript.assistant.done", "text": msg})
    await _say(ws, state, turn_id, msg)


async def _execute_write(
    ws: WebSocket,
    state: SessionState,
    turn_id: str,
    token: str,
    speak: bool = True,
) -> None:
    proposal = state.pending_writes.pop(token, None)
    if not proposal:
        await _send_json(ws, {"type": "error", "message": "Proposta non più valida."})
        return
    try:
        result = await notes_manager.write_execute(proposal)
    except Exception as exc:
        log.exception("write_execute failed")
        await _send_json(ws, {"type": "error", "message": f"Errore scrittura: {exc}"})
        return
    await _send_json(
        ws,
        {
            "type": "write.saved",
            "action": result.action,
            "target": result.target,
            "path": result.path,
            "title": result.title,
            "created": result.created,
        },
    )
    if speak:
        verb = "Creato" if result.created else "Aggiornato"
        msg = f"{verb}, ho salvato in {result.action} {result.title}."
        await _send_json(ws, {"type": "transcript.assistant.done", "text": msg})
        await _say(ws, state, turn_id, msg)


async def _speak(ws: WebSocket, state: SessionState, turn_id: str, text: str) -> None:
    """Emette testo + audio per una frase (usato anche per la Modalità Cliente)."""
    await _send_json(ws, {"type": "transcript.assistant.done", "text": text})
    await _say(ws, state, turn_id, text)


async def _say(ws: WebSocket, state: SessionState, turn_id: str, text: str) -> None:
    """Sintetizza e invia l'audio di una frase, SENza inviare transcript.done.

    Il testo passa SEMPRE da clean_for_speech: asterischi/markdown e wikilink
    non devono mai finire in voce (Kokoro li declama: "asterisco asterisco").

    Utile quando il testo a schermo e la frase pronunciate differiscono (es. Coach:
    la bolla mostra la mossa, la voce emette una sintesi controllata senza nomi di
    fornitori, perché il cliente alla cassa sente tutto).
    """
    spoken = clean_for_speech(text)
    if not spoken:
        return
    # Retry + fallback: un clone Qwen impallato (500/timeout sul server VoiceBox) non
    # deve far fallire l'intero turno (nota, ricerca, coach) gia' generato.
    result = await voicebox.synthesize_pcm_retry(spoken, state.voice)
    if not result and voicebox.tts_timeout_for(state.voice) == _TTS_TIMEOUT_QWEN:
        log.warning("Voce %s muta, fallback nicola per %r", state.voice, spoken[:50])
        result = await voicebox.synthesize_pcm_retry(spoken, "nicola")
    if not result:
        return
    pcm, sr = result
    state.remember_spoken(spoken)
    await _send_audio_chunk(ws, kind="response", turn_id=turn_id, text=spoken, pcm=pcm, sample_rate=sr)


# Marcatore usato dal Coach per chiedere al gateway una ricerca prezzi/giacenze.
# Il modello (mani libere + cassa) NON deve mai leggere a voce i nomi dei
# fornitori: la ricerca mostra le schede a schermo, la frase vocale parla solo
# di valore. Formato: una riga `CERCA:<query>` all'inizio della risposta.
_CERCA_RE = re.compile(r"CERCA:\s*(\S+(?:\s+\S+)*)\s*\n")
_CERCA_RE_TAIL = re.compile(r"CERCA:\s*(.+?)\s*$", re.MULTILINE | re.DOTALL)


def _clean_cerca_query(raw: str) -> str | None:
    """Pulisce la query del marcatore CERCA. Il modello a volte ECHEGGIA il
    template del prompt alla lettera ("CERCA:<query in italiano: Samsung Galaxy
    A55>"): si estrae la parte reale dopo i due punti e si scarta la riga se
    non resta nulla di sensato."""
    q = re.sub(r"\s+", " ", (raw or "")).strip()
    m = re.fullmatch(r"<[^:>]*:\s*(.*?)>", q)
    if m:
        q = m.group(1).strip()
    else:
        q = q.strip("<>").strip()
    # senza neanche una lettera/digito non e' una query
    if not q or not re.search(r"[A-Za-z0-9À-ÿ]", q):
        return None
    return q


def split_cerca(text: str) -> tuple[str, str | None]:
    """Separa il marcatore `CERCA:<query>` dal resto di un testo completo."""
    m = _CERCA_RE.search(text)
    if not m:
        m = _CERCA_RE_TAIL.search(text)
        if not m:
            return text, None
    query = _clean_cerca_query(m.group(1) or "")
    cleaned = (text[: m.start()] + text[m.end():]).strip()
    return cleaned, query


def strip_cerca_delta(text: str) -> tuple[str, str | None]:
    """Come split_cerca ma per un delta in streaming: rimuove SOLO i marcatori
    gia' terminati da newline (un marcatore non ancora a capo resta nel testo)."""
    query: str | None = None
    out, pos = "", 0
    for m in _CERCA_RE.finditer(text):
        out += text[pos : m.start()]
        pos = m.end()
        q = _clean_cerca_query(m.group(1) or "")
        if q:
            query = q or query
    out += text[pos:]
    return out, query


class _CoachMarkerStripper:
    """Stria il marcatore `CERCA:<query>` dal flusso in tempo reale di una risposta
    di Coach, così non compare MAI nella bolla (la voce è già deferita).

    Il marcatore è per primo e termina al primo `\\n`. Prima di quel `\\n` accumula
    e NON emette nulla (evita che frammenti come `C`,`E`,`R`... appariano con lo
    streaming per-token); poi emette il testo normale già senza marcatore.
    La ricerca vera e propria è decisa a fine turno via [split_cerca] sul testo
    completo, quindi questa classe ha il solo scopo visivo.
    """

    def __init__(self) -> None:
        self._buf = ""
        self._resolved = False
        self.query: str | None = None

    def feed(self, delta: str) -> str:
        """Ritorna il testo da mostrare ora per questo delta (marcatore strinato)."""
        if self._resolved:
            return delta
        self._buf += delta
        nl = self._buf.find("\n")
        if nl < 0:
            # Prima riga ancora incompleta: attendi il \n.
            return ""
        head = self._buf[:nl]
        rest = self._buf[nl + 1 :]
        cleaned_head, q = split_cerca(head)
        self.query = q
        self._resolved = True
        if rest:
            # Il `\n` è arrivato insieme ad altro testo (streaming a chunk): unisci.
            return f"{cleaned_head} {rest.lstrip()}" if cleaned_head else rest.lstrip()
        # Streaming per-token: il resto della riga scorre dopo come testo normale.
        # Lo spazio finale evita che le righe si fondono ("Perfetto cosa").
        return f"{cleaned_head} " if cleaned_head else ""

    def finish(self) -> str:
        """Chiude lo stream se la prima riga non era ancora completa (nessun \n)."""
        if self._resolved:
            return ""
        self._resolved = True
        cleaned_head, q = split_cerca(self._buf)
        self.query = q
        return cleaned_head


def _fmt_price(value: float) -> str:
    """Prezzo (netto) in formato italiano: 39.9 -> '39,90'."""
    if not value or value <= 0:
        return "?"
    return f"{value:.2f}".replace(".", ",")


async def _coach_search_and_speak(
    ws: WebSocket, state: SessionState, turn_id: str, query: str
) -> None:
    """Coach: ricerca prezzi/giacenze, schede a schermo + sintesi vocale controllata.

    La voce parla SOLO di valore e NON dice mai i nomi dei fornitori (il cliente
    alla cassa sente tutto): 'Ne ho trovati N. Il più economico viene X,XX€ netto.'
    Le schede a schermo mostrano invece tutti i dati, nomi dei fornitori inclusi
    (utili all'utente per scegliere e spiegare).
    """
    await _send_json(ws, {"type": "search.status", "status": "searching", "message": "In ricerca…"})
    try:
        result = await run_search(query, limit=3, suppliers="all", filter_accessories=True)
    except Exception as exc:
        log.exception("coach search failed")
        await _send_json(ws, {"type": "error", "message": f"Ricerca fallita: {exc}"})
        await _send_json(ws, {"type": "search.status", "status": "error"})
        return

    # Schede a schermo: tutti i dati, nomi dei fornitori inclusi.
    await _send_json(
        ws,
        {
            "type": "search.results",
            "query": result.query,
            "total": result.total_found,
            "cards": [c.to_dict() for c in result.cards],
        },
    )

    # Frase vocale controllata: zero nomi, solo valore.
    if result.cards:
        cheapest = min(result.cards, key=lambda c: c.net_cost)
        phrase = f"Ne ho trovati {len(result.cards)}. Il più economico viene {_fmt_price(cheapest.net_cost)} netto."
    else:
        phrase = "Non ho trovati modelli. Le chiederò che prodotto sta cercando."
    await _say(ws, state, turn_id, phrase)

    # Background: arricchimento (non blocca la risposta).
    async def _enrich_background() -> None:
        try:
            enriched = await enrich_cards(result.cards)
            by_id = {c.id: c for c in result.cards}
            for new in enriched:
                old = by_id.get(new.id)
                if old is None or new == old:
                    continue
                await _send_json(ws, {"type": "product.update", "card": new.to_dict()})
            await _send_json(ws, {"type": "search.status", "status": "done"})
        except Exception as exc:
            log.warning("enrich background failed: %s", exc)

    asyncio.create_task(_enrich_background())


async def _handle_search(ws: WebSocket, state: SessionState, turn_id: str, event: dict) -> None:
    """Modalità Cliente: ricerca tra i fornitori, risposta veloce + arricchimento in background.

    1) Invia SUBITO `search.results` (schede con tutti i dati presenti) + frase vocale.
    2) In background arricchisce le card (classe/misure/foto mancanti) e invia `product.update`.
    """
    query = str(event.get("query") or "").strip()
    if not query:
        await _send_json(ws, {"type": "error", "message": "Ricerca: query vuota"})
        return

    limit = int(event.get("limit") or 3)
    suppliers = str(event.get("suppliers") or "all")
    filter_acc = bool(event.get("filter_accessories", True))

    await _send_json(ws, {"type": "search.status", "status": "searching", "message": "In ricerca…"})

    try:
        result = await run_search(query, limit=limit, suppliers=suppliers, filter_accessories=filter_acc)
    except Exception as exc:
        log.exception("search failed")
        await _send_json(ws, {"type": "error", "message": f"Ricerca fallita: {exc}"})
        await _send_json(ws, {"type": "search.status", "status": "error"})
        return

    # Risposta VELOCE e IMMEDIATA: schede base + frase vocale.
    await _send_json(
        ws,
        {
            "type": "search.results",
            "query": result.query,
            "total": result.total_found,
            "cards": [c.to_dict() for c in result.cards],
        },
    )
    phrase = f"Ho trovato {len(result.cards)} modelli. Guarda lo schermo."
    await _speak(ws, state, turn_id, phrase)

    # Background: arricchimento (non blocca la risposta).
    async def _enrich_background() -> None:
        try:
            enriched = await enrich_cards(result.cards)
            by_id = {c.id: c for c in result.cards}
            for new in enriched:
                old = by_id.get(new.id)
                if old is None or new == old:
                    continue
                await _send_json(ws, {"type": "product.update", "card": new.to_dict()})
            await _send_json(ws, {"type": "search.status", "status": "done"})
        except Exception as exc:
            log.warning("enrich background failed: %s", exc)

    asyncio.create_task(_enrich_background())


async def _handle_voice_search(
    ws: WebSocket, state: SessionState, turn_id: str, pcm_bytes: bytes
) -> None:
    """Passo 9 — ricerca vocale: trascrive, estrai filtri con LLM, cerca, rispondi.

    L'app invia l'audio (`search.voice.start` → chunk binari → `search.voice.commit`).
    Qui si trascrive, si estraggono i filtri strutturati (marca include/escludi,
    capenza, fascia) con un singolo passaggio LLM, se la ricerca ha risultati si
    restituiscono le schede come in una ricerca normale (ranking prezzo crescente).
    """
    query_text = await voicebox.transcribe_pcm16(pcm_bytes, sample_rate=state.sample_rate)
    if not query_text:
        await _send_json(ws, {"type": "error", "message": "Non ho sentito nulla"})
        await _send_json(ws, {"type": "state", "state": "idle"})
        return

    # Feedback immediato: l'estrazione LLM dei filtri può durare diversi secondi
    # (modello locale lento). Segnaliamo "In ricerca…" subito, prima di aspettare.
    await _send_json(ws, {"type": "search.status", "status": "searching", "message": "In ricerca…"})

    provider = state.get_provider()
    # Un solo passaggio LLM per filtri + termine. In caso di fallimento, fallback
    # sul testo originale senza filtri: la ricerca funziona comunque.
    query, filters = await extract_search_filters(
        query_text, provider.complete, max_tokens=120
    )

    try:
        result = await run_search(
            query,
            limit=3,
            suppliers="all",
            filter_accessories=True,
            filters=filters,
        )
    except Exception as exc:
        log.exception("voice search failed")
        await _send_json(ws, {"type": "error", "message": f"Ricerca fallita: {exc}"})
        await _send_json(ws, {"type": "search.status", "status": "error"})
        await _send_json(ws, {"type": "state", "state": "idle"})
        return

    await _send_json(
        ws,
        {
            "type": "search.results",
            "query": result.query,
            "total": result.total_found,
            "cards": [c.to_dict() for c in result.cards],
        },
    )
    phrase = f"Ho trovato {len(result.cards)} modelli. Guarda lo schermo."
    await _speak(ws, state, turn_id, phrase)

    # Senza idle finale l'app resta incollata su LISTENING/"Cercando…" anche
    # se la ricerca e' andata bene (finding #7.3).
    await _send_json(ws, {"type": "state", "state": "idle"})

    async def _enrich_background() -> None:
        try:
            enriched = await enrich_cards(result.cards)
            by_id = {c.id: c for c in result.cards}
            for new in enriched:
                old = by_id.get(new.id)
                if old is None or new == old:
                    continue
                await _send_json(ws, {"type": "product.update", "card": new.to_dict()})
            await _send_json(ws, {"type": "search.status", "status": "done"})
        except Exception as exc:
            log.warning("enrich background failed: %s", exc)

    asyncio.create_task(_enrich_background())


class _TurnClock:
    """Event che registra il tempo tra l'inizio del turno e il primo audio reale (TTFA).

    Usato per adattare la soglia dei filleri al passo reale del modello: più è veloce,
    più il filler deve aspettare (o non partire proprio).
    """

    def __init__(self, t0: float) -> None:
        self._t0 = t0
        self._ttfa: float | None = None
        self._event = asyncio.Event()

    def set(self) -> None:
        if self._ttfa is None:
            self._ttfa = time.monotonic() - self._t0
        self._event.set()

    async def wait(self, timeout: float | None = None) -> bool:
        """True se l'audio è arrivato entro timeout, False se è scaduto."""
        if timeout is None:
            await self._event.wait()
            return True
        try:
            await asyncio.wait_for(self._event.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    @property
    def is_set(self) -> bool:
        return self._event.is_set()

    @property
    def ttfa(self) -> float | None:
        return self._ttfa


def _rollback_dangling_user(state: SessionState, appended: bool) -> None:
    """Toglie l'ultimo messaggio `user` se il turno e' finito senza risposta
    `assistant` (errore, cancellazione, "OK" del Coach): due `user` consecutivi
    violano l'alternanza stretta del chat template di Gemma, che risponde 400 a
    tutti i turni successivi fino a session.reset (finding #12)."""
    if appended and state.messages and state.messages[-1].get("role") == "user":
        state.messages.pop()


def _filler_threshold_seconds(state: SessionState) -> float:
    """Soglia adattiva in secondi: max(floor, mediana TTFA recente * factor)."""
    floor = settings.filler_delay_ms / 1000.0
    if state.recent_ttfa:
        ordered = sorted(state.recent_ttfa)
        median = ordered[len(ordered) // 2]
        return max(floor, median * settings.filler_adaptive_factor)
    return floor


async def _run_turn(ws: WebSocket, state: SessionState, pcm_bytes: bytes) -> None:
    turn_id = uuid.uuid4().hex[:8]
    t0 = time.monotonic()
    clock = _TurnClock(t0)
    # Assegnato SOLO quando il modello inizia a generare (linea sotto). Noto fin
    # dall'inizio così il finally può sempre cancellarlo senza UnboundLocalError
    # quando il turno torna prima (ASR muto, intento scrito, errore).
    filler_task: asyncio.Task[None] | None = None
    user_msg_appended = False
    produced_audio = False

    async def filler_watchdog() -> None:
        if not state.fillers_enabled or voicebox.is_silent(state.voice):
            return
        if state.coach_mode:
            # In Coach la voce parte solo a fine turno (o mai, se il modello
            # risponde "OK"): il watchdog parlerebbe al cliente alla cassa
            # durante la ricerca (finding #14).
            return
        # Soglia ADATTIVA: si adatta al passo reale del modello. Con modelli veloci vale il
        # floor (filler_delay_ms), così i filleri NON partono su risposte rapide.
        threshold = _filler_threshold_seconds(state)

        # 1) filler "primary" quando la risposta tarda più della soglia.
        if not await clock.wait(timeout=threshold):
            clip = await filler_engine.get_filler(state.voice, "primary", state.recent_fillers)
            if clip and not clock.is_set:
                log.info("Turn %s: sending primary filler at %.2fs (%r)", turn_id, time.monotonic() - t0, clip.text)
                await _send_json(ws, {"type": "state", "state": "speaking"})
                state.remember_spoken(clip.text)
                await _send_audio_chunk(
                    ws,
                    kind="filler",
                    turn_id=turn_id,
                    text=clip.text,
                    pcm=clip.pcm,
                    sample_rate=clip.sample_rate,
                )

        # 2) filler "extended" solo se resta muto anche dopo un ulteriore intervallo.
        gap = max(1.0, settings.filler_min_gap_ms / 1000.0)
        if not await clock.wait(timeout=gap):
            clip2 = await filler_engine.get_filler(state.voice, "extended", state.recent_fillers)
            if clip2 and not clock.is_set:
                log.info("Turn %s: sending extended filler at %.2fs (%r)", turn_id, time.monotonic() - t0, clip2.text)
                await _send_json(ws, {"type": "state", "state": "speaking"})
                state.remember_spoken(clip2.text)
                await _send_audio_chunk(
                    ws,
                    kind="filler",
                    turn_id=turn_id,
                    text=clip2.text,
                    pcm=clip2.pcm,
                    sample_rate=clip2.sample_rate,
                )

    try:
        await _send_json(ws, {"type": "state", "state": "thinking"})
        user_text = await voicebox.transcribe_pcm16(pcm_bytes, sample_rate=state.sample_rate)
        if not user_text:
            clock.set()
            if len(pcm_bytes) >= state.sample_rate * 2 * 0.2:
                # C'era audio ma Whisper non ha sentito parole: senza messaggio
                # l'app resta muta su "idle" e l'utente non capisce perche'.
                log.info(
                    "Turn %s: %.1fs di audio, nessuna parola riconosciuta",
                    turn_id, len(pcm_bytes) / (state.sample_rate * 2.0),
                )
                await _send_json(ws, {"type": "error", "message": "Non ho sentito nulla"})
            await _send_json(ws, {"type": "state", "state": "idle"})
            return

        # Eco dell'altoparlante: il microfono in mani libere, col TTS forte sul
        # canale media, a volte trascrive la PROPRIA risposta dell'app come frase
        # dell'utente (l'AEC non ha il riferimento sul canale media). Se il testo
        # assomiglia troppo a qualcosa pronunciato da poco, e' eco: si butta via.
        if state.is_probable_echo(user_text):
            log.info("Turn %s: eco TTS scartato: %r", turn_id, user_text[:70])
            clock.set()
            await _send_json(ws, {"type": "state", "state": "idle"})
            return

        await _send_json(ws, {"type": "transcript.user", "text": user_text})

        # Sceglie il modello locale per questo turno (gemma200k di default; se la 4090
        # sta già girando un altro modello, usa quello per non switchare e non disturbare).
        await _select_local_model(state)

        # Voice-triggered write to journal/projects ("salva nel journal", "aggiorna il progetto ...")
        # Controllato PRIMA del salvataggio note generico: "salva nel journal questa sessione"
        # contiene sia "salva" che "sessione", quindi andrebbe catturato dal salvataggio generico.
        write_intent = classify_write_intent(user_text)
        if write_intent:
            await _handle_write_proposal(ws, state, turn_id, write_intent, user_text)
            clock.set()
            await _send_json(ws, {"type": "state", "state": "idle"})
            return

        # Voice-triggered note save ("salva i punti salienti", "segnati questo", ...)
        is_save, instruction = detect_save_intent(user_text)
        if is_save:
            await _handle_save_note(ws, state, turn_id, instruction=instruction, speak_confirmation=True)
            clock.set()
            await _send_json(ws, {"type": "state", "state": "idle"})
            return

        state.messages.append({"role": "user", "content": user_text})
        user_msg_appended = True
        # Keep rolling context window lean for low latency
        if len(state.messages) > 24:
            state.messages = state.messages[-24:]
            # Il taglio deve cominciare su `user`: Gemma rifiuta un contesto che
            # inicia con `assistant` (HTTP 400 su ogni turno seguente, finding #12).
            if state.messages and state.messages[0].get("role") != "user":
                del state.messages[0]

        provider = state.get_provider()
        sentence_buf = SentenceStreamBuffer()
        tts_queue: asyncio.Queue[str | None] = asyncio.Queue()
        full_reply_parts: list[str] = []
        context_text = (
            # async: i subprocess.run() del retrieval (fino a 75 s) non devono
            # bloccare il loop asyncio, o si perdono i ping WS e le altre
            # sessioni (finding #9).
            await build_prompt_context_async(settings.context_mode, user_text)
            if settings.context_enabled
            else ""
        )

        # I piccoli LLM locali a volte entrano in loop e ripetono la stessa
        # frase (o una sua estensione) dentro il MEDESIMO stream: la sentiremmo
        # doppia. Ricordiamo le ultime frasi e saltiamo le ripetizioni.
        spoken_recent: list[str] = []

        def _is_repeat(sentence: str) -> bool:
            norm = re.sub(r"[^\w]+", "", sentence.lower())
            if not norm:
                return True
            for prev in spoken_recent:
                if norm == prev or (
                    len(prev) > 20 and len(norm) > 20 and (norm.startswith(prev) or prev.startswith(norm))
                ):
                    return True
            spoken_recent.append(norm)
            del spoken_recent[:-3]
            return False

        async def tts_worker() -> None:
            nonlocal produced_audio
            voicebox_down = False
            consecutive_failures = 0
            # Voce di ripiego presa a META' turno quando quella richiesta resta
            # muta (tipico: cloni Qwen in timeout sulla GPU occupata). L'utente
            # sente un cambio di timbro, ma NON il silenzio che gli faceva
            # credere l'app bloccata ("risponde e poi tace", log 25/11).
            fallback_voice: str | None = None
            while True:
                sentence = await tts_queue.get()
                if sentence is None:
                    break
                if state.coach_mode and sentence.strip().strip(".!?,;: ").upper() == "OK":
                    # "OK" = niente da dire: non pronunciarlo (evita interruzioni inutili).
                    continue
                if _is_repeat(sentence):
                    log.info("Turn %s: ripetizione TTS saltata: %r", turn_id, sentence[:60])
                    continue
                if voicebox_down:
                    # VoiceBox già caduto questo turno: saltiamo le sintesi
                    # rimanenti. La risposta in testo arriva lo stesso.
                    continue
                # Timeout automatico per-engine (Kokoro 8 s, Qwen 20 s): il
                # vecchio 6 s fisso tronchava TUTTE le frasi dei cloni Qwen.
                voice_key = fallback_voice or state.voice
                _, spec = voicebox.resolve_voice(voice_key)
                # Cloni Qwen: UN solo tentativo. Se l'engine è impallato, un
                # secondo tentativo sullo stesso engine brucia solo altri 20 s
                # nel silenzio; meglio passare subito a Kokoro (sotto).
                attempts = 1 if spec["engine"] == "qwen" else 2
                result = await voicebox.synthesize_pcm_retry(
                    sentence, voice_key, attempts=attempts
                )
                if not result and spec["engine"] == "qwen":
                    log.info(
                        "Turn %s: voce %s muta, il resto del turno lo legge nicola (kokoro)",
                        turn_id, voice_key,
                    )
                    result = await voicebox.synthesize_pcm_retry(sentence, "nicola", attempts=1)
                    if result:
                        fallback_voice = "nicola"
                if not result:
                    # Un solo fallimento isolato (frase lunga/occupata) NON deve
                    # zittire il resto della risposta: si dichiara VoiceBox giù
                    # solo dopo 2 frasi consecutive mancate.
                    consecutive_failures += 1
                    if consecutive_failures >= 2:
                        voicebox_down = True
                    continue
                consecutive_failures = 0
                pcm, sr = result
                if not pcm:
                    continue
                if not clock.is_set:
                    clock.set()
                    produced_audio = True
                    log.info("Turn %s: TTFA %.2fs (provider=%s)", turn_id, time.monotonic() - t0, provider.provider_id)
                    await _send_json(ws, {"type": "state", "state": "speaking"})
                state.remember_spoken(sentence)
                await _send_audio_chunk(
                    ws,
                    kind="response",
                    turn_id=turn_id,
                    text=sentence,
                    pcm=pcm,
                    sample_rate=sr,
                )

        tts_task = asyncio.create_task(tts_worker())
        # Il watchdog dei filleri parte SOLO qui: conta solo il tempo di generazione del
        # modello, non la trascrizione né i controlli d'intento. Così il filler non parte
        # mentre l'app trascrive la tua voce né prima che il modello inizi a rispondere.
        filler_task = asyncio.create_task(filler_watchdog())
        coach = state.coach_mode
        marker = _CoachMarkerStripper()
        agy_failed: str | None = None
        try:
            async for delta in provider.stream_chat(
                state.messages,
                # Il coach di vendita non deve ricevere il contesto di brainstorming
                # (note/progetti): prompt pulito, solo COACH_SYSTEM_PROMPT.
                extra_context="" if coach else context_text,
                system_prompt=COACH_SYSTEM_PROMPT if coach else "",
                max_tokens=45 if coach else 160,
            ):
                full_reply_parts.append(delta)
                if coach:
                    # Stria il marcatore `CERCA:<query>` (se presente) così non
                    # compare MAI nella bolla. In modalità Coach la frase vocale
                    # è deferita a fine turno (mossa normale o sintesi di
                    # ricerca): SEMPRE senza nomi di fornitori.
                    delta = marker.feed(delta)
                else:
                    for sentence in sentence_buf.feed(delta):
                        await tts_queue.put(sentence)
                await _send_json(ws, {"type": "transcript.assistant.delta", "text": delta})

            if coach:
                # Stream terminato senza \n sulla prima riga: emetti il testo
                # già risolto (mossa normale o, se era un marcatore, testo vuoto).
                finished = marker.finish()
                if finished:
                    await _send_json(ws, {"type": "transcript.assistant.delta", "text": finished})

            tail = sentence_buf.flush()
            if tail:
                await tts_queue.put(tail)
        except Exception as exc:
            # Fallback §11: SOLO per il provider antigravity, NESSUN retry agy.
            # Errore/timeout/risposta vuota → turno Qwen sullo STESSO messaggio.
            if provider.provider_id != "antigravity":
                raise
            agy_failed = f"{type(exc).__name__}: {exc}"
            log.warning("Turn %s: agy FALLITO (%s)", turn_id, agy_failed)
        finally:
            tts_queue.put_nowait(None)
            try:
                await tts_task
            except asyncio.CancelledError:
                # Turno cancellato: la coda TTS non deve piu' sintetizzare né
                # inviare chunk di una risposta morta (finding #11.2).
                tts_task.cancel()
                try:
                    await tts_task
                except asyncio.CancelledError:
                    pass
                raise

        full_reply = "".join(full_reply_parts).strip()

        # --- Fallback antigravity → Qwen (design §11, decisione A1) --------------
        if provider.provider_id == "antigravity" and (agy_failed or not full_reply):
            state.agy_errors += 1
            reason = agy_failed or "risposta vuota (V5)"
            log.warning(
                "Turn %s: agy inaccessibile (%s) — errori sessione %d/%d",
                turn_id, reason, state.agy_errors, settings.agy_max_errors,
            )
            if coach:
                # Coach con agy: niente fallback CERCA/marker → turno perso in modo pulito.
                _rollback_dangling_user(state, user_msg_appended)
                await _send_json(ws, {"type": "transcript.assistant.done", "text": ""})
            else:
                # Stesso messaggio utente in history (NON rollback): Qwen riprende da lì.
                full_reply_parts.clear()
                sentence_buf = SentenceStreamBuffer()
                tts_queue = asyncio.Queue()
                provider = providers["local_4090"]
                await tts_queue.put(BRIDGE_PHRASE)
                tts_task = asyncio.create_task(tts_worker())
                try:
                    async for delta in provider.stream_chat(
                        state.messages,
                        extra_context=context_text,
                        system_prompt="",
                        max_tokens=160,
                    ):
                        full_reply_parts.append(delta)
                        for sentence in sentence_buf.feed(delta):
                            await tts_queue.put(sentence)
                        await _send_json(ws, {"type": "transcript.assistant.delta", "text": delta})
                    tail = sentence_buf.flush()
                    if tail:
                        await tts_queue.put(tail)
                finally:
                    tts_queue.put_nowait(None)
                    try:
                        await tts_task
                    except asyncio.CancelledError:
                        tts_task.cancel()
                        try:
                            await tts_task
                        except asyncio.CancelledError:
                            pass
                full_reply = "".join(full_reply_parts).strip()
        elif provider.provider_id == "antigravity" and not agy_failed:
            # Turno agy riuscito: azzera il contatore errori di sessione.
            state.agy_errors = 0

        if coach:
            cleaned, search_query = split_cerca(full_reply)
        else:
            # In Brainstorming il marcatore CERCA: non esiste: una parola simile
            # emessa per caso dall'LLM scatenava una ricerca prodotti fantasma
            # (finding #21).
            cleaned, search_query = full_reply, ""
        coach_silent = state.coach_mode and cleaned.rstrip(".!?,;: ").upper() == "OK"

        if search_query:
            # Ricerca: schede a schermo + frase vocale controllata (senza nomi).
            await _coach_search_and_speak(ws, state, turn_id, search_query)
            # La bolla mostra la mossa (senza marcatore), se il modello ne ha
            # emesso una; altrimenti resta vuota e vede solo le schede.
            if cleaned and not coach_silent:
                state.messages.append({"role": "assistant", "content": cleaned})
                await _send_json(ws, {"type": "transcript.assistant.done", "text": cleaned})
            else:
                _rollback_dangling_user(state, user_msg_appended)
                await _send_json(ws, {"type": "transcript.assistant.done", "text": ""})
        elif full_reply and not coach_silent:
            state.messages.append({"role": "assistant", "content": cleaned})
            if coach:
                # Coach: la frase vocale e' decisa SOLO qui (in streaming non e'
                # mai andata in TTS), quindi va pronunciata ora.
                await _speak(ws, state, turn_id, cleaned)
                produced_audio = True
            else:
                # Brainstorming: le frasi sono gia' state pronunciate in streaming
                # dal tts_worker. Qui si CHIUDE SOLO la bolla: _speak qui faceva
                # riproporre l'intera risposta una seconda volta (in grezzo, con
                # gli asterischi letti a voce). MAI doppiare l'audio.
                await _send_json(ws, {"type": "transcript.assistant.done", "text": cleaned})
        elif coach_silent:
            # Solo "OK": pulisce la bolla live in app, nessun messaggio, nessun salvataggio.
            # La "user" senza risposta va tolta: spezzerebbe l'alternanza Gemma (#12).
            _rollback_dangling_user(state, user_msg_appended)
            await _send_json(ws, {"type": "transcript.assistant.done", "text": ""})

        await _send_json(ws, {"type": "state", "state": "idle"})
    except asyncio.CancelledError:
        _rollback_dangling_user(state, user_msg_appended)
        log.info("Turn %s cancelled", turn_id)
        raise
    except Exception as exc:
        _rollback_dangling_user(state, user_msg_appended)
        log.exception("Turn %s failed: %s", turn_id, exc)
        try:
            await _send_json(ws, {"type": "error", "message": f"Errore turno: {exc}"})
            await _send_json(ws, {"type": "state", "state": "idle"})
        except Exception:
            log.debug("Turn %s: invio errore fallito (socket chiuso?)", turn_id)
    finally:
        clock.set()
        # Registra il TTFA solo se il turno ha PRODOTTO audio reale: i turni
        # vuoti/eco/errori accorcerebbero la soglia filleri finché parla sempre
        # anche quando non serve (finding #14.2).
        if clock.ttfa is not None and produced_audio:
            state.recent_ttfa.append(clock.ttfa)
        if filler_task is not None:
            filler_task.cancel()
            try:
                await filler_task
            except asyncio.CancelledError:
                pass


@app.websocket("/ws/session")
async def ws_session(ws: WebSocket) -> None:
    await ws.accept()
    state = SessionState()
    log.info("Session %s connected", state.session_id)
    # Se il warm-up all'avvio del servizio era fallito (VoiceBox non ancora su),
    # alla prima connessione riprova in background: i fillersi si ricostruiscono
    # da soli invece di restare 0 per sempre (fillers_cached:0 nei log per giorni).
    if state.fillers_enabled:
        filler_engine.ensure_warmed()

    await _send_json(
        ws,
        {
            "type": "session.ready",
            "session_id": state.session_id,
            "provider": state.provider_id,
            "voice": state.voice,
            "fillers_enabled": state.fillers_enabled,
            "fillers_cached": filler_engine.cached_count,
            "coach_mode": state.coach_mode,
            "providers": [
                {"id": pid, "label": p.label, "configured": p.configured}
                for pid, p in providers.items()
            ],
            "voices": [{"id": k, "label": v["label"]} for k, v in VOICES.items()],
        },
    )

    try:
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                break

            if message.get("bytes") is not None:
                state.audio_buffer.extend(message["bytes"])
                # Tetto duro ~90 s di PCM16: senza, un VAD che non chiude mai
                # l'utteranza (rumore di negozio) accumula senza fine e Whisper
                # riceve un payload gigante (finding #6).
                max_buf = state.sample_rate * 2 * 90
                if len(state.audio_buffer) > max_buf:
                    log.warning("Session %s: buffer audio > 90 s, taglio", state.session_id)
                    del state.audio_buffer[: len(state.audio_buffer) - max_buf]
                continue

            raw_text = message.get("text")
            if not raw_text:
                continue

            try:
                event = json.loads(raw_text)
            except json.JSONDecodeError:
                continue

            etype = event.get("type")

            if etype == "session.config":
                req_provider = event.get("provider")
                if req_provider in providers:
                    state.provider_id = req_provider
                req_voice = event.get("voice")
                if req_voice in VOICES:
                    if req_voice != state.voice:
                        log.info(
                            "Session %s: voce cambiata %s -> %s (a caldo, turno corrente incluso)",
                            state.session_id, state.voice, req_voice,
                        )
                    state.voice = req_voice
                elif req_voice is not None:
                    log.warning(
                        "Session %s: voce %r sconosciuta, resta %s",
                        state.session_id, req_voice, state.voice,
                    )
                if "fillers_enabled" in event:
                    state.fillers_enabled = bool(event["fillers_enabled"])
                if "sample_rate" in event:
                    state.sample_rate = int(event["sample_rate"])
                await _send_json(
                    ws,
                    {
                        "type": "session.configured",
                        "provider": state.provider_id,
                        "voice": state.voice,
                        "fillers_enabled": state.fillers_enabled,
                    },
                )

            elif etype == "turn.start":
                # NON si cancella piu' il turno attivo (vedi schedule_turn): la
                # nuova utteranza si accoda. Lo stop manuale resta turn.cancel.
                log.info("Session %s: turn.start", state.session_id)
                state.pending_writes.clear()
                state.audio_buffer.clear()
                await _send_json(ws, {"type": "state", "state": "listening"})

            elif etype == "turn.commit":
                pcm_snapshot = bytes(state.audio_buffer)
                state.audio_buffer.clear()
                # Osservabilita' (finding #19): senza queste righe, su una
                # sessione muta come 02/12 07:49 non si capisce se il telefono
                # non ha mandato audio o ha committato vuoti.
                if len(pcm_snapshot) < state.sample_rate * 2 * 0.2:
                    log.info(
                        "Session %s: turn.commit di %.0f ms di audio -> troppo breve, ignorato",
                        state.session_id, (len(pcm_snapshot) / (state.sample_rate * 2.0)) * 1000.0,
                    )
                    await _send_json(ws, {"type": "state", "state": "idle"})
                else:
                    log.info("Session %s: turn.commit %.1fs di audio", state.session_id, len(pcm_snapshot) / (state.sample_rate * 2.0))
                    state.schedule_turn(ws, pcm_snapshot)

            elif etype == "turn.cancel":
                log.info("Session %s: turn.cancel", state.session_id)
                state.audio_buffer.clear()
                state.queued_pcm = None
                if state.active_turn_task and not state.active_turn_task.done():
                    state.active_turn_task.cancel()
                await _send_json(ws, {"type": "state", "state": "idle"})

            elif etype == "turn.abort_buffer":
                # Utteranza troppo breve dal VAD: butta SOLO l'audio accumulato,
                # NON il turno attivo/accodato (un colpo di tosse non deve piu'
                # azzerare una risposta in elaborazione, finding #15.2).
                state.audio_buffer.clear()

            elif etype == "note.save":
                instruction = str(event.get("instruction") or "")
                speak = bool(event.get("speak", False))
                turn_id = uuid.uuid4().hex[:8]
                try:
                    await _handle_save_note(ws, state, turn_id, instruction=instruction, speak_confirmation=speak)
                except Exception as exc:  # noqa: BLE001 - mai far cadere la ws
                    log.exception("note.save failed")
                    await _send_json(ws, {"type": "error", "message": f"Salvataggio fallito: {exc}"})
                    await _send_json(ws, {"type": "state", "state": "idle"})

            elif etype == "write.confirm":
                token = str(event.get("token") or "")
                turn_id = uuid.uuid4().hex[:8]
                try:
                    await _execute_write(ws, state, turn_id, token, speak=True)
                except Exception as exc:  # noqa: BLE001
                    log.exception("write.confirm failed")
                    await _send_json(ws, {"type": "error", "message": f"Scrittura fallita: {exc}"})
                    await _send_json(ws, {"type": "state", "state": "idle"})

            elif etype == "write.deny":
                token = str(event.get("token") or "")
                state.pending_writes.pop(token, None)
                await _send_json(ws, {"type": "state", "state": "idle"})

            elif etype == "session.reset":
                if state.active_turn_task and not state.active_turn_task.done():
                    state.active_turn_task.cancel()
                state.queued_pcm = None
                state.messages.clear()
                state.audio_buffer.clear()
                state.saved_turns_count = 0
                state.pending_writes.clear()
                state.coach_mode = False
                await _send_json(ws, {"type": "state", "state": "idle"})

            elif etype == "coach.toggle":
                # Modalità Coach: attiva/disattiva il coach di vendita (turno vocale).
                # `on` opzionale: se presente forza lo stato (set idempotente),
                # altrimenti commuta. L'app usa `on` per non dipendere dallo stato attuale.
                if event.get("on") is not None:
                    state.coach_mode = bool(event["on"])
                else:
                    state.coach_mode = not state.coach_mode
                await _send_json(
                    ws,
                    {
                        "type": "coach.state",
                        "coach_mode": state.coach_mode,
                        "session_id": state.session_id,
                    },
                )
                if state.coach_mode:
                    await _send_json(ws, {"type": "state", "state": "idle"})
                    welcome = "Coach di vendita attivo. Parla con me del cliente."
                    await _send_json(ws, {"type": "coach.welcome", "text": welcome})

                    # Parla il benvenuto: il gateway possiede VoiceBox, quindi sintetizza
                    # e invia l'audio come audio.chunk (kind="welcome"). L'app lo riproduce
                    # senza lo status "sta rispondendo". task non blocking.
                    async def _speak_welcome() -> None:
                        try:
                            result = await voicebox.synthesize_pcm_retry(welcome, state.voice)
                            if not result:
                                return
                            pcm, sr = result
                            if pcm:
                                state.remember_spoken(welcome)
                                await _send_audio_chunk(
                                    ws,
                                    kind="welcome",
                                    turn_id=state.session_id,
                                    text=welcome,
                                    pcm=pcm,
                                    sample_rate=sr,
                                )
                        except Exception:  # noqa: BLE001 - il benvenuto non deve rompere il toggle
                            log.exception("welcome TTS failed")

                    asyncio.create_task(_speak_welcome())

            elif etype == "search.start":
                # Modalità Cliente: ricerca prodotti (non è un turno LLM).
                try:
                    await _handle_search(ws, state, uuid.uuid4().hex[:8], event)
                except Exception as exc:  # noqa: BLE001 - mai far cadere la ws
                    log.exception("search.start failed")
                    await _send_json(ws, {"type": "error", "message": f"Ricerca fallita: {exc}"})
                    await _send_json(ws, {"type": "search.status", "status": "error"})

            elif etype == "search.voice.start":
                # Passo 9: prepara un turno di ricerca vocale (azzera il buffer audio).
                if state.active_turn_task and not state.active_turn_task.done():
                    state.active_turn_task.cancel()
                state.queued_pcm = None
                state.audio_buffer.clear()
                await _send_json(ws, {"type": "state", "state": "listening"})

            elif etype == "search.voice.commit":
                pcm_snapshot = bytes(state.audio_buffer)
                state.audio_buffer.clear()
                state.queued_pcm = None
                if state.active_turn_task and not state.active_turn_task.done():
                    state.active_turn_task.cancel()

                async def _guarded_voice_search(pcm: bytes = pcm_snapshot) -> None:
                    # Senza questa guardia un errore (es. Whisper giù) uccideva
                    # il task in silenzio e l'app restava bloccata su
                    # "Cercando…" / LISTENING per sempre (finding #7.2).
                    try:
                        await _handle_voice_search(ws, state, uuid.uuid4().hex[:8], pcm)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        log.exception("voice search failed")
                        try:
                            await _send_json(ws, {"type": "error", "message": "Ricerca vocale fallita"})
                        except Exception:
                            return
                        await _send_json(ws, {"type": "state", "state": "idle"})

                state.active_turn_task = asyncio.create_task(_guarded_voice_search())

    except WebSocketDisconnect:
        pass
    finally:
        if state.active_turn_task and not state.active_turn_task.done():
            state.active_turn_task.cancel()
        # Non lasciare audio accodato che riavvii turni su una socket morta.
        state.queued_pcm = None
        log.info("Session %s disconnected", state.session_id)
