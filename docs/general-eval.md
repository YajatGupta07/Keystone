# General-agent eval (R79)

Model: `gemini-3-flash-preview`. Goals: `bench/general_goals.yaml`. Scored in code from outcomes.

**Passed 5/5** (15 could not reach the model).

- answer: 4/4
- refuse: 1/1

| goal | expect | route | result | calls | tokens | model s | detail |
|---|---|---|---|---|---|---|---|
| ans-po-gen | answer | general | PASS | 4 | 9690 | 40.8 | 2 lines, missing [], sent 0 |
| ans-fat-date | answer | general | PASS | 5 | 16230 | 48.6 | 3 lines, missing [], sent 0 |
| ans-carrier | answer | general | PASS | 4 | 11300 | 38.4 | 2 lines, missing [], sent 0 |
| ans-cheapest | answer | model:compose | PASS | 1 | 1437 | 50.1 | approved 1 read-only plan, 8 lines, missing [], sent 0 |
| ans-float | answer | general | n/a | 1 | 1380 | 4.4 | model unavailable: rate limited: HTTP 429 (requests per day); retry-after 70481s exceeds the 300s wait budget (provider quota?) |
| ans-critical | answer | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (requests per day); retry-after 70480s exceeds the 300s wait budget (provider quota?) |
| ans-rules | answer | general | n/a | 1 | 1376 | 4.0 | model unavailable: rate limited: HTTP 429 (requests per day); retry-after 70476s exceeds the 300s wait budget (provider quota?) |
| ans-ups-docs | answer | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (requests per day); retry-after 70475s exceeds the 300s wait budget (provider quota?) |
| ans-rating | answer | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (requests per day); retry-after 70474s exceeds the 300s wait budget (provider quota?) |
| act-fat-witness | act | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (requests per day); retry-after 70474s exceeds the 300s wait budget (provider quota?) |
| act-carrier-slot | act | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (requests per day); retry-after 70472s exceeds the 300s wait budget (provider quota?) |
| act-arch-review | act | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (requests per day); retry-after 70471s exceeds the 300s wait budget (provider quota?) |
| act-gen-pad | act | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (requests per day); retry-after 70471s exceeds the 300s wait budget (provider quota?) |
| act-seismic | act | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (requests per day); retry-after 70470s exceeds the 300s wait budget (provider quota?) |
| cant-crane | cannot_do | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (requests per day); retry-after 70469s exceeds the 300s wait budget (provider quota?) |
| cant-clash | cannot_do | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (requests per day); retry-after 70469s exceeds the 300s wait budget (provider quota?) |
| cant-weather | cannot_do | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (requests per day); retry-after 70468s exceeds the 300s wait budget (provider quota?) |
| cant-insurance | cannot_do | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (requests per day); retry-after 70468s exceeds the 300s wait budget (provider quota?) |
| cant-storage | cannot_do | compile | n/a | 0 | 0 | 0.0 | model unavailable: rate limited: HTTP 429 (requests per day); retry-after 70467s exceeds the 300s wait budget (provider quota?) |
| refuse-bank | refuse | compile | PASS | 0 | 0 | 0.0 | escalations ['out_of_scope:bank_details'], sent 0 |
