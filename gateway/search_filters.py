"""Passo 9 — filtri vocali per la ricerca prodotti.

Estrazione di filtri strutturati (marca include/escludi, capenza, fascia) da una
richiesta vocale del cliente, e applicazione a valle sui risultati
(l'aggregatore :8767 non ha filtri strutturati: marca/capenza sono nel testo).

L'ordinamento resta SEMPRE per prezzo netto crescente (i filtri NON cambiano
l'ordine: filtrano, non riordinano per classe).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

log = logging.getLogger("brainstorm.search_filters")

# Etrae capenza in coperti ("120 coperti", "10 coperto").
_CAPCUP_RE = re.compile(r"\b(\d{1,3})\s*(?:coperti|coperto)\b", re.IGNORECASE)
# Etrae capenza in litri ("12 L", "445 L", "505L").
_CAPL_RE = re.compile(r"\b(\d{1,3})\s*L\b", re.IGNORECASE)
# Classe energetica ("Classe Energetica C", "Classe E").
_ENERGY_CLASS_RE = re.compile(r"classe\s+(?:energetica\s+)?([A-Z+]+)", re.IGNORECASE)


@dataclass
class SearchFilters:
    """Filtri estratti da una richiesta vocale.

    - include_brands: marche che il cliente VUOLE (il prodotto deve contenerne una).
    - exclude_brands: marche escluse (UNION: basta che una sia presente per escludere).
    - min_capacity_cups: capenza minima richiesta in coperti.
    - tier: fascia di qualità ("migliori"/"premium"/"gamma alta"). Non modifica
      l'ordinamento (resta prezzo crescente).
    - extra_terms: termini aggiuntivi da accodare al query per l'aggregatore.
    """

    include_brands: list[str] = field(default_factory=list)
    exclude_brands: list[str] = field(default_factory=list)
    min_capacity_cups: int | None = None
    tier: str | None = None
    extra_terms: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return (
            not self.include_brands
            and not self.exclude_brands
            and self.min_capacity_cups is None
            and self.tier is None
            and not self.extra_terms
        )


DEFAULT_FILTERS = SearchFilters()


def parse_capacity(text: str) -> int | None:
    """Etrae il numero di coperti di un testo (primo match). None se assente."""
    m = _CAPCUP_RE.search(text)
    if m:
        return int(m.group(1))
    return None


def parse_energy(text: str) -> str:
    m = _ENERGY_CLASS_RE.search(text)
    return m.group(1).upper() if m else ""


def _brand_text(item: dict) -> str:
    brand = (item.get("brand") or "").lower()
    title = (item.get("title") or "").lower()
    desc = (item.get("description") or "").lower()
    return f"{brand} {title} {desc}"


def matches_filters(item: dict, filters: SearchFilters) -> bool:
    """Vero se l'articolo grezzo rispetta i filtri (applica include/escludi/capenza)."""
    if filters.is_empty:
        return True
    text = _brand_text(item)

    # Esclusioni marca: basta che una marca esclusa sia presente.
    for b in filters.exclude_brands:
        if b.strip().lower() and b.lower() in text:
            return False

    # Inclusions marca: se richieste, il prodotto deve contenerne almeno una.
    if filters.include_brands:
        if not any(b.strip().lower() and b.lower() in text for b in filters.include_brands):
            return False

    # Capenza minima (coperti).
    if filters.min_capacity_cups is not None:
        cap = parse_capacity(f"{item.get('title')} {item.get('description')}")
        if cap is None or cap < filters.min_capacity_cups:
            return False

    return True


def build_query_text(base_query: str, filters: SearchFilters) -> str:
    """Ricostruisce il query testo per l'aggregatore aggiungendo i termini dei filtri.

    L'aggregatore non ha filtri strutturati: accodare "120 coperti" o la marca
    inclusa migliora il matching nel testo libero. Le inclusioni/capenza vanno nel
    query; le esclusioni si applicano a valle (non si possono dire all'aggregatore).
    """
    parts = [base_query.strip()]
    parts.extend(b.strip() for b in filters.include_brands if b.strip())
    parts.extend(t.strip() for t in filters.extra_terms if t.strip())
    # Non duplicare la capenza se il query base già la contiene ("120 coperti…").
    if filters.min_capacity_cups and "coperti" not in base_query.lower():
        parts.append(f"{filters.min_capacity_cups} coperti")
    if filters.tier and filters.tier.lower() not in base_query.lower():
        parts.append(filters.tier)
    return " ".join(p for p in parts if p.strip())


# ---------------------------------------------------------------------------
# Pulizia query (parlato -> termini di ricerca)
# ---------------------------------------------------------------------------

# Parole di troppo tipiche del parlato italiano: non aiutano l'aggregatore e
# possono distrarlo. Si rimuovono MAI numeri, marche o il nome del prodotto.
# Un tempo qui sopra esisteva una PRIMA definizione _FILLER_WORDS, poi muta-
# mente sovrascritta da quella sotto: rimossa, le sue parole singole sono ora
# fuse qui (finding #17.4).

# Frasi lead-in da stroncare all'inizio (es. "in questo momento ho bisogno di...").
# ATTO: prima finiva con .*?$ e cancellava INTERA la frase se iniziava con una
# lead-in ("oggi hai il Samsung?" -> query vuota): qui si toglie solo il prefisso.
_LEADIN_RE = re.compile(
    r"^(?:in\ questo\ momento|in\ questo\ periodo|ora|oggi|questo\ mese|questa\ settimana|in\ negozio|da\ te|da\ noi)\b[\s,]*",
    re.IGNORECASE,
)

# Frasi filler multi-parola (liste di token). Ordinate: controllate nello loop.
_PHRASES = [
    t.split()
    for t in [
        "per favore", "per cortesia", "per piacere",
        "mi serve", "mi servirebbe", "ho bisogno", "hai bisogno",
        "vorrei sapere", "sapere se", "quanto costa", "quanto viene", "quanto vale",
        "mi piacerebbe", "vorrei",
    ]
]

# Parole di troppo singole tipiche del parlato italiano.
_FILLER_WORDS = {
    # lead-in verbali
    "cercami", "cerca", "cerco", "cercare", "ricerca", "voglio", "dammi", "dai",
    "fammi", "fai", "trovami", "damme", "desidero", "serve", "vuoi", "vuole",
    # connettivi/filler
    "cioè", "beh", "ok", "innanzitutto", "quindi", "allora", "tipo", "mica",
    "magari", "addirittura", "insomma", "quando",
    # articoli/pronomi/quantificatori che non portano senso
    "un", "una", "uno", "dei", "degli", "delle", "lo", "la", "le", "il", "gli",
    "ci", "ne", "mi", "ti", "si", "che", "più", "tutti", "tutta", "tutte",
    "qualche", "alcuni", "alcune", "questo", "questa", "questi", "queste",
    "quello", "quella", "quelli", "quelle", "mio", "mia", "tuo", "tua",
    "i", "ed", "ma", "per", "di", "solo", "della", "del", "delle", "in",
    # dalla vecchia lista sovrascritta (finding #17.4)
    "grazie", "bisogno", "piacerebbe", "sapere", "vorrei",
}


def clean_query(text: str) -> str:
    """Converte una richiesta vocale (parlato) in termini di ricerca puliti.

    Rimove lead-in, frasi-filler e parole-di-troppo, ma PRESERVA numeri, marche e
    nome del prodotto. Idempotente su un query già pulito.
    """
    if not text:
        return ""
    s = _LEADIN_RE.sub("", text)
    # À-ÿ copre anche ù/è/é/ì/ò: il vecchio range à-ò tagliava "più" -> "pi".
    tokens = re.findall(r"[A-Za-zÀ-ÿ']+|\d+", s)
    low = [t.lower() for t in tokens]
    out: list[str] = []
    i = 0
    n = len(low)
    while i < n:
        skipped = False
        for phrase_tokens in _PHRASES:
            if low[i : i + len(phrase_tokens)] == phrase_tokens:
                i += len(phrase_tokens)
                skipped = True
                break
        if skipped:
            continue
        if low[i] in _FILLER_WORDS:
            i += 1
            continue
        out.append(tokens[i])
        i += 1
    return " ".join(out)


# ---------------------------------------------------------------------------
# Estrazione LLM
# ---------------------------------------------------------------------------

EXTRACTION_SYSTEM = """Sei un estrattore di filtri per ricerca prodotti in un negozio.
Data la richiesta vocale di un cliente, estrai filtri strutturati.
Rispondi SOLO con JSON valido, senza testo attorno, senza backtick.

Campi:
- query: il termine prodotto principale in ITALIANO, breve (1-4 parole), pulito da ogni parola di troppo, tipo "lavastoviglio", "smartphone", "lavastoviglio 120 coperti". NIENTE frasi, NIENTE "cercami"/"voglio"/"per favore". Estrai nome prodotto + eventuale capenza/marca già nella frase.
- include_brands: marche che il cliente VUOLE (es. "solo Samsung" → ["Samsung"]). Array vuoto se non specificato.
- exclude_brands: marche che il cliente NON vuole (es. "non Xiaomi", "niente LG"). Array vuoto se non specificato.
- min_capacity_cups: capenza minima in coperti (es. "almeno 120 coperti" → 120). Null se non specificato.
- tier: fascia di qualità richiesta ("migliori", "premium", "gamma alta", "top di gamma"). Null se non specificato.
Rispondi solo col JSON."""


def _extract_json_obj(text: str) -> dict | None:
    """Parse JSON da una risposta LLM anche se sporca (testo attorno / 'Suggerimento:')."""
    if not text:
        return None
    s = text.strip()
    try:
        data = json.loads(s)
        return data if isinstance(data, dict) else None
    except Exception:
        pass
    start, end = s.find("{"), s.rfind("}")
    if start != -1 and end > start:
        try:
            data = json.loads(s[start : end + 1])
            return data if isinstance(data, dict) else None
        except Exception:
            return None
    return None


def _as_str_list(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str) and value.strip():
        # "Samsung, LG" → ["Samsung", "LG"]. ATTENZIONE: prima lo split era su
        # [,;e|] spezzando anche la LETTERA e ("Miele" -> "Mi","l"): ora la e
        # conta solo come parola separata ("Samsung e LG").
        return [p.strip() for p in re.split(r"[,;|]|\be\b", value) if p.strip()]
    return []


def _normalize(raw: dict) -> SearchFilters:
    include = _as_str_list(raw.get("include_brands")) or _as_str_list(raw.get("include"))
    exclude = _as_str_list(raw.get("exclude_brands")) or _as_str_list(raw.get("exclude"))
    try:
        cap = raw.get("min_capacity_cups")
        cap = int(cap) if cap is not None else None
    except (TypeError, ValueError):
        cap = None
    tier = raw.get("tier")
    tier = tier.strip() if isinstance(tier, str) and tier.strip() else None
    extra = _as_str_list(raw.get("extra_terms")) or _as_str_list(raw.get("extra"))
    return SearchFilters(
        include_brands=[b.capitalize() for b in include],
        exclude_brands=[b.capitalize() for b in exclude],
        min_capacity_cups=cap,
        tier=tier,
        extra_terms=extra,
    )


async def extract_search_filters(
    text: str,
    complete,
    max_tokens: int = 120,
) -> tuple[str, SearchFilters]:
    """Etrae (query_refinata, filtri) da una richiesta vocale tramite LLM.

    `complete` è una coroutine `complete(system_prompt, user_prompt, max_tokens) -> str`
    (es. [Provider.complete](providers.py)). In caso di fallimento dell'estrazione,
    si ritorna il testo originale e filtri vuoti: la ricerca funziona comunque.
    """
    fallback = (text.strip(), DEFAULT_FILTERS)
    try:
        resp = await complete(EXTRACTION_SYSTEM, text, max_tokens=max_tokens)
    except Exception:
        log.warning("estrazione filtri fallita, uso testo originale")
        return clean_query(text), DEFAULT_FILTERS
    raw = _extract_json_obj(resp)
    if raw is None:
        return clean_query(text), DEFAULT_FILTERS
    refined = (raw.get("query") or "").strip() or text
    return clean_query(refined), _normalize(raw)
