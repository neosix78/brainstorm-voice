"""Context retrieval for the voice gateway.

Inietta un contesto leggero nel prompt LLM cosicché il brainstorming vocale non
parli nel vuoto. Zero latenza in configurazione "base": si leggono i file reali
del SecondBrain (progetti attivi + indice journal) e si aggiunge un blocco di
regole di sicurezza hard-coded. Il retrieval profondo usa `context_search.py`
(solo se CONTEXT_MODE=base_plus_search, per turno).
"""
from __future__ import annotations

import asyncio
import glob
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

log = logging.getLogger("brainstorm.context")

VAULT = Path(os.getenv("SECOND_BRAIN_VAULT", str(Path.home() / "obsidian-vault")))
CONTEXT_SEARCH = os.getenv("CONTEXT_SEARCH", str(Path.home() / "scripts/context_search.py"))
JOURNAL_DIR = VAULT / "journal"
PROJECTS_DIR = VAULT / "projects"

SECURITY_NOTE = (
    "VINCOLI DI SICUREZZA (rigidi, non violare): non eseguire mai operazioni admin "
    "(niente Telegram/email/PEC, banca, spedizioni GLS, cron, credenziali); non scrivere "
    "a terzi. Puoi LEGGERE il vault per rispondere in modo informato. Puoi SCRIVERE "
    "(journal/progetti) SOLO su richiesta esplicita dell'utente E SOLO dopo avergli mostrato "
    "il testo proposto e ottenuto conferma."
)

_USER_NOTE = (
    "L'utente gestisce un'attività commerciale. Rispondi "
    "in italiano, breve e concreto, da partner of thinking per brainstorming vocale."
)


def _frontmatter(text: str) -> dict:
    out: dict = {}
    for line in text.splitlines():
        m = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if m:
            out[m.group(1).strip()] = m.group(2).strip().strip('"').strip("'")
    return out


# Status che ESCLUDONO il progetto dal contesto (lavoro finito o archiviato).
# La vecchia lista "amessi" (active/onhiatus/in corso) scartava quasi tutto: il
# vault usa status liberi (live, in-progress, working, idea, brainstorming...).
_CLOSED_STATUSES = {
    "done", "fatto", "eseguito-verificato", "archiviato", "archived",
    "backlog", "scartato", "abandoned", "chiuso",
}


def _summary_of(fm: dict, body: str, limit: int = 150) -> str:
    """Sintesi del progetto: campo summary del frontmatter, else prima riga di contenuto."""

    def _clip(text: str) -> str:
        text = re.sub(r"[*_`#]", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        return text[: limit - 1] + ("…" if len(text) >= limit else "")

    fm_summary = fm.get("summary", "")
    if len(fm_summary) >= 12:
        return _clip(fm_summary)

    lines = body.splitlines()
    start = 0
    if lines and lines[0].strip() == "---":
        for j in range(1, len(lines)):
            if lines[j].strip() == "---":
                start = j + 1
                break
    for raw in lines[start:]:
        line = raw.strip()
        if not line or line.startswith(("<!--", "![", "|", "> ", "#")):
            continue
        if line.startswith(">"):
            line = line.lstrip("> ").strip()
        if re.match(r"^[a-z0-9_-]+:\s", line):  # chiavi frontmatter perse
            continue
        if len(line) < 12:
            continue
        return _clip(line)
    return ""


def _active_projects(limit: int = 20) -> list[dict]:
    rows: list[dict] = []
    if not PROJECTS_DIR.is_dir():
        return rows
    files = sorted(glob.glob(str(PROJECTS_DIR / "*.md")), key=lambda p: Path(p).stat().st_mtime, reverse=True)
    for path in files:
        name = Path(path).name
        if name.startswith("_") or name.endswith(".bak") or ".bak-" in name:
            continue
        try:
            text = Path(path).read_text(encoding="utf-8")[:6000]
        except Exception:
            continue
        fm = _frontmatter(text)
        status = fm.get("status", "").lower()
        if status in _CLOSED_STATUSES:
            continue
        title = fm.get("title") or ""
        if not title:
            for raw in text.splitlines():
                s = raw.strip()
                if s.startswith("# "):
                    title = s[2:].strip()
                    break
        title = title or Path(path).stem
        rows.append({
            "title": title,
            "path": str(path),
            "status": status,
            "summary": _summary_of(fm, text),
        })
        if len(rows) >= limit:
            break
    return rows


def _journal_index(limit: int = 5) -> list[dict]:
    rows: list[dict] = []
    if not JOURNAL_DIR.is_dir():
        return rows
    files = sorted(glob.glob(str(JOURNAL_DIR / "*.md")), key=lambda p: Path(p).stat().st_mtime, reverse=True)
    for path in files[:limit]:
        title = Path(path).name
        try:
            for line in Path(path).read_text(encoding="utf-8").splitlines()[:8]:
                s = line.strip()
                if s.startswith("# "):
                    title = s[2:].strip()
                    break
        except Exception:
            pass
        rows.append({"date": Path(path).name, "title": title})
    return rows


def _journal_highlights(limit_files: int = 2, per_file: int = 4, chars: int = 110) -> list[str]:
    """Prime righe di contenuto dei journal piu' recenti: 'attualita' per il modello."""
    out: list[str] = []
    if not JOURNAL_DIR.is_dir():
        return out
    files = sorted(glob.glob(str(JOURNAL_DIR / "*.md")), key=lambda p: Path(p).stat().st_mtime, reverse=True)
    for path in files[:limit_files]:
        try:
            lines = Path(path).read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        picked: list[str] = []
        for raw in lines:
            s = raw.strip()
            if not s or s.startswith("#"):
                continue
            s = re.sub(r"^[-*]\s+", "", s)
            s = re.sub(r"[*_`]", "", s).strip()
            if len(s) < 8:
                continue
            picked.append(s[: chars - 1] + ("…" if len(s) >= chars else ""))
            if len(picked) >= per_file:
                break
        if picked:
            out.append(f"[{Path(path).stem}] " + " | ".join(picked))
    return out


def _context_search(query: str, scope: str, n: int, cap: int = 500) -> list[dict]:
    try:
        p = subprocess.run(
            [sys.executable, CONTEXT_SEARCH, "search", query, "--scope", scope, "-n", str(n)],
            capture_output=True, text=True, timeout=25,
        )
        if p.returncode != 0 or not p.stdout.strip():
            if p.returncode != 0:
                log.warning("context_search scope=%s rc=%s: %s", scope, p.returncode, p.stderr.strip()[:200])
            return []
        data = json.loads(p.stdout)
    except Exception as exc:
        log.warning("context_search scope=%s fallito: %s", scope, exc)
        return []
    out = []
    for r in data.get("results", [])[:n]:
        excerpt = re.sub(r"\s+", " ", r.get("excerpt", "")).strip()
        if len(excerpt) > cap:
            excerpt = excerpt[:cap].rstrip() + "…"
        out.append({"path": r.get("path"), "excerpt": excerpt})
    return out


# Retrieval multi-ambito per turno. "context" nell'indice fts5 include gia' i
# progetti; personal (taccuini, persone) e history (journal) sono indispensabili
# per parlare di persone e decisioni passate (es. "Mario Rossi").
_RETRIEVE_SCOPES = (
    ("context", 4, 500),
    ("personal", 2, 400),
    ("history", 2, 400),
)


def retrieve(query: str, scope: str = "", n: int = 0) -> str:
    """Retrieval multi-ambito (o single-scope se passato, per compatibilita/test)."""
    if scope:
        hits = _context_search(query, scope, n or 3)
        if not hits:
            return ""
        out = ["CONTESTO RECUPERATO DAL VAULT (cita la fonte, non recitare):"]
        for h in hits:
            name = Path(h["path"]).name if h.get("path") else "?"
            out.append(f"- [{name} · {scope}] {h['excerpt']}")
        return "\n".join(out)

    merged: list[str] = []
    seen: set[tuple[str, str]] = set()
    for sc, cnt, cap in _RETRIEVE_SCOPES:
        for h in _context_search(query, sc, cnt, cap):
            key = (h.get("path") or "", h["excerpt"][:80])
            if key in seen:
                continue
            seen.add(key)
            name = Path(h["path"]).name if h.get("path") else "?"
            merged.append(f"- [{name} · {sc}] {h['excerpt']}")
    if not merged:
        return ""
    return "CONTESTO RECUPERATO DAL VAULT (cita la fonte, non recitare):\n" + "\n".join(merged)


def build_prompt_context(mode: str = "base", query: str = "") -> str:
    """Contesto iniettato nel prompt.

    mode=base          -> solo base (progetti + indice journal + sicurezza), zero subprocess.
    mode=base_plus_search -> base + retrieval multi-ambito sull'ultima frase utente.
    mode=off / unknown -> base (mai nulla, la base è sempre utile e veloce).
    """
    if mode == "off":
        return ""
    ctx = base_context()
    if mode == "base_plus_search":
        q = query.strip()[:200]
        if q:
            ctx += "\n\n" + retrieve(q)
    return ctx


async def retrieve_async(query: str) -> str:
    """retrieve() multithread: i 3 scope girano IN PARALLELO fuori dal loop
    asyncio (ogni subprocess.run blocca uvicorn fino a 25 s: ping WS persi,
    /health fermo, connessioni OkHttp buttate giù — finding #9)."""
    results = await asyncio.gather(
        *(asyncio.to_thread(_context_search, query, sc, cnt, cap) for sc, cnt, cap in _RETRIEVE_SCOPES)
    )
    merged: list[str] = []
    seen: set[tuple[str, str]] = set()
    for (sc, _, _), hits in zip(_RETRIEVE_SCOPES, results):
        for h in hits:
            key = (h.get("path") or "", h["excerpt"][:80])
            if key in seen:
                continue
            seen.add(key)
            name = Path(h["path"]).name if h.get("path") else "?"
            merged.append(f"- [{name} · {sc}] {h['excerpt']}")
    if not merged:
        return ""
    return "CONTESTO RECUPERATO DAL VAULT (cita la fonte, non recitare):\n" + "\n".join(merged)


async def build_prompt_context_async(mode: str = "base", query: str = "") -> str:
    if mode == "off":
        return ""
    ctx = await asyncio.to_thread(base_context)
    if mode == "base_plus_search":
        q = query.strip()[:200]
        if q:
            ctx += "\n\n" + await retrieve_async(q)
    return ctx


def base_context(projects_limit: int = 30, journal_limit: int = 5) -> str:
    projects = _active_projects(projects_limit)
    journal = _journal_index(journal_limit)
    highlights = _journal_highlights()
    lines = [
        _USER_NOTE,
        SECURITY_NOTE,
        "PROGETTI ATTIVI (titolo [stato]: sintesi — se parla di uno di questi, collegati alla sua sintesi):",
    ]
    if projects:
        for p in projects:
            status = f" [{p['status']}]" if p["status"] else ""
            summary = f": {p['summary']}" if p["summary"] else ""
            lines.append(f"- {p['title']}{status}{summary}")
    else:
        lines.append("- (nessun progetto attivo individuato)")
    lines.append("JOURNAL RECENTE:")
    if journal:
        for j in journal:
            lines.append(f"- {j['date']}: {j['title']}")
    else:
        lines.append("- (nessun journal)")
    if highlights:
        lines.append("ATTUALITÀ (dai journal più recenti):")
        lines.extend(f"- {h}" for h in highlights)
    lines.append(
        "Se un'informazione non è in questo contesto, dillo esplicitamente: non inventare. "
        "Nelle idee nuove, agganciati ai suoi progetti e dati reali invece di rispondere in generale."
    )
    return "\n".join(lines)
