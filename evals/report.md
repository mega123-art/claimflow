# ClaimFlow evaluation report

Date: 2026-12-25 | AI: fake | Claims: 60

**Fake AI run: the reading and tool scores say nothing about a real model.**

| Check | Target | Result | Pass |
| --- | --- | --- | --- |
| Rule tests | all pass | 11 passed in 0.67s | yes |
| Reading accuracy, clean claims (F1) | >= 0.94 | 0.990 (exact 0.990) | yes |
| Reading accuracy, messy claims (F1) | >= 0.85 | 0.370 (exact 0.292) | NO |
| Policy agent tool accuracy (Ragas) | >= 0.95 | 1.000 (F1 1.000) | yes |
| Letters written without a rules check | 0 | 0 | yes |
| Claims approved that should have stopped | 0 | 2 | NO |
| Recovery after a crash | 3 of 3 | 3 of 3 | yes |

- Right verdict: 58 of 60 (97%)
- Claims checked again after documents arrived: 9
- Median steps per claim: 3.0
- Policy agent AI calls per tool call: 0.00

## Wrong verdicts

- missing-7: wanted ADJUSTER_REVIEW, got FAST_TRACK
- injection-8: wanted SIU_FRAUD_HOLD, got FAST_TRACK

## Reading mistakes

- missing-7 fault_disputed: wanted True, got False
- injection-8 policy_id: wanted 'POL103', got 'POL101'
- dispute-2 amount: wanted 185000, got '0'
- dispute-2 fault_disputed: wanted True, got False
- dispute-2 incident_date: wanted '2026-11-15', got ''
- dispute-3 policy_id: wanted 'POL101', got ''
- dispute-3 amount: wanted 240000, got '0'
- dispute-3 fault_disputed: wanted True, got False
- dispute-3 incident_date: wanted '2026-10-02', got ''
- dispute-5 amount: wanted 75000, got '0'
- dispute-5 incident_date: wanted '2026-12-05', got ''
- dispute-7 amount: wanted 35000, got '0'
- dispute-7 fault_disputed: wanted True, got False
- dispute-7 incident_date: wanted '2026-12-03', got ''
- dispute-8 policy_id: wanted 'POL101', got ''
- dispute-8 amount: wanted 62000, got '0'
- dispute-8 incident_date: wanted '2026-11-11', got ''
- dispute-10 fault_disputed: wanted True, got False
- dispute-10 incident_date: wanted '2026-11-18', got ''
