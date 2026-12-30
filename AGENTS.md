# AGENTS.md — llama-cpu-proxy (AI-KIT Harness-Independent)

Istruzioni condivise per qualsiasi AI coding agent/harness (antigravity, claude, copilot, codex, cursor).

## Regole operative

1. **Correggi sempre i problemi rilevati**: quando individui bug, inconsistenze, duplicati, riferimenti obsoleti o gap tecnici verificati, correggili direttamente invece di limitarti a segnalarli (chiedi conferma solo per azioni distruttive o irreversibili).
2. **Analisi esplicita**: se l'utente chiede solo di analizzare/verificare senza modifiche, resta in sola lettura.
3. **Backup automatico prima di ogni modifica (fuori Git)**: prima di qualsiasi modifica ai file di progetto, esegui `python .harnkit/scripts/backup.py --reason "<motivo>"`.
4. **Mai scripting inline — Script ingegnerizzati in `tmp/`**: crea sempre script temporanei in `tmp/` (parametrici, riutilizzabili, con `--help`/`Get-Help`) e promuovi quelli utili in `scripts/` a fine sessione.
5. **Consultare `docs/` prima di operare**: leggere la documentazione di progetto pertinente prima di modificare codice o configurazioni.
6. **Aggiornare `docs/` dopo scoperte**: mantenere allineata la documentazione di progetto seguendo i template strutturati.
7. **Mai inferire**: solo fatti verificati, dichiarare ipotesi come tali.

<!-- AI-KIT:START -->
> **Priorità**: Le regole del progetto fuori da questo blocco e `.harnkit/overrides.md` hanno sempre priorità sulle direttive HARNKIT predefinite sotto.

## Direttive operative HARNKIT (Obbligatorie — Standard Enterprise)

- **Correggi sempre i problemi rilevati** direttamente (chiedi conferma solo per azioni distruttive/irreversibili o analisi pure).
- **Backup prima delle modifiche**: `python .harnkit/scripts/backup.py --reason "<motivo>" --files <f1> <f2>` (ometti `--files` solo per refactor estesi; Web UI: `backup_web.py`).
- **Mai scripting inline**: no `python -c`/one-liner complessi; script parametrici e documentati (`--help`/`Get-Help`) in `tmp/`.
- **Mai commit/push/release/bump** senza autorizzazione esplicita dopo verifica cross-OS.
- **Observability**: script in `.harnkit/scripts/` DEVONO usare `ai_kit_log.py` (`run_logged`) per log NDJSON giornalieri (`~/.ai-kit-logs/`, mai segreti/PII; `harnkit observability`).
- **Secure by Design**: least privilege, validazione input/path traversal, zero segreti/PII (`secret_guard.py --pii`), nessuna chiamata `shell=True`, CSRF/Origin/Host/Content-Type + `127.0.0.1` per Web UI locali, query parametrizzate, default fail-closed.
- **Enterprise Gates**: test per ogni modifica/fix; dipendenze pinnate e auditate (lockfile + CVE/licenze); scritture atomiche, timeout espliciti, retry/backoff, locking; `harnkit ci-check` in CI.
- **Check versione (1° turno / inizio)**: `python ~/.agents/skills/harnkit/scripts/self_update.py --check --project . --ttl-hours 12` (Win: `$env:USERPROFILE\.agents\skills\harnkit\scripts\self_update.py`); se outdated, segnala versioni e proponi `harnkit update`.
- **CLI `/harnkit <cmd>`** (alias `/ai-kit`): esegui `~/.agents/skills/harnkit/scripts/ai_kit.py <cmd>` (dettagli: `harnkit help`).


## Memoria LTM & Documentazione Team (Driver obbligatorio)

- **Memoria locale personale**: `.harnkit/ltm/` (CLI `python .harnkit/ltm/bin/ltm.py`, Web UI `python .harnkit/ltm/bin/ltm_web.py`, vedi `.harnkit/docs/ltm-operations.md`).
- **Documentazione condivisa di team**: `docs/` con schema strutturato fisso (vedi `docs/README.md`).

### Inizio sessione ("SESSION START" / "INIZIO SESSIONE")
1. Esegui check versione sopra.
2. Leggi `.harnkit/ltm/runtime/last-recall.md` & `active-context.json` (o `ltm.py health/sessions`).
3. Leggi `docs/README.md` + `docs/` pertinenti.
4. Attiva regole (`correggi sempre`, backup, `tmp/`, Caveman) e riassumi contesto/next. Output caveman `full`.

### Fine sessione ("SESSION END" / "FINE SESSIONE")
1. Leggi `docs/` pertinenti (`decisions`, `lessons`, `architecture`, `runbook`).
2. Salva `[LOCAL]` (`ltm.py checkpoint` + `ltm.py regenerate`).
3. Conferma riepilogo `[SHARED]` (incl. eventuale `git commit/push` `docs/`); aggiorna template + `harnkit doc-merge` se sovrapposti.
4. Revisiona `tmp/` (promuovi o elimina); controlla backup vecchi (`backup.py --check-old --retention-days 7`) e **chiedi** prima di `--prune`.

## Caveman Mode (SEMPRE ATTIVO — `full`)
Inizia OGNI risposta utente con `🦴` (no turni solo-tool). Elimina articoli, riempitivi, convenevoli, hedging. Frammenti OK. NO prosa. Mantieni esatti termini/path/simboli/codice. Disattiva: `"stop caveman"` / `"normal mode"`.
<!-- AI-KIT:END -->

## Documentazione del progetto

- `docs/README.md`
- `docs/architecture.md`
- `docs/decisions.md`
- `docs/glossary.md`
- `docs/handoffs/README.md`
- `docs/lessons.md`
- `docs/runbook.md`
- `docs/security.md`
