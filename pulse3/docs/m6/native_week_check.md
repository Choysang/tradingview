# M6 native week check (2026-11-23..27)

| session | verdict | note |
|---|---|---|
| 2026-11-23 | ISSUES | quote_snapshots_60s final manifest source_complete=false (last flush 15:31:55, recorder exit 0 at 15:33) so batch6/fwdlog/batch7 undecided (batch7 exit 3); quotes rows 1.09M vs ~1.40M legacy (-22%, tencent only); news em.724 stopped 13:59 and ths.724 stopped 13:22 (ConnectTimeout x3); tape actionability exit 5 x17 in lunch break; ext and daily clean |
| 2026-11-25 | ISSUES | quote_snapshots_60s mv438 source_complete=false (last 15:31:57, recorder exit 0 15:33) so batch6-forward exit 3 and E077/E078 pending (same as 11-23/24); quotes rows 1.113M vs 1.41M legacy mean (-21%, tencent only, missed_hot 745); daily live-daily-universe exit 3 SOURCE UNREACHABLE WinError 10054, fusion-daily still on session 2026-11-20 so llm-live-decide not_ready and llm-live-track exit 3; ext push2his 0 rows (A50/CNH), rows -10%; news 1533 docs ok |
