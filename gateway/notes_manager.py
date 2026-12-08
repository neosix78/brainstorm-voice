from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from providers import OpenAICompatibleProvider

log = logging.getLogger("brainstorm.notes")

VAULT = Path(os.getenv("SECOND_BRAIN_VAULT", str(Path.home() / "obsidian-vault"))).resolve()
PROJECTS_DIR = VAULT / "projects"
JOURNAL_DIR = VAULT / "journal"
DECISIONS_FILE = VAULT / "context" / "decisions.md"

_SAVE_PATTERNS = [
    re.compile(r"\b(?:salva|salvami|archivia)\b.*\b(?:punti|salienti|riassunto|nota|note|appunti|sessione|tutto|questo)\b", re.IGNORECASE),
    re.compile(r"\b(?:segna|segnati|annota|fissa)\b.*\b(?:questo|punto|punti|idea|concetto|appunto|nota)\b", re.IGNORECASE),
    re.compile(r"\b(?:crea|scrivi)\b.*\b(?:nota|riassunto|appunto)\b", re.IGNORECASE),
    re.compile(r"^\s*salva(?:\s+tutto|\s+la\s+sessione|\s+i\s+punti)?\s*[.!]?\s*$", re.IGNORECASE),
]

SUMMARY_SYSTEM_PROMPT = (
    "Sei un assistente che trasforma trascrizioni di brainstorming vocale in note Markdown pulite e azionabili in italiano. "
    "Restituisci SOLO il corpo Markdown con questa struttura esatta:\n"
    "# <Titolo breve e chiaro>\n\n"
    "## Punti salienti\n"
    "- ...\n\n"
    "## Decisioni emerse\n"
    "- ...\n\n"
    "## Prossimi passi / Domande aperte\n"
    "- ...\n\n"
    "Sii sintetico, fedele a ciò che è stato detto, senza inventare dettagli."
)


@dataclass(frozen=True)
class SavedNote:
    filename: str
    path: str
    title: str
    summary: str


def detect_save_intent(user_text: str) -> tuple[bool, str]:
    cleaned = user_text.strip()
    if not cleaned or len(cleaned) > 180:
        return False, ""
    for pat in _SAVE_PATTERNS:
        if pat.search(cleaned):
            return True, cleaned
    return False, ""


def _slugify(text: str, max_len: int = 48) -> str:
    slug = text.lower()
    slug = re.sub(r"[àáâã]", "a", slug)
    slug = re.sub(r"[èéêë]", "e", slug)
    slug = re.sub(r"[ìíîï]", "i", slug)
    slug = re.sub(r"[òóôõ]", "o", slug)
    slug = re.sub(r"[ùúûü]", "u", slug)
    slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-")
    return (slug[:max_len].strip("-")) or "brainstorming"


def _extract_title(markdown_body: str) -> str:
    for line in markdown_body.splitlines():
        line = line.strip()
        if line.startswith("# "):
            return line[2:].strip()
    return "Sessione Brainstorming"


# ---------------------------------------------------------------------------
# Fase 2 — Scrittura (journal + progetti) via proposta + conferma
# ---------------------------------------------------------------------------

# Il comando di scrittura richiede un VERBO ESPLICITO vicino alla parola chiave.
# Senza verbo, frasi come "parliamo del progetto X" o "come va col diario?" NON
# devono attivare la proposta di salvataggio (fix segnalato durante i test (2026-11-23)).
_WRITE_VERB = (
    r"(?:salva|salvami|salvare|aggiorna|aggiungi|scrivi|scrivimi|scrivere|"
    r"annota|annotami|annotare|appunta|appuntami|registra|registrarlo|"
    r"meta|metti|crea|creiamo|riporta)"
)
_WRITE_VERB_TOKENS = {
    "salva", "salvami", "salvare", "aggiorna", "aggiungi", "scrivi", "scrivimi",
    "scrivere", "annota", "annotami", "annotare", "appunta", "appuntami",
    "registra", "registrarlo", "meta", "metti", "crea", "creiamo", "riporta",
}
# es. "salva nel journal", "aggiorna il progetto X", "scrivilo sul diario"
_JOURNAL_INTENT = re.compile(
    rf"\b{_WRITE_VERB}\b[^.?!]{{0,60}}?\b(?:nel|sul|su|sul\s+|al\s+)?\b(journal|diario)\b",
    re.IGNORECASE,
)
_PROJECT_INTENT = re.compile(
    rf"\b{_WRITE_VERB}\b[^.?!]{{0,60}}?\b(?:nel|sul|su|sul\s+|al\s+)?\b(progetto|project)\b",
    re.IGNORECASE,
)


@dataclass
class WriteIntent:
    """Intento di scrittura rilevato dal comando vocale."""

    action: str  # "journal" | "project"
    target: str  # data (journal) o slug (progetto)
    instruction: str = ""
    new_title: str = ""  # solo se action == "project" e il progetto non esiste


@dataclass
class WriteProposal:
    action: str
    target: str
    title: str
    content: str
    path: str
    mode: str  # "append" | "create"
    new_title: str = ""


@dataclass
class WriteResult:
    action: str
    target: str
    path: str
    created: bool
    title: str


JOURNAL_SYSTEM_PROMPT = (
    "Sei un assistente che scrive entry di journal in italiano per sessioni di brainstorming vocale. "
    "Riassumi la trascrizione in una entry compatta con questa struttura ESATTA:\n"
    "### Sessione Brainstorm (vocale) — HH:MM\n"
    "**Fatto**:\n- ...\n"
    "**Deciso**:\n- ...\n"
    "**Aperto**:\n- ...\n\n"
    "Regole: usa elenchi brevi e concreti, ometti le sezioni vuote, resta fedele alla trascrizione "
    "e non inventare. Non usare asterischi di markdown oltre ai ** in Fatto/Deciso/Aperto."
)

PROJECT_SYSTEM_PROMPT = (
    "Sei un assistente che aggiorna il file di un progetto in italiano. "
    "Aggiungi una sezione compatta che riassuma l'ultima sessione di lavoro, "
    "con questa struttura ESATTA:\n"
    "## Sessione Brainstorm — <data HH:MM>\n"
    "### Fatto\n- ...\n"
    "### Deciso\n- ...\n"
    "### Aperto\n- ...\n\n"
    "Regole: elenchi brevi e concreti, fedele alla trascrizione, non inventare. "
    "NON modificare il resto del file, aggiungi solo questa sezione."
)


def _load_project_index() -> list[dict]:
    rows: list[dict] = []
    if not PROJECTS_DIR.is_dir():
        return rows
    for p in PROJECTS_DIR.glob("*.md"):
        name = p.name
        if name.startswith("_") or ".bak" in name:
            continue
        try:
            head = p.read_text(encoding="utf-8")[:1500]
        except Exception:
            continue
        title = ""
        for line in head.splitlines():
            m = re.match(r"^title:\s*(.*)$", line)
            if m:
                title = m.group(1).strip().strip('"').strip("'").strip()
                break
        rows.append({"slug": p.stem, "title": title or p.stem, "path": str(p)})
    return rows


def classify_write_intent(text: str, project_index: list[dict] | None = None) -> WriteIntent | None:
    """Classifica un comando vocale di scrittura: journal, progetto o nessuno."""
    t = text.strip()
    if not t:
        return None

    if _JOURNAL_INTENT.search(t):
        return WriteIntent("journal", datetime.now().strftime("%Y-%m-%d"), instruction=t)

    if _PROJECT_INTENT.search(t):
        idx = project_index if project_index is not None else _load_project_index()
        best: dict | None = None
        best_score = 0
        # 1) matching a token sul titolo/slug dei progetti esistenti,
        #    ignorando verbi e stopwords ("aggiorna il progetto X con quello che...")
        tokens = [w for w in re.findall(r"[a-zà-ÿ0-9]+", t.lower()) if len(w) >= 4]
        stop = _WRITE_VERB_TOKENS | {
            "progetto", "project", "questo", "questa", "quello", "quella",
            "sessione", "punti", "salienti", "nuovo", "nuova", "sulla", "sullo",
            "dello", "della", "delle", "siamo", "stato", "detto", "abbiamo",
            "potete", "possiamo", "devono", "voglio", "puoi", "subito", "adesso",
            "oggi", "stasera", "domani", "quanto", "come", "perche", "quando",
        }
        distinctive = [w for w in tokens if w not in stop]
        for proj in idx:
            proj_tokens = set(re.findall(r"[a-zà-ÿ0-9]+", f"{proj['title']} {proj['slug']}".lower()))
            score = len(set(distinctive) & proj_tokens)
            if score > best_score:
                best_score = score
                best = proj
        if best is not None and best_score >= 1:
            return WriteIntent("project", best["slug"], instruction=t)
        # 2) progetto non esistente -> proposta di creazione (titolo dal testo dopo "progetto")
        m = re.search(r"progetto\s+([a-zA-ZÀ-ÿ&'\s]+?)(?:\s+(?:con|che|di|per|e|in|a|da|il|lo|la|i|le)\s|(?=[.,;:?])|$)", t, re.IGNORECASE)
        new_title = (m.group(1).strip() if m else "Nuovo progetto").strip()
        return WriteIntent("project", _slugify(new_title), instruction=t, new_title=new_title)

    return None


class NotesManager:
    def __init__(self, notes_dir: Path, mirror_dir: Path | None = None) -> None:
        self.notes_dir = notes_dir
        self.mirror_dir = mirror_dir
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        if self.mirror_dir:
            self.mirror_dir.mkdir(parents=True, exist_ok=True)

    def list_notes(self) -> list[dict[str, str]]:
        files = sorted(self.notes_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
        result = []
        for p in files[:50]:
            first_h1 = p.stem
            try:
                for line in p.read_text(encoding="utf-8").splitlines():
                    if line.startswith("# "):
                        first_h1 = line[2:].strip()
                        break
            except Exception:
                pass
            result.append({"filename": p.name, "title": first_h1, "path": str(p)})
        return result

    async def save_session(
        self,
        messages: list[dict[str, str]],
        provider: OpenAICompatibleProvider | None,
        instruction: str = "",
    ) -> SavedNote:
        now = datetime.now()
        transcript_lines = []
        for msg in messages:
            role = "Utente" if msg["role"] == "user" else "AI"
            transcript_lines.append(f"- **{role}**: {msg['content']}")
        transcript_md = "\n".join(transcript_lines) if transcript_lines else "_Nessuno scambio registrato._"

        summary_md = ""
        if provider and provider.configured and messages:
            prompt = f"Istruzione utente: {instruction or 'Estrai i punti salienti della sessione.'}\n\nTrascrizione:\n{transcript_md}"
            try:
                summary_md = await provider.complete(SUMMARY_SYSTEM_PROMPT, prompt, max_tokens=700)
            except Exception as exc:
                log.warning("LLM summary failed, falling back to raw note: %s", exc)

        if not summary_md:
            summary_md = "# Appunti Brainstorming\n\n## Punti salienti\n- Nota salvata senza sintesi LLM automatica."

        title = _extract_title(summary_md)
        filename = f"{now.strftime('%Y-%m-%d-%H%M')}-{_slugify(title)}.md"
        full_doc = (
            f"---\n"
            f"title: \"{title.replace('\"', '')}\"\n"
            f"created: {now.isoformat(timespec='seconds')}\n"
            f"source: android-brainstorming\n"
            f"tags: [brainstorming, voice]\n"
            f"---\n\n"
            f"{summary_md}\n\n"
            f"---\n\n"
            f"## Trascrizione sessione\n\n"
            f"{transcript_md}\n"
        )

        target = self.notes_dir / filename
        target.write_text(full_doc, encoding="utf-8")
        log.info("Saved brainstorm note: %s", target)

        if self.mirror_dir:
            try:
                (self.mirror_dir / filename).write_text(full_doc, encoding="utf-8")
            except Exception as exc:
                log.warning("Mirror save failed (%s): %s", self.mirror_dir, exc)

        return SavedNote(filename=filename, path=str(target), title=title, summary=summary_md)

    # -- helpers per la scrittura (Fase 2) --
    @staticmethod
    def _transcript_md(messages: list[dict[str, str]]) -> str:
        lines = []
        for msg in messages:
            role = "Utente" if msg["role"] == "user" else "AI"
            lines.append(f"- **{role}**: {msg['content']}")
        return "\n".join(lines) if lines else "_Nessuno scambio registrato._"

    @staticmethod
    def _now_hm() -> str:
        return datetime.now().strftime("%H:%M")

    async def _llm(self, provider, system: str, user: str, max_tokens: int = 700) -> str:
        if provider and provider.configured:
            try:
                return (await provider.complete(system, user, max_tokens=max_tokens)).strip()
            except Exception as exc:
                log.warning("LLM write generation failed (%s): %s", system[:20], exc)
        return ""

    async def write_propose(
        self,
        messages: list[dict[str, str]],
        provider: OpenAICompatibleProvider | None,
        intent: WriteIntent,
    ) -> WriteProposal:
        now = datetime.now()
        if intent.action == "journal":
            transcript = self._transcript_md(messages)
            body = await self._llm(
                provider,
                JOURNAL_SYSTEM_PROMPT,
                f"Istruzione utente: {intent.instruction}\n\nTrascrizione:\n{transcript}",
            )
            if not body:
                body = (
                    f"### Sessione Brainstorm (vocale) — {self._now_hm()}\n"
                    "**Fatto**:\n- Nota salvata senza sintesi LLM automatica.\n"
                )
            path = str(JOURNAL_DIR / f"{intent.target}.md")
            return WriteProposal(
                action="journal",
                target=intent.target,
                title=f"Sessione Brainstorm — {intent.target}",
                content=body.strip() + "\n",
                path=path,
                mode="append",
            )

        # project
        idx = _load_project_index()
        existing = next((p for p in idx if p["slug"] == intent.target), None)
        # Su progetto ESISTENTE tieni il suo titolo: "titolo nuovo X" sul slug
        # riscriveva l'header del file con uno slug (finding #21.3).
        title = intent.new_title or (existing["title"] if existing else intent.target)
        if existing:
            path = existing["path"]
            mode = "append"
        else:
            path = str(PROJECTS_DIR / f"{intent.target}.md")
            mode = "create"
        transcript = self._transcript_md(messages)
        body = await self._llm(
            provider,
            PROJECT_SYSTEM_PROMPT,
            f"Progetto: {title}\n\nIstruzione utente: {intent.instruction}\n\nTrascrizione:\n{transcript}",
        )
        if not body:
            body = (
                f"## Sessione Brainstorm — {now.strftime('%Y-%m-%d %H:%M')}\n"
                "### Fatto\n- Nota salvata senza sintesi LLM automatica.\n"
            )
        return WriteProposal(
            action="project",
            target=intent.target,
            title=title,
            content=body.strip() + "\n",
            path=path,
            mode=mode,
            new_title=title,
        )

    async def write_execute(self, proposal: WriteProposal) -> WriteResult:
        path = Path(proposal.path)
        created = not path.exists()
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        if existing and not existing.endswith("\n"):
            existing += "\n"
        sep = "" if not existing else "\n\n"
        path.write_text(existing + sep + proposal.content, encoding="utf-8")
        log.info("Wrote %s -> %s (created=%s)", proposal.action, path, created)

        mirror = None
        if proposal.action == "journal" and self.mirror_dir:
            mirror = self.mirror_dir
        elif proposal.action == "project" and self.mirror_dir:
            mirror = self.mirror_dir / "projects"

        if mirror:
            try:
                Path(mirror).mkdir(parents=True, exist_ok=True)
                (Path(mirror) / path.name).write_text(existing + sep + proposal.content, encoding="utf-8")
            except Exception as exc:
                log.warning("Mirror write failed (%s): %s", mirror, exc)

        return WriteResult(
            action=proposal.action,
            target=proposal.target,
            path=str(path),
            created=created,
            title=proposal.title,
        )
