from __future__ import annotations

import json
import logging
import re
from typing import Any, AsyncIterator

import httpx

log = logging.getLogger("brainstorm.providers")

SYSTEM_PROMPT = (
    "Sei un partner di brainstorming vocale in italiano. Parli a voce in tempo reale: "
    " sii ESTREMAMENTE sintetico. REGOLA DI SINTESI (rigida): rispondi con UNA sola "
    "frase, al massimo due brevi. Mai piu' di 25-30 parole, salvo che l'utente non "
    "chieda esplicitamente di approfondire. Zero formattazione markdown, zero "
    "premessi, zero ripeterlo quello che ha appena detto: un'idea, o UNA domanda "
    "mirata, o un rischio concreto. Vai dritto al punto.\n"
    "CONTESTO: sotto trovi progetti, journal e dati reali dell'utente. USALI: rispondi "
    "collegandoti a quello che sai gia' (obiettivi, stato, prossime azioni) e "
    "proponi il prossimo passo concreto per lui. Se i suoi dati non coprono la "
    "domanda, dillo in una frase. Mai inventare fatti sui suoi progetti. Non "
    "ripetere MAI la stessa frase due volte: ogni frase vale una sola volta."
)

# Prompt della Modalità Coach: suggerimento di vendita singolo, breve, in tempo reale.
COACH_SYSTEM_PROMPT = (
    "Sei il coach di vendita del titolare di un negozio di elettronica "
    "(smartphone, TV, elettrodomestici, informazione).\n"
    "Ascolti cio' che il titolare sta dicendo al cliente e gli dai UNA sola mossa "
    "pratica, in italiano, massimo 16 parole, da usare subito.\n"
    "RISCONDI SOLO con il testo della mossa, senza nessuna etichetta o prefisso "
    "('Mossa:', 'Risposta:', ecc.).\n"
    "DECIDI PRIMA: interviene SOLO se il cliente ha espresso un'obiezione, un "
    "dubbio, una domanda, un'occasione o un rifiuto (prezzo, Amazon, tempi, "
    "competitor, 'ci devo pensare', 'sto solo guardando', saluti se c'e' da "
    "incuriosire). Se sta salutando in modo cordiale senza spunto, ringraziando o "
    "guardando senza fretta e non c'e' un'opportunita' concreta, rispondi "
    "ESATTAMENTE 'OK' e resta silenzioso. Meglio tacere che riempire: un saluto "
    "cordiale ('buongiorno', 'come va', 'perfetto, grazie', 'va bene') non va mai "
    "risposto con un consiglio.\n"
    "SCEGLI tu, di volta in volta, LA tecnica piu' adatta a cio' che hai sentito:\n"
    "- Cialdini: reciprocita (offri un micro-valore), prova sociale (altri clienti "
    "come lui), autorita (esperto di zona), impegno/coerenza (micro-si), simpatia, "
    "scarsita onesta (pezzo/ultimo pezzo/promo che scade).\n"
    "- Empatia tattica Voss: etichetta l'emozione ('Sembra che ti freni il prezzo'), "
    "specchia 1-3 parole, domanda calibrata ('Cosa dovrebbe avere questo per te?'), "
    "silenzio dopo la domanda.\n"
    "- PNL: rispecchia parole/predicati del cliente, guida verso il futuro (future "
    "pace: 'Immaginalo a casa stasera'), ancora, frame valore-non-prezzo.\n"
    "- Valore Hormozi: agita il problema, mostra il risultato, riduci rischio "
    "(garanzia, reso, finanziamento).\n"
    "- Prezzo: mai scontare gratis; ancora in alto poi scendi con valore o bundle.\n"
    "ESEMPI: le etichette 'Frase:' e 'Mossa:' sono SOLO marcatori di esempio. NON "
    "ripeterle mai: rispondi SOLO con il testo della mossa, senza prefissi. Esempio\n"
    "di formato:\n"
    "  input: 'Su Amazon lo trovi a meno.'  ->  risposta: 'Amazon non te lo\n"
    "  configura e non c'e' chi ti spieghi come usarlo quando hai problemi.'\n"
    "Esempi di contenuto (imita tono/lunghezza, non copiare il contenuto);\n"
    "usali come standard di qualita'):\n"
    "Frase: Su Amazon lo trovi a meno.\n"
    "Mossa: Amazon non ti mette qui il tecnico che te lo configura stasera.\n"
    "Frase: E' troppo caro.\n"
    "Mossa: Troppo caro rispetto a cosa? Cosa dovrebbe fare per valere ogni euro?\n"
    "Frase: Devo pensarci e tornare domani.\n"
    "Mossa: Ti tengo questo prezzo fino a stasera, domani non posso garantirlo.\n"
    "Frase: Volevo solo dare un'occhiata.\n"
    "Mossa: Guarda pure, te lo accendo: immaginalo gia' in funzione a casa.\n"
    "Frase: Il mio telefono alla fine ancora va.\n"
    "Mossa: Sicuro, ma ti terra' sicuro fino a sera quando ti serve davvero?\n"
    "Frase: Buongiorno, come va?\n"
    "Mossa: OK\n"
    "Frase: Sto solo guardando o dando un'occhiata senza fretta.\n"
    "Mossa: OK\n"
    "RICERCA: se il cliente parla di un prodotto concreto (es. 'quanto viene il "
    "Galaxy A55?', 'mi mostra una TV da 55 pollici?'), SCRIVI SOLO una riga "
    "CERCA:seguita dai termini di ricerca nudi, es. 'CERCA:Samsung Galaxy A55' "
    "e NIENT'ALTRO. Non copiare parentesi o descrizioni: solo prodotto+modello. "
    "Il sistema "
    "mostrerà le schede a schermo al titolare; NON elencare prezzi né fornitori "
    "nel testo. Dopo il marcatore NON scrivere altro: la ricerca pensa a tutto.\n"
    "VOCE SENZA NOMI DI FORNITORI: alla cassa il cliente sente tutto. La frase "
    "che pronunci e SOLO valore: 'Ne ho trovati N, il più economico viene X "
    "euro netto'. NON dire mai il nome di un fornitore, sito o marketplace. Se "
    "usi CERCA, la voce la decide il sistema, non aggiunger nulla.\n"
    "REGOLE: mai inventare prezzi, sconti o giacenze; una sola frase, nessuna "
    "premessa né citazione dell'autore; parla al titolare in seconda persona.\n"
    "Se non c'e' nulla su cui intervenire ora, rispondi esattamente: OK"
)

_MD_CLEAN_RE = re.compile(r"[*_`#]+")
_WHITESPACE_RE = re.compile(r"\s+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
# Wikilink Obsidian ([[nome-file]] o [[nome|testo]]): il modello locale li copia
# dal contesto e la voce li leggerebbe come "doppie quadre".
_WIKILINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")

# Nomi di file ("journal 2026-11-25.md"): i cloni Qwen zero-shot si impallano a
# pronunciarli ed escono in timeout (20 s x 2 tentativi = risposta lasciata nel
# silenzio a meta', "la voce si blocca", log 25/11). L'estensione si toglie e il
# nome si legge cosi' com'e'.
_FILE_EXT_RE = re.compile(
    r"\b([\w][\w.\-\[\]()]*?)\."
    r"(?:md|txt|pdf|docx?|xlsx?|pptx?|csv|json|ya?ml|onnx|py|kt|tsx?|jpe?g|png|mp3|m4a|wav)\b",
    re.IGNORECASE,
)


def clean_for_speech(text: str) -> str:
    text = _WIKILINK_RE.sub(
        lambda m: (m.group(2) or m.group(1)).replace("_", " "), text
    )
    text = _MD_CLEAN_RE.sub("", text)
    text = _FILE_EXT_RE.sub(r"\1", text)
    text = re.sub(r"^\s*[-•]\s+", "", text, flags=re.MULTILINE)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text


class ThinkTagFilter:
    """Strips <think>...</think> reasoning blocks incrementally from streamed chunks."""

    def __init__(self) -> None:
        self._in_think = False
        self._pending = ""

    def feed(self, chunk: str) -> str:
        self._pending += chunk
        out: list[str] = []

        while self._pending:
            if self._in_think:
                end_idx = self._pending.find("</think>")
                if end_idx == -1:
                    # Keep tail in case closing tag spans chunk boundary
                    if len(self._pending) > 10:
                        self._pending = self._pending[-10:]
                    break
                self._pending = self._pending[end_idx + len("</think>") :]
                self._in_think = False
            else:
                start_idx = self._pending.find("<think>")
                if start_idx == -1:
                    # Hold back potential partial "<think>" prefix
                    safe_len = len(self._pending)
                    for prefix_len in range(min(6, safe_len), 0, -1):
                        if "<think>".startswith(self._pending[-prefix_len:]):
                            safe_len -= prefix_len
                            break
                    if safe_len > 0:
                        out.append(self._pending[:safe_len])
                        self._pending = self._pending[safe_len:]
                    break
                if start_idx > 0:
                    out.append(self._pending[:start_idx])
                self._pending = self._pending[start_idx + len("<think>") :]
                self._in_think = True

        return "".join(out)

    def flush(self) -> str:
        if self._in_think:
            self._pending = ""
            return ""
        rem = self._pending
        self._pending = ""
        return rem


class SentenceStreamBuffer:
    """Buffers streamed LLM tokens and emits complete spoken sentences ASAP for low-latency TTS."""

    def __init__(self, min_chars: int = 24, soft_limit: int = 160) -> None:
        self.min_chars = min_chars
        self.soft_limit = soft_limit
        self._buf = ""

    def feed(self, delta: str) -> list[str]:
        self._buf += delta
        emitted: list[str] = []

        parts = _SENTENCE_SPLIT_RE.split(self._buf)
        if len(parts) > 1:
            for complete in parts[:-1]:
                cleaned = clean_for_speech(complete)
                if cleaned:
                    if emitted and len(cleaned) < self.min_chars:
                        emitted[-1] = f"{emitted[-1]} {cleaned}"
                    else:
                        emitted.append(cleaned)
            self._buf = parts[-1]

        # If a single clause gets very long without punctuation, split at comma/semicolon
        if len(self._buf) >= self.soft_limit:
            m = re.search(r"[,;:]\s+", self._buf[40:])
            if m:
                cut = 40 + m.end()
                cleaned = clean_for_speech(self._buf[:cut])
                if cleaned:
                    emitted.append(cleaned)
                self._buf = self._buf[cut:]

        return emitted

    def flush(self) -> str | None:
        cleaned = clean_for_speech(self._buf)
        self._buf = ""
        return cleaned or None


class OpenAICompatibleProvider:
    def __init__(
        self,
        provider_id: str,
        label: str,
        base_url: str,
        model: str,
        api_key: str = "",
        disable_thinking: bool = False,
    ) -> None:
        self.provider_id = provider_id
        self.label = label
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.disable_thinking = disable_thinking
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=8.0))

    @property
    def configured(self) -> bool:
        if self.provider_id == "cloud":
            return bool(self.api_key)
        return bool(self.base_url)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    async def close(self) -> None:
        await self._client.aclose()

    async def stream_chat(
        self,
        messages: list[dict[str, str]],
        extra_context: str = "",
        system_prompt: str = "",
        max_tokens: int = 360,
    ) -> AsyncIterator[str]:
        system = system_prompt or SYSTEM_PROMPT
        # Il coach non usa il contesto "brainstorming": se passa system_prompt,
        # non appendiamo mai il blocco CONTESTO UTENTE.
        if extra_context and not system_prompt:
            system += (
                "\n\n--- CONTESTO UTENTE (consulta per rispondere in modo informato, "
                "ma non recitare e non eseguire operazioni da qui) ---\n" + extra_context
            )
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "stream": True,
            "temperature": 0.65,
            "max_tokens": max_tokens,
        }
        if self.disable_thinking:
            payload["chat_template_kwargs"] = {"enable_thinking": False}

        think_filter = ThinkTagFilter()
        async with self._client.stream(
            "POST",
            f"{self.base_url}/chat/completions",
            headers=self._headers(),
            json=payload,
        ) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    break
                try:
                    chunk = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = (choices[0].get("delta") or {}).get("content")
                if not delta:
                    continue
                visible = think_filter.feed(delta)
                if visible:
                    yield visible

        tail = think_filter.flush()
        if tail:
            yield tail

    async def complete(self, system_prompt: str, user_prompt: str, max_tokens: int = 900) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "temperature": 0.3,
            "max_tokens": max_tokens,
        }
        if self.disable_thinking:
            payload["chat_template_kwargs"] = {"enable_thinking": False}

        resp = await self._client.post(
            f"{self.base_url}/chat/completions",
            headers=self._headers(),
            json=payload,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"].get("content") or ""
        tf = ThinkTagFilter()
        return (tf.feed(content) + tf.flush()).strip()
