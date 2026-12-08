"""Test offline del provider Antigravity (zero chiamate agy, zero rete).

Coprono: prompt con storia condensata + regole MCP, settings lockdown
(allow singola 5 tool, deny, useG1Credits false), configured/workspace,
errori rapidi quando non configurato.
"""
import json
from pathlib import Path

from antigravity_provider import (
    AGY_MCP_RULES,
    AGY_STYLE_PROMPT,
    AntigravityError,
    AntigravityProvider,
    build_prompt,
    build_settings_json,
)


def test_build_prompt_brainstorm_storia_e_regole():
    msgs = [
        {"role": "user", "content": "ciao"},
        {"role": "assistant", "content": "Ciao!"},
        {"role": "user", "content": "quanto ho incassato oggi?"},
    ]
    p = build_prompt(msgs)
    assert AGY_STYLE_PROMPT in p
    assert AGY_MCP_RULES in p
    assert "Utente: ciao" in p          # storia condensata
    assert "Assistente: Ciao!" in p
    assert "quanto ho incassato oggi?" in p
    assert "scope" in p and "history" in p  # hint journal


def test_build_prompt_storia_troncata():
    msgs = [{"role": "user", "content": "x" * 500} for _ in range(10)]
    p = build_prompt(msgs, max_history_msgs=2)
    # solo gli ultimi 2 messaggi, troncati a 220 caratteri
    assert "..." in p
    assert p.count("Utente: x") <= 2


def test_build_prompt_coach_prompt_pulito():
    msgs = [{"role": "user", "content": "il cliente dice che è caro"}]
    p = build_prompt(msgs, system_prompt="Sei il coach di vendita.")
    assert "Sei il coach di vendita." in p
    assert AGY_MCP_RULES not in p      # coach: niente regole MCP
    assert AGY_STYLE_PROMPT not in p


def test_settings_json_lockdown():
    s = json.loads(build_settings_json())
    assert s["useG1Credits"] is False
    assert s["allowNonWorkspaceAccess"] is False
    deny = s["permissions"]["deny"]
    assert "command(*)" in deny and "write_file(*)" in deny
    allow = s["permissions"]["allow"]
    assert len(allow) == 5
    assert all(a.startswith("mcp(brainstorm-readonly/") for a in allow)
    # NESSUNA deny mcp(*): contraddirebbe le allow (finding review v2)
    assert not any("mcp(*)" in d for d in deny)


def test_configured_richiede_binario_e_workspace(tmp_path: Path):
    fake_bin = tmp_path / "agy"
    fake_bin.write_text("#!/bin/sh\n")
    ws = tmp_path / "ws"
    (ws / ".agents").mkdir(parents=True)
    (ws / ".agents/mcp_config.json").write_text("{}")

    p = AntigravityProvider(agy_bin=str(fake_bin), workspace_dir=str(ws))
    assert p.configured
    assert p.available()

    p2 = AntigravityProvider(agy_bin="/nonexistent/agy", workspace_dir=str(ws))
    assert not p2.configured

    ws2 = tmp_path / "ws2"  # workspace senza mcp_config
    p3 = AntigravityProvider(agy_bin=str(fake_bin), workspace_dir=str(ws2))
    assert not p3.configured


def test_quota_disabled_non_disponibile(tmp_path: Path):
    fake_bin = tmp_path / "agy"
    fake_bin.write_text("#!/bin/sh\n")
    ws = tmp_path / "ws"
    (ws / ".agents").mkdir(parents=True)
    (ws / ".agents/mcp_config.json").write_text("{}")
    p = AntigravityProvider(agy_bin=str(fake_bin), workspace_dir=str(ws))
    p.quota_disabled = True
    assert not p.available()


def test_stream_non_configurato_solleva_subito():
    import asyncio

    async def run():
        p = AntigravityProvider(agy_bin="/nonexistent/agy", workspace_dir="/nonexistent")
        chunks = [c async for c in p.stream_chat([{"role": "user", "content": "ciao"}])]
        return chunks

    try:
        asyncio.run(run())
    except AntigravityError:
        pass
    else:
        raise AssertionError("atteso AntigravityError su provider non configurato")


def test_app_non_registra_antigravity_se_disabilitato(monkeypatch):
    import importlib
    import os

    monkeypatch.setenv("AGY_ENABLED", "false")
    import config as config_mod
    importlib.reload(config_mod)
    monkeypatch.setattr(config_mod, "settings", config_mod.Settings())
    import app as app_mod
    importlib.reload(app_mod)
    assert "antigravity" not in app_mod.providers
    assert "local_4090" in app_mod.providers and "cloud" in app_mod.providers
