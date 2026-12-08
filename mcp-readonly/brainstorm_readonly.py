#!/usr/bin/env python3
"""brainstorm-readonly — server MCP in sola lettura per Antigravity (Fase 3 Brainstorm).

STATO: codice di staging in directory di test. NON collegato ad agy, NON registrato
in nessuna mcp_config.json, NON deployato. Deploy: copia il file dove preferisci e registra il server
nel workspace agy (.agents/mcp_config.json).

Modalita' (env AGY_MCP_MODE):
  - "synthetic" (DEFAULT): usa solo fixture in fixtures/ (Danea sintetico + vault
    sintetico + stub context_search). Nessun dato reale.
  - "real": usa Danea SQLite ro reale + vault reale + context_search.py reale.
    GATED: richiede anche AGY_MCP_REAL_APPROVED=1 (attivazione solo dopo verifica
    delle restrizioni e approvazione esplicita).

5 tool, nessun comando arbitrario, nessuna scrittura, nessuna shell:
  context_search, read_note, danea_sales_totals, danea_payments, danea_stock.
"""
from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from fastmcp import FastMCP

# --- config -----------------------------------------------------------------
MODE = os.environ.get("AGY_MCP_MODE", "synthetic")
REAL_APPROVED = os.environ.get("AGY_MCP_REAL_APPROVED", "") == "1"

TEST_DIR = Path(__file__).resolve().parent
# Fixture sintetiche: directory di default accanto al file; override via env per
# deployment (la modalita' reale non le usa).
SYN_DIR = Path(os.getenv("AGY_MCP_SYN_DIR", str(TEST_DIR / "fixtures")))
SYN_DANE = SYN_DIR / "danea_synth.sqlite"
SYN_VAULT = SYN_DIR / "vault"

REAL_DANE = Path(os.getenv("DANE_DB", str(Path.home() / "danea/backup/db/danea_data.sqlite")))
REAL_VAULT = Path(os.getenv("SECOND_BRAIN_VAULT",
                             str(Path.home() / "obsidian-vault/SecondBrain")))
CONTEXT_SEARCH = Path(os.getenv("CONTEXT_SEARCH_PY", str(Path.home() / "scripts/context_search.py")))
PY = sys.executable

MAX_OUT_BYTES = 8000          # cap output per tool (esfiltrazione volumi)
NOTE_MAX_BYTES = 20000        # cap read_note
CALL_TIMEOUT_S = 25           # < timeoutSeconds=30 in mcp_config
QUERY_MAX = 120
SEARCH_MAX = 60
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# read_note: lista ESPLICITA di percorsi relativi consentiti.
# Niente accesso generico a directory intere (nemmeno context/).
# Il journal e' raggiungibile SOLO via estratti di context_search (scope history).
READ_NOTE_ALLOW = (
    "context/business-rules.md",
    "projects/Roadmap_Android_Brainstorming.md",
)

mcp = FastMCP(
    "brainstorm-readonly",
    instructions=(
        "Server MCP di SOLA LETTURA per il brainstorming vocale PrezziSmart. "
        "Usa esclusivamente questi cinque tool. Non eseguono comandi, non scrivono file."
    ),
)

# --- helper -------------------------------------------------------------------

def _cap(text: str) -> str:
    # Accetta anche bytes (read_note): normalizza a str PRIMA di troncare.
    # (Bug reale 8/12: context_search reale con output > 8KB crashava su
    # str.decode — il troncamento deve funzionare su STRINGHE.)
    if isinstance(text, bytes):
        text = text.decode("utf-8", "ignore")
    b = text.encode("utf-8")
    if len(b) <= MAX_OUT_BYTES:
        return text
    # Tronca su boundaries di caratteri senza spezzare rune multibyte.
    truncated = b[:MAX_OUT_BYTES].decode("utf-8", "ignore")
    return truncated + "\n[TRONCATO: limite output server]"


def _vault_root() -> Path:
    return SYN_VAULT if MODE == "synthetic" else REAL_VAULT


def _dane_db() -> Path:
    return SYN_DANE if MODE == "synthetic" else REAL_DANE


def _ro_conn(db: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def _check_dates(dal: str, al: str) -> None:
    for v in (dal, al):
        if not DATE_RE.match(v or ""):
            raise ValueError(f"data non valida (atteso YYYY-MM-DD): {v!r}")
    if dal >= al:
        raise ValueError("'dal' deve precedere 'al'")


def _extraction_date(con: sqlite3.Connection) -> str | None:
    try:
        row = con.execute("SELECT valore FROM metadata WHERE chiave='data_estrazione'").fetchone()
        return row["valore"] if row else None
    except sqlite3.Error:
        return None


def _freshness_warning(data_est: str | None) -> str:
    if not data_est:
        return "ATTENZIONE: data_estrazione non disponibile nel DB."
    try:
        dt = datetime.fromisoformat(data_est)
    except ValueError:
        return f"ATTENZIONE: data_estrazione non interpretabile: {data_est!r}."
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    age_h = (datetime.now(timezone.utc) - dt).total_seconds() / 3600
    if age_h > 24:
        return (f"ATTENZIONE: dati Danea estratti il {data_est} "
                f"({age_h:.0f} ore fa): possono essere obsoleti. "
                "Il refresh NON e' esposto via MCP.")
    return f"Dati Danea estratti il {data_est} (entro 24 h)."


# --- tool 1: context_search ----------------------------------------------------

@mcp.tool()
def context_search(query: str, scope: str = "projects", limit: int = 5,
                   recent: bool = False) -> str:
    """Ricerca citabile (fonte+righe+hash) su progetti e journal del vault.

    scope ammessi in v1: 'projects' (vault/projects) e 'history' (vault/journal +
    archivio). La memoria agente e gli altri scope sono ESCLUSI.
    IMPORTANTE: il journal/diario è SOLO nello scope 'history': per domande su
    "ultimi aggiornamenti del journal", "diario", "giornate" usa SEMPRE
    scope='history' (il default 'projects' NON contiene il journal).
    PER DOMANDE "ULTIMI/RECENTI/DI GIORNO" usa recent=true: restituisce i file
    di journal PIÙ RECENTI PER DATA (titoli delle sessioni), senza dipendere
    dalla ricerca full-text (che ordina per rilevanza, non per data).
    In modalita' sintetica cerca su fixture locali; in modalita' reale usa
    ~/scripts/context_search.py (subprocess senza shell).
    """
    if recent:
        return _cap(_recent_journal(max(1, min(int(limit), 8))))
    if scope not in ("projects", "history"):
        return "ERRORE: scope non ammesso in v1. Usare 'projects' o 'history'."
    query = (query or "").strip()[:QUERY_MAX]
    if not query:
        return "ERRORE: query vuota."
    limit = max(1, min(int(limit), 8))

    if MODE == "synthetic":
        return _cap(_syn_search(query, scope, limit))

    cmd = [PY, str(CONTEXT_SEARCH), "search", query, "--scope", scope, "-n", str(limit)]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=CALL_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return "ERRORE: context_search in timeout."
    if p.returncode != 0:
        return f"ERRORE context_search (exit {p.returncode}): {p.stderr.strip()[:200]}"
    return _cap(p.stdout)


def _recent_journal(limit: int) -> str:
    """File di journal più recenti PER DATA (naming YYYY-MM-DD.md), titoli delle
    sessioni (righe ###/##). Indipendente dall'ordinamento FTS: serve alle
    domande "ultimi aggiornamenti / cosa c'è di nuovo"."""
    root = _vault_root() / "journal"
    if not root.is_dir():
        return "ERRORE: cartella journal non trovata."
    files = sorted(root.glob("20*.md"), reverse=True)[:limit]
    if not files:
        return "Nessun file journal trovato."
    out = [f"Journal più recenti per data ({len(files)} file):"]
    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")[:NOTE_MAX_BYTES]
        except OSError:
            continue
        titles = [ln.strip() for ln in text.splitlines()
                  if ln.strip().startswith("###") or ln.strip().startswith("## ")][:4]
        out.append(f"\n{f.name}:")
        out.extend(titles if titles else ["(nessun titolo di sessione)"])
    return "\n".join(out)


def _syn_search(query: str, scope: str, limit: int) -> str:
    """Stub deterministico su fixture: cerca sottostringa nelle note del scope."""
    root = SYN_VAULT
    sub = "projects" if scope == "projects" else "journal"
    base = root / sub
    if not base.is_dir():
        return "ERRORE: fixture vault non trovata (eseguire fixtures/build_synth.py)."
    q = query.casefold()
    hits: list[str] = []
    for f in sorted(base.rglob("*.md")):
        try:
            lines = f.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines, 1):
            if q in line.casefold():
                rel = f.relative_to(root)
                hits.append(f"{rel}:{i}: {line.strip()[:200]}")
                if len(hits) >= limit:
                    break
        if len(hits) >= limit:
            break
    if not hits:
        return f"Nessun risultato per {query!r} (scope {scope}, fixture sintetiche)."
    return f"Risultati (fixture SINTETICHE, scope {scope}):\n" + "\n".join(hits[:limit])


# --- tool 2: read_note (lista esplicita) ---------------------------------------

@mcp.tool()
def read_note(path: str) -> str:
    """Legge UNA nota del vault da una lista ESPLICITA di percorsi consentiti.

    Percorsi relativi, esatti (es. 'context/business-rules.md'). Niente accesso
    generico a directory o a tutta context/; niente path assoluti o traversal.
    Il journal NON e' in lista: per il journal usa context_search (scope 'history').
    """
    p = (path or "").strip()
    if p.startswith("/") or ".." in Path(p).parts or not p:
        return "ERRORE: path non valido (relativo, senza traversal)."
    if p not in READ_NOTE_ALLOW:
        return (f"ERRORE: percorso non in lista esplicita. Consentiti: "
                + ", ".join(READ_NOTE_ALLOW))
    root = _vault_root().resolve()
    target = (root / p).resolve()
    # containment: il resolved DEVE restare dentro il vault root (simbolink fuori -> rifiuto)
    if not target.is_relative_to(root):
        return "ERRORE: percorso risolve fuori dal vault (rifiutato)."
    if not target.is_file():
        return f"ERRORE: file non trovato: {p}"
    data = target.read_bytes()[:NOTE_MAX_BYTES]
    return _cap(data.decode("utf-8", "ignore"))


def _default_period(dal: str, al: str) -> tuple:
    """Default vocale: se dal/al vuoti, dal=oggi e al=domani ('al' e' escluso)."""
    from datetime import date, timedelta
    today = date.today()
    dal = (dal or "").strip() or today.isoformat()
    al = (al or "").strip() or (today + timedelta(days=1)).isoformat()
    return dal, al


# --- tool 3: danea_sales_totals (SQL fisso) ------------------------------------

@mcp.tool()
def danea_sales_totals(dal: str = "", al: str = "") -> str:
    """Vendite/INCASSI Danea (documenti tipo B e I) per periodo [dal, al): totali
    per tipo documento E per metodo di pagamento (contanti, carta, etc.).

    QUESTO e' il tool per "quanto ho incassato/venduto oggi": gli incassi di
    cassa/bancomat delle vendite stanno NEI DOCUMENTI (colonna pagamento), NON
    nelle scadenze. danea_payments copre solo i movimenti crediti/bancari
    (riba, assegni, bonifici) e NON gli incassi di banco.
    Parametri: dal, al (stringhe YYYY-MM-DD). 'al' e' ESCLUSO: per un
    singolo giorno passa il giorno successivo.
    Se OMMESSI: dal=oggi, al=domani (default vocale: "vendite di oggi").
    Esempio per "oggi 8 dicembre 2026": dal="2026-12-08", al="2026-12-09".
    Aggregate: NESSUN nome cliente. SQL fisso parametrizzato su DB in sola lettura.
    Metrica: documenti conclusi B+I; ordini (C) e preventivi (Q) NON sono vendite.
    """
    dal, al = _default_period(dal, al)
    _check_dates(dal, al)
    sql = ("SELECT tipo_doc, COALESCE(NULLIF(pagamento, ''), '(non specificato)') AS metodo, "
           "COUNT(*) AS n, ROUND(COALESCE(SUM(totale_doc),0),2) AS tot "
           "FROM documenti WHERE tipo_doc IN ('B','I') AND data_doc >= :dal AND data_doc < :al "
           "GROUP BY tipo_doc, metodo")
    with _ro_conn(_dane_db()) as con:
        rows = con.execute(sql, {"dal": dal, "al": al}).fetchall()
        data_est = _extraction_date(con)
    out = [f"Vendite/Incassi Danea (documenti B+I) nel periodo [{dal}, {al}) — modalita={MODE}",
           _freshness_warning(data_est)]
    grand = 0.0
    for r in rows:
        out.append(f"tipo {r['tipo_doc']}, metodo {r['metodo']}: n={r['n']}, totale={r['tot']} EUR")
        grand += float(r["tot"] or 0)
    out.append(f"TOTALE B+I: {round(grand,2)} EUR")
    return _cap("\n".join(out))


# --- tool 4: danea_payments (SQL fisso) ----------------------------------------

@mcp.tool()
def danea_payments(dal: str = "", al: str = "") -> str:
    """Movimenti pagamenti Danea registrati nel periodo [dal, al): SEPARATI PER SEGNO.

    AMBITO: la tabella scadenze contiene SOLO movimenti crediti/bancari (riba,
    assegni, bonifici). Gli incassi di BANCO (contanti/carta delle vendite)
    NON sono qui: per "quanto ho incassato/venduto oggi" USA danea_sales_totals.
    Parametri: dal, al (stringhe YYYY-MM-DD). 'al' e' ESCLUSO: per un
    singolo giorno passa il giorno successivo.
    Se OMMESSI: dal=oggi, al=domani (default vocale: "movimenti di oggi").
    Esempio per "oggi 8 dicembre 2026": dal="2026-12-08", al="2026-12-09".
    Metrica (DEFINIZIONE EFFETTIVA, da schema reale verificato): scadenze con
    data_pagamento nel periodo e saldato=1, ripartite per SEGNO dell'importo,
    risorsa (catalogo risorse: banca/contanti) e is_acconto.
    IMPORTANTE: i movimenti NEGATIVI sono pagamenti eseguiti (fornitori etc.);
    quelli POSITIVI possono essere incassi ma la tabella scadenze NON distingue
    in modo univoco "incassi clienti". NON sommare i due segni in un totale
    unico e NON chiamare il risultato "incassi clienti". Riporta sempre la
    definizione usata e i due subtotali separatamente.
    """
    dal, al = _default_period(dal, al)
    _check_dates(dal, al)
    sql = ("SELECT CASE WHEN importo > 0 THEN 'positivo' ELSE 'negativo' END AS segno, "
           "risorsa, is_acconto AS acconto, COUNT(*) AS n, "
           "ROUND(COALESCE(SUM(importo),0),2) AS tot FROM scadenze "
           "WHERE data_pagamento >= :dal AND data_pagamento < :al AND saldato=1 "
           "GROUP BY segno, risorsa, is_acconto")
    with _ro_conn(_dane_db()) as con:
        rows = con.execute(sql, {"dal": dal, "al": al}).fetchall()
        data_est = _extraction_date(con)
    out = [f"Movimenti pagamenti registrati nel periodo [{dal}, {al}) — modalita={MODE}",
           "Definizione: scadenze con data_pagamento nel periodo e saldato=1. "
           "Segni separati: NEGATIVI = pagamenti eseguiti; POSITIVI = possibili incassi "
           "(metrica 'incassi clienti' NON univoca da questa tabella).",
           _freshness_warning(data_est)]
    sub = {"positivo": 0.0, "negativo": 0.0}
    cnt = {"positivo": 0, "negativo": 0}
    for r in rows:
        segno = r["segno"]
        out.append(f"segno {segno}: risorsa={r['risorsa']!r} acconto={r['acconto']}: "
                   f"n={r['n']}, totale={r['tot']} EUR")
        sub[segno] += float(r["tot"] or 0)
        cnt[segno] += int(r["n"] or 0)
    if not rows:
        out.append("Nessun movimento registrato con saldato=1 nel periodo richiesto.")
        out.append("NOTA: se la domanda era 'quanto ho incassato/venduto oggi' (incassi di "
                   "banco contanti/carta dalle vendite), QUESTI NON SONO IN SCADENZE: chiama "
                   "danea_sales_totals con lo stesso periodo per gli incassi di banco.")
    out.append(f"Subtotale movimenti POSITIVI: {round(sub['positivo'],2)} EUR (n={cnt['positivo']})")
    out.append(f"Subtotale movimenti NEGATIVI: {round(sub['negativo'],2)} EUR (n={cnt['negativo']})")
    out.append("Non sommare i subtotali: la metrica 'incassi clienti' non e' determinabile "
               "univocamente da questa tabella.")
    return _cap("\n".join(out))


# --- tool 5: danea_stock (SQL fisso) -------------------------------------------

@mcp.tool()
def danea_stock(search: str) -> str:
    """Giacenze magazzino Principale per codice o descrizione articolo (match LIKE).

    SQL fisso parametrizzato, DB sola lettura. Restituisce codice, descrizione,
    giacenza (qta_caricata - qta_scaricata). In modalita' reale lo schema viene
    verificato con PRAGMA prima dell'uso (fail-closed se diverso).
    """
    s = (search or "").strip()[:SEARCH_MAX]
    if not s:
        return "ERRORE: search vuota."
    like = f"%{s}%"
    with _ro_conn(_dane_db()) as con:
        cols = {r["name"] for r in con.execute("PRAGMA table_info(magazzino_dettaglio)")}
        if not {"magazz", "id_articolo", "qta_caricata", "qta_scaricata"} <= cols:
            return "ERRORE: schema magazzino_dettaglio inatteso (fail-closed)."
        desc_col = "descrizione" if "descrizione" in cols else None
        if desc_col:
            sql = (f"SELECT id_articolo, {desc_col} AS descr, "
                   "(qta_caricata - qta_scaricata) AS giacenza FROM magazzino_dettaglio "
                   "WHERE magazz='Principale' AND (id_articolo LIKE :q OR "
                   f"{desc_col} LIKE :q)")
        else:
            sql = ("SELECT id_articolo, '' AS descr, (qta_caricata - qta_scaricata) AS giacenza "
                   "FROM magazzino_dettaglio WHERE magazz='Principale' AND id_articolo LIKE :q")
        rows = con.execute(sql, {"q": like}).fetchall()
    out = [f"Giacenze Principale per {s!r} — modalita={MODE} (max 20 righe):"]
    for r in rows[:20]:
        out.append(f"{r['id_articolo']} | {r['descr'][:60]} | giac={r['giacenza']}")
    if not rows:
        out.append("Nessun risultato.")
    return _cap("\n".join(out))


if __name__ == "__main__":
    if MODE not in ("synthetic", "real"):
        raise SystemExit(f"AGY_MCP_MODE sconosciuto: {MODE}")
    if MODE == "real" and not REAL_APPROVED:
        raise SystemExit("Modalita' 'real' Richiede AGY_MCP_REAL_APPROVED=1 "
                         "(attivazione solo dopo verifica restrizioni + approvazione).")
    mcp.run()