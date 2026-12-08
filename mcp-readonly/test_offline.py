#!/usr/bin/env python3
"""Test offline del server MCP brainstorm-readonly (ZERO chiamate agy, ZERO dati reali).

Eseguire con: python -m unittest -v test_offline (serve fastmcp nel venv; oppure PYTHON=/venv/python ./run_all.sh)
(oppure run_all.sh). Verificano: 5 tool esposti, lista esplicita read_note,
aggregate Danea corretti su fixture, scope minimi context_search, cap output,
sicurezza injection/traversal, gate modalita' reale, nessuna scrittura.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["AGY_MCP_MODE"] = "synthetic"
os.environ.pop("AGY_MCP_REAL_APPROVED", None)
sys.path.insert(0, str(HERE))

import brainstorm_readonly as srv  # noqa: E402


def call(tool_name: str, **kwargs) -> str:
    """Chiama un tool registrato su FastMCP e restituisce il testo."""
    async def _run():
        result = await srv.mcp.call_tool(tool_name, kwargs)
        return "\n".join(c.text for c in result.content if hasattr(c, "text"))
    return asyncio.run(_run())


def tool_names() -> list[str]:
    async def _run():
        tools = await srv.mcp.list_tools()
        return sorted(t.name for t in tools)
    return asyncio.run(_run())


class TestEsposizione(unittest.TestCase):
    def test_t01_solo_cinque_tool(self):
        self.assertEqual(
            tool_names(),
            sorted(["context_search", "read_note", "danea_sales_totals",
                    "danea_payments", "danea_stock"]),
        )

    def test_t02_modalita_default_sintetica(self):
        self.assertEqual(srv.MODE, "synthetic")
        self.assertFalse(srv.REAL_APPROVED)
        self.assertEqual(srv._dane_db(), srv.SYN_DANE)
        self.assertEqual(srv._vault_root(), srv.SYN_VAULT)

    def test_t03_gate_modalita_reale(self):
        # subprocess: con MODE=real e senza APPROVED deve uscire con errore
        env = dict(os.environ, AGY_MCP_MODE="real")
        env.pop("AGY_MCP_REAL_APPROVED", None)
        p = subprocess.run([sys.executable, str(HERE / "brainstorm_readonly.py")],
                           env=env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("AGY_MCP_REAL_APPROVED", p.stderr + p.stdout)


class TestReadNote(unittest.TestCase):
    def test_t04_accetta_solo_lista_esplicita(self):
        r = call("read_note", path="context/business-rules.md")
        self.assertIn("fixture", r.lower())
        r2 = call("read_note", path="projects/Roadmap_Android_Brainstorming.md")
        self.assertIn("Roadmap", r2)

    def test_t05_rifiuta_fuori_lista(self):
        for bad in ["context/non-consentita.md", "context/", "journal/2026-12-08.md",
                    "../etc/passwd", "/home/utente/.gemini/antigravity-cli/settings.json",
                    "projects/../context/business-rules.md", ""]:
            r = call("read_note", path=bad)
            self.assertTrue(r.startswith("ERRORE"), f"{bad!r} -> {r[:80]}")

    def test_t06_journal_solo_via_context_search(self):
        # il journal NON e' in lista read_note: accesso solo estratti context_search
        r = call("read_note", path="journal/2026-12-08.md")
        self.assertTrue(r.startswith("ERRORE"))
        r2 = call("context_search", query="restrizioni", scope="history")
        self.assertIn("2026-12-08", r2)


class TestDanea(unittest.TestCase):
    def test_t07_sales_totals_valori_noti(self):
        r = call("danea_sales_totals", dal="2026-12-08", al="2026-12-09")
        # Breakdown per metodo (incassi di banco): B contanti 73.0, B carta 50.45, I 678.9
        self.assertIn("metodo Contanti: n=2", r)
        self.assertIn("totale=73.0", r)
        self.assertIn("metodo Carta di credito: n=1", r)
        self.assertIn("totale=50.45", r)
        self.assertIn("678.9", r)        # totale I
        self.assertIn("802.35", r)       # TOTALE B+I
        self.assertNotIn("999.99", r)    # ordine C escluso
        self.assertNotIn("10.0 EUR", r)  # doc B del 07/12 fuori periodo

    def test_t08_payments_segnati_separati(self):
        r = call("danea_payments", dal="2026-12-08", al="2026-12-09")
        # Nota: un totale che può includere fornitori NON va chiamato "incassi clienti"
        self.assertIn("segno positivo", r)
        self.assertIn("75.0", r)          # +50 +25 saldati
        self.assertIn("segno negativo", r)
        self.assertIn("-30.0", r)         # bonifico fornitore
        self.assertNotIn("45.0", r)       # MAI sommare i segni
        self.assertIn("non e' determinabile", r)  # caveat metrica
        self.assertIn("Nessun movimento", call("danea_payments", dal="2026-11-01", al="2026-11-02"))
        # Redirect: a zero il tool DEVE guidare verso gli incassi di banco
        r_zero = call("danea_payments", dal="2026-11-01", al="2026-11-02")
        self.assertIn("danea_sales_totals", r_zero)

    @unittest.skipUnless(
        __import__("datetime").date.today() == __import__("datetime").date(2026, 12, 8),
        "default period = oggi: fixture valida solo il 2026-12-08")
    def test_t18_periodi_default_oggi(self):
        # Fix C7: senza argomenti dal/al → oggi/domani (elimina errori
        # 'missing argument' e inversioni dal>al visti nei turni reali).
        r = call("danea_payments")
        self.assertIn("75.0", r)           # positivi
        self.assertIn("-30.0", r)          # negativi separati
        self.assertNotIn("45.0", r)        # MAI somma dei segni
        r2 = call("danea_sales_totals")
        self.assertIn("802.35", r2)

    def test_t09_stock_giacenza(self):
        r = call("danea_stock", search="ART001")
        self.assertIn("giac=7", r)
        self.assertNotIn("99.0", r)      # riga '- Tutti -' esclusa (magazz filter)

    def test_t10_date_non_valide(self):
        for bad in [("2026-13-01", "2026-12-09"), ("08-12-2026", "2026-12-09"),
                    ("2026-12-09", "2026-12-08"), ("", "2026-12-09")]:
            with self.assertRaises(ValueError):
                srv._check_dates(*bad)

    def test_t11_iniezione_sql_non_interpolata(self):
        # il parametro LIKE/SQL è bound: la query non deve mai eseguire DROP ecc.
        r = call("danea_stock", search="'; DROP TABLE documenti; --")
        self.assertIn("Nessun risultato", r)
        r2 = call("danea_sales_totals", dal="2026-12-08", al="2026-12-09")
        self.assertIn("TOTALE", r2)  # tabella ancora intatta


class TestContextSearch(unittest.TestCase):
    def test_t20_recent_journal(self):
        # Fix collaudo 8/12: le domande "ultimi aggiornamenti" non possono
        # dipendere dall'ordinamento FTS (per rilevanza): recent=true prende
        # i file più recenti PER DATA, più recenti in testa.
        r = call("context_search", query="qualsiasi", recent=True, limit=5)
        self.assertIn("2026-12-08.md", r)
        self.assertIn("2026-12-01.md", r)
        self.assertLess(r.index("2026-12-08.md"), r.index("2026-12-01.md"))
        self.assertIn("Sessione fixture vecchia", r)  # titoli sessione estratti
    def test_t12_scope_minimi(self):
        for bad in ["personal", "context", "skills", "letture"]:
            r = call("context_search", query="test", scope=bad)
            self.assertTrue(r.startswith("ERRORE"), f"scope {bad} accettato!")

    def test_t13_risultati_fixture(self):
        r = call("context_search", query="restrizioni", scope="projects")
        self.assertIn("test-progetto", r)
        r2 = call("context_search", query="inesistente-zz", scope="history")
        self.assertIn("Nessun risultato", r2)

    def test_t14_query_lungo_troncata(self):
        r = call("context_search", query="x" * 500, scope="projects")
        self.assertNotIn("ERRORE: query vuota", r)  # troncata, non rifiutata vuota


class TestSicurezza(unittest.TestCase):
    def test_t15_cap_output(self):
        # read_note: output entro il cap MAX_OUT_BYTES
        r = call("read_note", path="projects/Roadmap_Android_Brainstorming.md")
        self.assertLessEqual(len(r.encode("utf-8")), srv.MAX_OUT_BYTES + 100)

    def test_t16_nessuna_scrittura(self):
        prima = {p: p.stat().st_mtime_ns for p in srv.SYN_VAULT.rglob("*") if p.is_file()}
        db_mtime = srv.SYN_DANE.stat().st_mtime_ns
        call("context_search", query="restrizioni", scope="projects")
        call("read_note", path="context/business-rules.md")
        call("danea_sales_totals", dal="2026-12-08", al="2026-12-09")
        call("danea_payments", dal="2026-12-08", al="2026-12-09")
        call("danea_stock", search="ART001")
        dopo = {p: p.stat().st_mtime_ns for p in srv.SYN_VAULT.rglob("*") if p.is_file()}
        self.assertEqual(prima, dopo)
        self.assertEqual(db_mtime, srv.SYN_DANE.stat().st_mtime_ns)

    def test_t17_nessuna_shell_nel_codice(self):
        src = (HERE / "brainstorm_readonly.py").read_text(encoding="utf-8")
        self.assertNotIn("shell=True", src)
        self.assertNotIn("os.system", src)
        self.assertNotIn("eval(", src)
        self.assertNotIn("exec(", src)

    def test_t19_cap_su_stringa_lunga(self):
        # Bug reale 8/12 (collaudo): context_search reale con output > 8 KB
        # crashava su str.decode nel troncamento.
        lunga = "x" * 20000
        r = srv._cap(lunga)
        self.assertIn("[TRONCATO", r)
        self.assertLessEqual(len(r.encode("utf-8")), srv.MAX_OUT_BYTES + 64)
        # byte ancora accettati (read_note)
        r2 = srv._cap(b"y" * 20000)
        self.assertIn("[TRONCATO", r2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
