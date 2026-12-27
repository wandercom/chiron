# Worked Factory throughput report

This is a **fabricated** reporting example accompanying the
[Factory throughput operating guide](FACTORY-THROUGHPUT.md). Its purpose is to
make velocity, acceleration and jerk interpretable at a glance and expose
what cannot be concluded when the evidence is incomplete. It is not a
measurement from Factory, a pilot result, or a runtime capability.

## Read the completed-hour report

The following example uses one UTC hour per row, starting at 00:00. All counts
are invented unique meaningful merges. Four complete antecedent hours
provide measurement-only warmup; the first scored hour ends at 05:00.
Raw counts remain visible, including carry-in, independently of scored pilot
credit. Units are merges/hour (raw rate and V), merges/hour² (A) and
merges/hour³ (J).

| Hour ending (UTC) | Raw merges / hourly rate | V (trailing 3h) | A | J |
| --- | ---: | ---: | ---: | ---: |
| 01:00 | 3 | N/A | N/A | N/A |
| 02:00 | 6 | N/A | N/A | N/A |
| 03:00 | 9 | 6 | N/A | N/A |
| 04:00 | 12 | 9 | +3 | N/A |
| 05:00 | 18 | 13 | +4 | +1 |
| 06:00 | N/A | N/A | N/A | N/A |
| 07:00 | 20 | N/A | N/A | N/A |
| 08:00 | 22 | N/A | N/A | N/A |
| 09:00 | 24 | 22 | N/A | N/A |
| 10:00 | 26 | 24 | +2 | N/A |
| 11:00 | 25 | 25 | +1 | −1 |

At 05:00, raw production was 18 merges in the last hour but smoothed
velocity was 13/h: (9 + 12 + 18) / 3 = 13. The preceding V values were 6/h
and 9/h. Acceleration was 13 − 9 = +4/h²; the preceding acceleration was
9 − 6 = +3/h²; jerk was +4 − (+3) = +1/h³. They are different metrics,
not interchangeable counts.

At 06:00, assume the observations were incomplete. This is not a zero-merge
hour. The missing evidence breaks continuity: first V after the gap needs
three complete hours, A needs four and J needs five. At 11:00 the raw count
falls from 26 to 25, while smoothed V rises from 24 to 25. Acceleration is
still positive but falling (jerk −1). The distinction matters: a slowing
increase is not the same as falling throughput.

Smooth only velocity. The trailing average makes the current rate readable
at a glance despite bursty merges. Acceleration and jerk are consecutive
hourly differences of that same series, with no additional smoothing.

Jerk can flag a slowdown before either rate falls. In a separate five-hour
sequence, raw merges rise through 9, 15, 18, 24, and 27. The three available
velocity readings rise through 14, 19, and 23 PR/h. Acceleration drops
from +5 to +4 PR/h², so jerk is −1 PR/h³ even while raw output and smoothed
velocity are both rising. Use that early signal to inspect ready work,
review wait, CI, and actual staffing. It is not a dispatch instruction and
does not change which raw outcomes earn pilot credit.

## Separate stall attention from the derivative report

The 05:00 hour can be broken into four complete 15-minute bins:

| UTC interval | Meaningful merges | Hourly-equivalent rate |
| --- | ---: | ---: |
| 04:00–04:15 | 0 | 0/h |
| 04:15–04:30 | 5 | 20/h |
| 04:30–04:45 | 7 | 28/h |
| 04:45–05:00 | 6 | 24/h |

The hour has 0 + 5 + 7 + 6 = 18 merges, not 24 (the last bin's extrapolated
rate). The zero-completion bin warrants inspecting actual progress evidence,
review wait and occupied slots against the 15-minute attention rule. It does
not by itself prove engineers were idle: completed outcomes can arrive unevenly.
Do not substitute these hourly-equivalent rates for the completed-hour V/A/J.

## Separate source progress, pilot credit and actual delivery

For this fabricated 05:00 row assume one fully staffed engineer, 18 raw
meaningful merges, three of those outcomes with work beginning before the
scored window, and 12 separately evidenced deliveries. Assume all other 15
merges have independently evidenced work starts within the scored window.
A status report could say:

- **18 raw merges/h; V 13/h; A +4/h²; J +1/h³.**
- **15 eligible scored merges/h:** 18 raw minus 3 carry-in. The hourly
  20-per-engineer pilot target is not met. The 30 raw warmup merges across
  the preceding four hours receive no pilot credit.
- **12 delivered outcomes:** separate evidence of user-visible acceptance or
  actual published artifacts, not inferred from merges. Without exact outcome
  correspondence, 12/18 is not a delivery conversion rate.
- **Attention:** inspect the initial zero-completion bin and the actual
  review, queue and delivery evidence; no owner action, worker idleness or
  delivery forecast can be inferred from this count alone.

The gap in the next hour prevents claiming a successful sustained window
from this example. Three separately measured complete pilot windows must
satisfy the hourly thresholds and the other evidence/quality conditions in the
operating guide. The figures above deliberately demonstrate interpretation;
they do not establish real throughput or pilot acceptance.
