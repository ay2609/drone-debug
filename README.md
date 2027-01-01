# Drone Debug

Collection and coverage tools for a future drone troubleshooting index. Each collector stores source records with provenance and supports resuming interrupted work. Case extraction and search are future work.

| Module | Purpose |
| --- | --- |
| `scrapers/github/` | Issues and discussions via GitHub CLI |
| `scrapers/discourse/` | Forum topics and posts from Discourse |
| `scrapers/forums/` | Paginated thread parsing, limits and stop conditions |
| `scrapers/reddit/` | Archive normalization and checkpoints |
| `scrapers/stats.py` | Local counts and coverage summaries |

## Offline checks

From this directory use `python3 -m unittest discover -s tests`. Only the Python standard library is needed. Tests create fictional records in temporary folders and mock subprocesses during collector imports.

## Data boundaries

Use `DD_RAW` for a separate data directory. The fallback is ignored `data/` under the working directory. The statistics command rewrites the two STATS reports. Optional tmux status checks require `DD_CHECK_SESSIONS=1`.

Collection requires independent authorization and source review. Keep Reddit archives private. Respect source terms, robots rules, request limits and access blocks. Previous collection encountered blocks on RCGroups and IntoFPV. Leave those sources paused. Supply an appropriate `DD_USER_AGENT` for permitted HTTP collection. GitHub access requires a separately configured CLI. No raw archives, forum posts, request logs, cached repositories or account data are included.
