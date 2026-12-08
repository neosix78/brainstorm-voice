# mcp-readonly — server MCP brainstorm-readonly (sola lettura)

**STATO: SOLO TEST OFFLINE.** Questo codice NON è collegato ad agy, NON è registrato in
nessuna `mcp_config.json`, NON è deployato, NON tocca gateway/Android/servizi/config globali.
Budget agy: 10/10 esaurito — nessun test qui esegue chiamate agy o accede a dati reali.

## Contenuto
- `brainstorm_readonly.py` — server FastMCP (sola lettura, 5 tool: `context_search`,
  `read_note`, `danea_sales_totals`, `danea_payments`, `danea_stock`).
  Modalità `synthetic` (default, solo fixture) / `real` (gated da
  `AGY_MCP_REAL_APPROVED=1`, attivazione solo dopo verifica restrizioni + approvazione).
- `fixtures/build_synth.py` — costruisce DB Danea sintetico (valori noti) e vault sintetico.
- `test_offline.py` — 17 test unit (unittest): 5 tool esposti, read_note solo da lista
  esplicita, aggregate corretti, scope minimi context_search, cap output, gate reale,
  anti-iniezione SQL, anti-traversal, nessuna scrittura, nessuna shell nel codice.
- `run_all.sh` — costruisce fixture + esegue i test con il venv FastMCP esistente.

## Esecuzione (zero quota, zero dati reali)
```bash
./run_all.sh
```

## Note di design (da proposta v3)
- `read_note`: lista ESPLICITA `READ_NOTE_ALLOW` (business-rules + roadmap). Niente
  accesso generico a `context/`; journal raggiungibile solo via estratti `context_search`.
- Danea: solo 3 SQL fissi parametrizzati, URI `mode=ro`, aggregate senza nomi cliente,
  `data_estrazione` + warning obsolescenza (>24 h). Refresh Danea ESCLUSO.
- Memoria agente ESCLUSA (scope `context` non esposto; solo `projects`/`history`).
- Nessun `system_snapshot` (escluso by design).
- Output capped (8 KB), timeout call 25 s, subprocess senza shell.