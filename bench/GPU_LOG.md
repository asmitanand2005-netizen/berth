# GPU hours

Every T4 session, from the switch to the T4 until the switch back. The Studio bills all of it.

| Date | Start (UTC) | End (UTC) | Hours | Used for |
| --- | --- | --- | ---: | --- |
| 2026-12-25 | 17:37 (about) | 19:08 (about) | 1.5 (about) | M5, runbook steps 1 to 6 |
| 2026-12-28 | 07:29 (T4 machine booted) | 10:24 (CPU machine booted) | 2.9 (about) | M5, second session: runbook steps 1, 4, 6, 7 and the fallback at 1 |
| 2026-12-28 | 12:10 (T4 machine booted) | 18:39 (CPU machine booted) | 6.5 (estimate) | M6 part B: 5 cold starts, throughput at 1, 2, 4 and 8 |
| 2026-12-29 | 07:26 (T4 machine booted) | open: add the boot of the CPU machine | open | M6 part C, session 1: changes 1 to 3, 5 cold starts each for 2 and 3, 8 clients three times |

M5 used about 4.4 of its 8 T4-hours. The times come from the machines' clocks, not from the bill.
In the second session the last test result was committed at 10:12 and the notes at 10:13. The CPU
machine booted at 10:24:20, so the hours include the switch back.

The third session is an estimate. The work was pushed at 13:43, the owner still saw the T4 with `nvidia-smi` at
17:25, and the CPU machine booted at 18:39. Measuring took about 1.6 of the 6.5 hours, the rest was idle. That is
over the 3 hours planned for Part B. All sessions together: about 10.9 hours, 6.5 of them for M6.

In the fourth session the last measurement ended at 10:56, 3.5 hours after the boot. The machine was busy until then.
The hours are filled in after the switch back, from the boot of the CPU machine.
