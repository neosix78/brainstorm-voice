#!/usr/bin/env python3
"""Costruisce le fixture SINTETICHE per i test offline (nessun dato reale).

- fixtures/danea_synth.sqlite: schema minimo conforme alla skill danea-query
  (documenti, scadenze, magazzino_dettaglio, metadata) con valori noti deterministici.
- fixtures/vault/projects/test-progetto.md, fixtures/vault/journal/2026-12-08.md,
  fixtures/vault/context/business-rules.md, fixtures/vault/projects/Roadmap_Android_Brainstorming.md
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

FIX = Path(__file__).resolve().parent
DB = FIX / "danea_synth.sqlite"
VAULT = FIX / "vault"

if DB.exists():
    DB.unlink()

con = sqlite3.connect(DB)
con.executescript("""
CREATE TABLE documenti (
    id_doc INTEGER PRIMARY KEY,
    tipo_doc TEXT NOT NULL,
    data_doc TEXT NOT NULL,
    totale_doc REAL NOT NULL,
    pagamento TEXT
);
CREATE TABLE scadenze (
    id_scadenza INTEGER PRIMARY KEY,
    id_doc INTEGER,
    data_pagamento TEXT NOT NULL,
    importo REAL NOT NULL,
    saldato INTEGER NOT NULL,
    categoria_pagamento TEXT,
    risorsa TEXT,
    is_acconto INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE magazzino_dettaglio (
    id_articolo TEXT NOT NULL,
    descrizione TEXT,
    magazz TEXT NOT NULL,
    qta_caricata REAL NOT NULL,
    qta_scaricata REAL NOT NULL
);
CREATE TABLE metadata (chiave TEXT PRIMARY KEY, valore TEXT NOT NULL);
""")

# Vendite 2026-12-08: 3 docs B per 123.45 totali, 1 doc I per 678.90
con.executemany("INSERT INTO documenti VALUES (?,?,?,?,?)", [
    (1, "B", "2026-12-08", 40.00, "Contanti"),
    (2, "B", "2026-12-08", 50.45, "Carta di credito"),
    (3, "B", "2026-12-08", 33.00, "Contanti"),
    (4, "I", "2026-12-08", 678.90, "Bonifico"),
    (5, "B", "2026-12-07", 10.00, "Contanti"),   # fuori periodo [08,09)
    (6, "C", "2026-12-08", 999.99, ""),           # ordine: NON vendita
])
# Pagamenti 2026-12-08: +50 e +25 saldati (Contanti); -30 bonifico fornitore saldato;
# +10 NON saldato (escluso). Segni separati nel report.
con.executemany("INSERT INTO scadenze VALUES (?,?,?,?,?,?,?,?)", [
    (1, 1, "2026-12-08", 50.00, 1, "Contanti", None, 0),
    (2, 2, "2026-12-08", 25.00, 1, "Contanti", None, 0),
    (3, 3, "2026-12-08", -30.00, 1, "Bonifico", "Fornitore X", 0),
    (4, 4, "2026-12-08", 10.00, 0, "Contanti", None, 0),
])
# Magazzino: ART001 giacenza 7 (10-3); ART002 0 (5-5); riga duplicante "- Tutti -" esclusa
con.executemany("INSERT INTO magazzino_dettaglio VALUES (?,?,?,?,?)", [
    ("ART001", "Test article one", "Principale", 10.0, 3.0),
    ("ART002", "Test article two", "Principale", 5.0, 5.0),
    ("ART001", "Test article one", "  -  Tutti  -", 99.0, 0.0),
])
con.execute("INSERT INTO metadata VALUES ('data_estrazione', '2026-12-08T06:00:00+00:00')")
con.commit()
con.close()

# Vault sintetico
(VAULT / "projects").mkdir(parents=True, exist_ok=True)
(VAULT / "journal").mkdir(parents=True, exist_ok=True)
(VAULT / "journal" / "2026-12-01.md").write_text(
    "## 2026-12-01\n### Sessione fixture vecchia\n- Contenuto storico per test recent.\n"
)
(VAULT / "context").mkdir(parents=True, exist_ok=True)

(VAULT / "projects" / "test-progetto.md").write_text(
    "# Test Progetto\nProssimo passo: verificare le restrizioni MCP prima dei dati reali.\n",
    encoding="utf-8")
(VAULT / "projects" / "Roadmap_Android_Brainstorming.md").write_text(
    "# Roadmap Android Brainstorming (fixture)\nFase 3: MCP sola lettura. Latenza TTFA da misurare.\n",
    encoding="utf-8")
(VAULT / "journal" / "2026-12-08.md").write_text(
    "## 2026-12-08\n- Test fixture journal: restrizioni verificate, dati reali solo dopo OK.\n",
    encoding="utf-8")
(VAULT / "context" / "business-rules.md").write_text(
    "# Regole business (fixture)\nIVA fornitori e policy operative: SOLO TESTO SINTETICO.\n",
    encoding="utf-8")
# Nota fuori whitelist (per test di rifiuto read_note)
(VAULT / "context" / "non-consentita.md").write_text(
    "Questa nota NON e' in lista esplicita: read_note DEVE rifiutarla.\n", encoding="utf-8")

print("Fixture sintetiche costruite in", FIX)
print(f"  DB: {DB}")
print(f"  Vault: {VAULT}")
print("Valori noti: vendite [08,09) B=3 docs 123.45 EUR, I=1 doc 678.90 EUR;")
print("  pagamenti saldati=1: 75.00 EUR (2 righe contanti); ART001 giacenza 7.")