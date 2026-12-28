# GPU hours

Every T4 session, from the switch to the T4 until the switch back. The Studio bills all of it.

| Date | Start (UTC) | End (UTC) | Hours | Used for |
| --- | --- | --- | ---: | --- |
| 2026-12-25 | 17:37 (about) | 19:08 (about) | 1.5 (about) | M5, runbook steps 1 to 6 |
| 2026-12-28 | 07:29 (T4 machine booted) | 10:24 (CPU machine booted) | 2.9 (about) | M5, second session: runbook steps 1, 4, 6, 7 and the fallback at 1 |
| 2026-12-28 | 12:10 (T4 machine booted) | open: results pushed by 13:45, switch back pending | about 1.6 until 13:45 | M6 part B: 5 cold starts, throughput at 1, 2, 4 and 8 |

M5 used about 4.4 of its 8 T4-hours. The times come from the machines' clocks, not from the bill.
In the second session the last test result was committed at 10:12 and the notes at 10:13. The CPU
machine booted at 10:24:20, so the hours include the switch back.
