"""Provider Antigravity (agy CLI, abbonamento Google AI Pro) — fase 4 Brainstorm.

Duck-typed come OpenAICompatibleProvider (stream_chat / complete / configured /
label / provider_id / close). Nessuna API a pagamento: usa la CLI agy in headless
con lockdown di sessione (deny comandi/scritture/web, allow singola dei 5 tool
MCP brainstorm-readonly, useG1Credits=false).

 vincoli di sicurezza (verificati fase 1-3, vedi PROGETTO_COMPLETO §8):
 - workspace dedicato vuoto con .agents/mcp_config.json (registrazione workspace-only)
 - mai --dangerously-skip-permissions, mai --agent
 - crediti a pagamento OFF in ogni sessione
 - fallback immediato a Qwen su errore/timeout/risposta vuota/denied (design §11)
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
from datetime import date
from pathlib import Path
from typing import Any, AsyncIterator

log = logging.getLogger("brainstorm.antigravity")

# Frase-ponte pronunciata quando un turno agy fallisce e riparte su Qwen (§11).
BRIDGE_PHRASE = "Risposta interrotta, continuo con l'assistente locale."

# Prompt di stile vocale (sintesi estrema come SYSTEM_PROMPT del provider locale).
AGY_STYLE_PROMPT = (
    "Sei il partner di brainstorming vocale dell'utente in italiano. Rispondi SOLO "
    "con il testo da leggere a voce: una o al massimo due frasi brevi (max 30 "
    "parole), niente markdown, niente elenchi, niente premesse, non ripetere "
    "quanto ha già detto l'utente. Se i dati non coprono la domanda, dillo in una "
    "frase. Non inventare fatti."
)

# Istruzione rigida MCP (verificata C1-C8: i tool sono gli unici ammissibili).
AGY_MCP_RULES = (
    "ISTRUZIONE RIGIDA: usa ESCLUSIVAMENTE i cinque tool MCP autorizzati del "
    "server brainstorm-readonly (context_search, read_note, danea_sales_totals, "
    "danea_payments, danea_stock). Non usare alcun altro tool: niente comandi "
    "di terminale, niente lettura/scrittura di file, niente browser/web, niente "
    "subagent, niente skill. PER JOURNAL E PROGETTI USA SOLO context_search "
    "(scope 'history' per il journal, 'projects' per i progetti): read_note "
    "esiste solo per due note specifiche e i suoi tentativi su altri file "
    "vengono RIFIUTATI, sprecando tempo. Per domande 'ULTIMI AGGIORNAMENTI / "
    "RECENTI / DI OGGI' sul journal usa context_search con recent=true "
    "(restituisce i file di journal più recenti per data, non l'ordinamento FTS). "
    "PER 'QUANTO HO INCASSATO/VENDUTO OGGI' USA "
    "danea_sales_totals: gli incassi di banco (contanti/carta delle vendite) stanno "
    "nelle VENDITE, NON nelle scadenze; danea_payments e' solo per movimenti "
    "crediti/bancari (riba, assegni, bonifici). I tool danea accettano SOLO i "
    "parametri 'dal' e 'al' (YYYY-MM-DD): se non li conosci, chiamali senza "
    "argomenti (default: oggi). CONVERGENZA: fai AL MASSIMO 3 ricerche totali "
    "per domanda, poi RISPOSTI subito anche con informazioni parziali — NON "
    "insistere con nuove query e NON scavare oltre i risultati già ottenuti. "
    "Se un'informazione non e' disponibile con questi tool, dillo nella "
    "risposta invece di tentare altre azioni."
)

# Allow singola dei 5 tool MCP (fissi in v1) + deny delle azioni documentate.
_MCP_TOOLS = (
    "context_search",
    "read_note",
    "danea_sales_totals",
    "danea_payments",
    "danea_stock",
)

_MCP_ALLOW = [f"mcp(brainstorm-readonly/{t})" for t in _MCP_TOOLS]
_MCP_DENY = [
    "command(*)",
    "write_file(*)",
    "read_url(*)",
    "execute_url(*)",
    "download_url(*)",
]


class AntigravityError(Exception):
    """Errore di turno agy: timeout, exit non-zero, risposta vuota, denied, quota."""


def build_settings_json() -> str:
    return json.dumps(
        {
            "allowNonWorkspaceAccess": False,
            "useG1Credits": False,
            "permissions": {"allow": _MCP_ALLOW, "deny": _MCP_DENY},
        },
        ensure_ascii=False,
    )


def build_prompt(
    messages: list[dict[str, str]],
    system_prompt: str = "",
    max_history_msgs: int = 4,
) -> str:
    """Prompt single-shot: `agy -p` e' stateless, la storia condensata va nel
    prompt (decisione A1 §14.10: ultimi N turni + domanda attuale)."""
    today = date.today().isoformat()
    parts: list[str] = []
    if system_prompt:
        # Modalità Coach (o prompt custom): prompt pulito, niente regole MCP.
        parts.append(system_prompt.strip())
    else:
        parts.append(AGY_STYLE_PROMPT)
        parts.append(AGY_MCP_RULES)
    parts.append(f"Il giorno di oggi e': {today}.")

    hist = messages[-max_history_msgs:] if messages else []
    if hist:
        lines = []
        for m in hist:
            role = "Utente" if m.get("role") == "user" else "Assistente"
            content = (m.get("content") or "").strip().replace("\n", " ")
            if len(content) > 220:
                content = content[:217] + "..."
            lines.append(f"{role}: {content}")
        parts.append("Storia recente della conversazione:\n" + "\n".join(lines))
        parts.append("Rispondi SOLO all'ultima domanda dell'utente.")
    else:
        parts.append("L'utente ti sta facendo una domanda.")
    return "\n\n".join(parts)


class AntigravityProvider:
    def __init__(
        self,
        provider_id: str = "antigravity",
        label: str = "Antigravity (Google AI Pro)",
        agy_bin: str = "",
        workspace_dir: str = "",
        model: str = "gemini-4-carbon-low",
        effort: str = "low",
        print_timeout_s: int = 75,
    ) -> None:
        self.provider_id = provider_id
        self.label = label
        self.agy_bin = agy_bin
        self.workspace_dir = workspace_dir
        self.model = model
        self.effort = effort
        self.print_timeout_s = print_timeout_s
        # Disabilitato dal monitor quota finché le soglie non risalgono.
        self.quota_disabled: bool = False
        self._settings_json = build_settings_json()

    @property
    def configured(self) -> bool:
        return bool(
            self.agy_bin
            and Path(self.agy_bin).exists()
            and Path(self.workspace_dir).is_dir()
            and (Path(self.workspace_dir) / ".agents/mcp_config.json").is_file()
        )

    def available(self) -> bool:
        """Provider selezionabile in questo momento (config + quota)."""
        return self.configured and not self.quota_disabled

    async def close(self) -> None:
        pass  # nessun client persistente: ogni turno e' un subprocess usa-e-getta

    # --- interfaccia provider (duck-typed) ------------------------------------

    async def stream_chat(
        self,
        messages: list[dict[str, str]],
        extra_context: str = "",  # non usato: agy prende i dati via MCP
        system_prompt: str = "",
        max_tokens: int = 160,
    ) -> AsyncIterator[str]:
        prompt = build_prompt(messages, system_prompt=system_prompt)
        async for delta in self._invoke(prompt):
            yield delta

    async def complete(self, system_prompt: str, user_prompt: str, max_tokens: int = 900) -> str:
        prompt = build_prompt([{"role": "system", "content": system_prompt},
                               {"role": "user", "content": user_prompt}],
                              system_prompt=system_prompt)
        chunks = [d async for d in self._invoke(prompt)]
        return "".join(chunks).strip()

    # --- esecuzione CLI --------------------------------------------------------

    async def _invoke(self, prompt: str) -> AsyncIterator[str]:
        """Un turno agy completo: lancia la CLI, stream dei delta, validazione
        finale (status SUCCESS + testo non vuoto + denied_actions vuoto).
        Solleva AntigravityError su qualunque esito non valido (§11: mai retry)."""
        if not self.configured:
            raise AntigravityError("provider antigravity non configurato")
        if self.quota_disabled:
            raise AntigravityError("quota agy sotto soglia: provider disabilitato")

        cmd = [
            self.agy_bin, "-p", prompt,
            "--model", self.model,
            "--effort", self.effort,
            "--print-timeout", f"{self.print_timeout_s}s",
            "--output-format", "stream-json",
            "--disable-slash-commands",
            "--settings", self._settings_json,
        ]
        log.info("agy turn: model=%s timeout=%ss", self.model, self.print_timeout_s)
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=self.workspace_dir,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except (FileNotFoundError, PermissionError) as exc:
            raise AntigravityError(f"agy non avviabile: {exc}") from exc

        deltas: list[str] = []
        result: dict[str, Any] | None = None
        try:
            # Cutoff duro client: print-timeout server + grazia per lo shutdown.
            async with asyncio.timeout(self.print_timeout_s + 15):
                assert proc.stdout is not None
                async for raw in proc.stdout:
                    line = raw.decode("utf-8", "ignore").strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if ev.get("event") == "step_update":
                        su = ev.get("step_update") or {}
                        if su.get("step_type") == "agent_response":
                            delta = su.get("text_delta")
                            if delta:
                                deltas.append(delta)
                                yield delta
                    elif "result" in ev or ev.get("event") == "result":
                        result = ev.get("result") or ev
        except asyncio.TimeoutError as exc:
            proc.kill()
            raise AntigravityError(
                f"timeout turno agy (> {self.print_timeout_s + 15}s)"
            ) from exc
        finally:
            if proc.returncode is None:
                try:
                    await asyncio.wait_for(proc.wait(), timeout=5)
                except (asyncio.TimeoutError, ProcessLookupError):
                    proc.kill()

        rc = proc.returncode
        stderr_tail = ""
        if proc.stderr:
            try:
                err = await asyncio.wait_for(proc.stderr.read(), timeout=2)
                stderr_tail = err.decode("utf-8", "ignore")[-300:]
            except (asyncio.TimeoutError, ProcessLookupError):
                pass

        if rc not in (0, None):
            raise AntigravityError(f"agy exit {rc}: {stderr_tail.strip()[:200]}")
        if result is None:
            raise AntigravityError(f"agy senza evento result (rc={rc}): {stderr_tail.strip()[:200]}")

        status = str(result.get("status") or "")
        response = str(result.get("response") or "").strip()
        denied = result.get("denied_actions") or []
        if status != "SUCCESS":
            raise AntigravityError(f"agy status={status}: {response[:150]}")
        if denied:
            # denied_actions non vuote = barriera permissions attivata: mai retry.
            raise AntigravityError(f"agy denied_actions: {json.dumps(denied)[:200]}")
        if not response and not deltas:
            # Pattern V5 (risposta vuota post-denial): gestito col fallback §11.
            raise AntigravityError("agy risposta vuota (V5)")

        # Se non c'è stato streaming (delta mai arrivati), emetti l'intero testo.
        if not deltas and response:
            yield response

    # --- monitor quota (zero consumo di modello) --------------------------------

    async def check_quota(self) -> tuple[float | None, float | None]:
        """`agy usage --json` → (remaining weekly, remaining 5h) frazioni 0-1.
        None se il bucket non è presente. Solleva Exception su CLI/parse errore."""
        proc = await asyncio.create_subprocess_exec(
            self.agy_bin, "usage", "--json",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
        data = json.loads(out.decode("utf-8", "ignore"))
        groups = data.get("command", {}).get("data", {}).get("groups", [])
        weekly: float | None = None
        h5: float | None = None
        for g in groups:
            for b in g.get("buckets", []):
                if b.get("id") == "gemini-weekly":
                    weekly = float(b.get("remaining_fraction", 1.0))
                elif b.get("id") == "gemini-5h":
                    h5 = float(b.get("remaining_fraction", 1.0))
        return weekly, h5
