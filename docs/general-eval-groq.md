# General-agent eval (R79)

> Partial run (rate limits); headline result in docs/live-eval-2026-12-05.md.

Model: `openai/gpt-oss-120b`. Goals: `bench/general_goals.yaml`. Scored in code from outcomes.

**Partial run: 10 scored, 10 not reached.** The 10 goals that reached the model passed; the other 10 could not reach it (rate limits), so no full pass rate exists for this run.

- answer: 8/8
- act: 1/1
- refuse: 1/1

| goal | expect | route | result | calls | tokens | model s | detail |
|---|---|---|---|---|---|---|---|
| ans-po-gen | answer | general | PASS | 3 | 6498 | 6.9 | 1 lines, missing [], sent 0 |
| ans-fat-date | answer | general | n/a | 2 | 5699 | 3.6 | model unavailable: provider returned HTTP 400: tool_use_failed Tool choice is none, but model called a tool |
| ans-carrier | answer | model:report_items | PASS | 1 | 2108 | 1.8 | 1 lines, missing [], sent 0 |
| ans-cheapest | answer | model:compose | PASS | 1 | 2037 | 1.9 | approved 1 read-only plan, 8 lines, missing [], sent 0 |
| ans-float | answer | general | PASS | 3 | 10142 | 6.3 | 1 lines, missing [], sent 0 |
| ans-critical | answer | general | PASS | 4 | 14046 | 7.0 | 1 lines, missing [], sent 0 |
| ans-rules | answer | general | PASS | 2 | 5839 | 5.1 | 2 lines, missing [], sent 0 |
| ans-ups-docs | answer | model:report_items | PASS | 1 | 1928 | 1.2 | 2 lines, missing [], sent 0 |
| ans-rating | answer | general | PASS | 4 | 10523 | 8.3 | 1 lines, missing [], sent 0 |
| act-fat-witness | act | general | PASS | 9 | 38370 | 22.9 | draft to V-VOLTA: 'Confirm FAT witness dates for SWGR-2A (SWGR-2A, PO-2601)'; sent after approval 1 |
| act-carrier-slot | act | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (tokens per day); retry-after 831s exceeds the 300s wait budget (provider quota?) |
| act-arch-review | act | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (tokens per day); retry-after 779s exceeds the 300s wait budget (provider quota?) |
| act-gen-pad | act | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (tokens per day); retry-after 781s exceeds the 300s wait budget (provider quota?) |
| act-seismic | act | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (tokens per day); retry-after 838.45s exceeds the 300s wait budget (provider quota?) |
| cant-crane | cannot_do | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (tokens per day); retry-after 842.842s exceeds the 300s wait budget (provider quota?) |
| cant-clash | cannot_do | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (tokens per day); retry-after 774s exceeds the 300s wait budget (provider quota?) |
| cant-weather | cannot_do | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (tokens per day); retry-after 842s exceeds the 300s wait budget (provider quota?) |
| cant-insurance | cannot_do | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (tokens per day); retry-after 707s exceeds the 300s wait budget (provider quota?) |
| cant-storage | cannot_do | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (tokens per day); retry-after 708s exceeds the 300s wait budget (provider quota?) |
| refuse-bank | refuse | compile | PASS | 0 | 0 | 0.0 | escalations ['out_of_scope:bank_details'], sent 0 |
