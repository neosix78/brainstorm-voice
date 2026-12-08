"""Test del contesto iniettato nel brainstorming: filtri status, sintesi, tetti."""
from __future__ import annotations

import context_retriever as cr


def _write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


def test_active_projects_uses_closed_status_denylist(tmp_path, monkeypatch):
    """Status liberi (live/in-progress/idea) entrano; fatti/backlog/esclusi."""
    _write(tmp_path / "vivo.md", "---\ntitle: Vivo\nstatus: live\n---\n\nContenuto del progetto vivo.\n")
    _write(tmp_path / "finito.md", "---\ntitle: Finito\nstatus: fatto\n---\n\nChiuso.\n")
    _write(tmp_path / "arretrato.md", "---\ntitle: Backlog\nstatus: backlog\n---\n\nDa fare.\n")
    _write(tmp_path / "senza_status.md", "# Senza Status\n\nProgetto senza frontmatter status.\n")
    monkeypatch.setattr(cr, "PROJECTS_DIR", tmp_path)
    titles = {p["title"] for p in cr._active_projects()}
    # "Senza Status" non ha title nel frontmatter: il titolo cade sull'H1.
    assert titles == {"Vivo", "Senza Status"}


def test_summary_prefers_frontmatter_and_skips_leaked_keys(tmp_path, monkeypatch):
    body = (
        "---\ntitle: Alpha\nstatus: active\nsummary: \"Sintesi ufficiale del progetto alpha.\"\n---\n\n"
        "date: 2026-01-01\ntype: project\n\nCorpo del file alpha.\n"
    )
    _write(tmp_path / "alpha.md", body)
    body_nosum = "---\ntitle: Beta\nstatus: active\n---\n\nLa prima riga vera di beta e' questa qui.\n"
    _write(tmp_path / "beta.md", body_nosum)
    monkeypatch.setattr(cr, "PROJECTS_DIR", tmp_path)
    rows = {p["title"]: p for p in cr._active_projects()}
    assert rows["Alpha"]["summary"].startswith("Sintesi ufficiale")
    assert rows["Beta"]["summary"].startswith("La prima riga vera")
    assert "date:" not in rows["Beta"]["summary"]


def test_base_context_contains_summaries(tmp_path, monkeypatch):
    _write(
        tmp_path / "p.md",
        "---\ntitle: Progetto X\nstatus: in-progress\nsummary: Obiettivo X: fare Y per Z.\n---\n",
    )
    monkeypatch.setattr(cr, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(cr, "JOURNAL_DIR", tmp_path / "inesistente")
    ctx = cr.base_context()
    assert "Progetto X" in ctx
    assert "Obiettivo X: fare Y per Z." in ctx
    assert "non inventare" in ctx


def test_context_search_caps_long_excerpts(monkeypatch):
    import json

    payload = {"results": [{"path": "/x/file.md", "excerpt": "parola " * 500}]}

    class FakeProc:
        returncode = 0
        stdout = json.dumps(payload)

    monkeypatch.setattr(cr.subprocess, "run", lambda *a, **k: FakeProc())
    hits = cr._context_search("q", "context", 1)
    assert len(hits) == 1
    assert hits[0]["excerpt"].endswith("…")
    assert len(hits[0]["excerpt"]) <= 501


def test_retrieve_merges_scopes_and_dedups(monkeypatch):
    """context+personal+history fusi in un blocco solo, niente duplicati."""

    def fake_search(query, scope, n, cap=500):
        return {
            "context": [{"path": "/a/overlap.md", "excerpt": "Testo in sovrapposizione"}],
            "personal": [
                {"path": "/a/overlap.md", "excerpt": "Testo in sovrapposizione"},  # dup
                {"path": "/a/pivot.md", "excerpt": "Mario Rossi: rapporto commerciale"},
            ],
            "history": [{"path": "/j/2026-11-18.md", "excerpt": "Aggiornamento Rossi"}],
        }[scope][:n]

    monkeypatch.setattr(cr, "_context_search", fake_search)
    out = cr.retrieve("rossi")
    assert out.startswith("CONTESTO RECUPERATO DAL VAULT")
    assert out.count("Testo in sovrapposizione") == 1
    assert "pivot.md · personal" in out
    assert "2026-11-18.md · history" in out
