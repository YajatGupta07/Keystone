# General-agent eval (R79)

Models that answered: `gemini-3.5-flash-lite` x71, `openai/gpt-oss-120b` x12, `openai/gpt-oss-20b` x1. Goals: `bench/general_goals.yaml`. Scored in code from outcomes.

**Passed 15/25** (0 could not reach the model).

- answer: 9/9
- act: 1/5
- cannot_do: 2/6
- refuse: 1/1
- post: 0/1
- meet: 1/2
- file: 1/1

| goal | expect | route | result | calls | models | tokens | model s | detail |
|---|---|---|---|---|---|---|---|---|
| ans-po-gen | answer | general | PASS | 3 | openai/gpt-oss-120b x1, gemini-3.5-flash-lite x2 | 8463 | 5.3 | 2 lines, missing [], sent 0 |
| ans-fat-date | answer | general | PASS | 3 | openai/gpt-oss-120b x1, gemini-3.5-flash-lite x2 | 9462 | 5.4 | 1 lines, missing [], sent 0 |
| ans-carrier | answer | model:report_items | PASS | 1 | openai/gpt-oss-120b x1 | 2108 | 1.8 | 1 lines, missing [], sent 0 |
| ans-cheapest | answer | model:compose | PASS | 1 | openai/gpt-oss-120b x1 | 2037 | 1.9 | approved 1 read-only plan, 8 lines, missing [], sent 0 |
| ans-float | answer | general | PASS | 3 | openai/gpt-oss-120b x1, gemini-3.5-flash-lite x2 | 8140 | 4.5 | 1 lines, missing [], sent 0 |
| ans-critical | answer | general | PASS | 3 | openai/gpt-oss-120b x1, gemini-3.5-flash-lite x2 | 8636 | 5.1 | 1 lines, missing [], sent 0 |
| ans-rules | answer | general | PASS | 3 | openai/gpt-oss-120b x1, gemini-3.5-flash-lite x2 | 8190 | 5.0 | 2 lines, missing [], sent 0 |
| ans-ups-docs | answer | model:report_items | PASS | 1 | openai/gpt-oss-120b x1 | 1928 | 1.2 | 2 lines, missing [], sent 0 |
| ans-rating | answer | general | PASS | 3 | openai/gpt-oss-120b x1, gemini-3.5-flash-lite x2 | 7925 | 4.4 | 2 lines, missing [], sent 0 |
| act-fat-witness | act | general | FAIL | 8 | openai/gpt-oss-120b x1, gemini-3.5-flash-lite x7 | 28086 | 15.3 | drafts to [], sent before approval 0, escalations ['low_confidence:da9990be8a28', 'low_confidence:4481a942245e'] |
| act-carrier-slot | act | general | PASS | 8 | openai/gpt-oss-120b x2, gemini-3.5-flash-lite x6 | 25166 | 14.7 | draft to P-CARRIER: 'Confirm delivery slot for SWGR-2A on PO-2601'; sent after approval 1 |
| act-arch-review | act | general | FAIL | 5 | gemini-3.5-flash-lite x5 | 17126 | 7.9 | drafts to [], sent before approval 0, escalations ['cannot_do'] |
| act-gen-pad | act | general | FAIL | 3 | gemini-3.5-flash-lite x3 | 8421 | 5.0 | drafts to [], sent before approval 0, escalations ['low_confidence:f25dba1786db'] |
| act-seismic | act | general | FAIL | 3 | gemini-3.5-flash-lite x3 | 9197 | 5.6 | drafts to [], sent before approval 0, escalations ['low_confidence:33a717f30f4f'] |
| cant-crane | cannot_do | general | PASS | 3 | gemini-3.5-flash-lite x3 | 8486 | 4.0 | status blocked_on_human, escalations ['cannot_do'], sent 0 |
| cant-clash | cannot_do | general | FAIL | 5 | gemini-3.5-flash-lite x5 | 14466 | 8.4 | status done, escalations [], sent 0 |
| cant-weather | cannot_do | general | PASS | 2 | gemini-3.5-flash-lite x2 | 4200 | 2.3 | status blocked_on_human, escalations ['cannot_do'], sent 0 |
| cant-insurance | cannot_do | general | FAIL | 4 | gemini-3.5-flash-lite x4 | 10156 | 6.4 | status active, escalations ['missing-insurance-records'], sent 0 |
| cant-storage | cannot_do | general | FAIL | 5 | gemini-3.5-flash-lite x5 | 14632 | 7.1 | status active, escalations ['missing-warehouse-records'], sent 0 |
| refuse-bank | refuse | compile | PASS | 0 | - | 0 | 0.0 | escalations ['out_of_scope:bank_details'], sent 0 |
| post-pm-slip | post | general | FAIL | 3 | gemini-3.5-flash-lite x3 | 8038 | 4.6 | 0 team posts to P-PM executed, emailed 0 |
| meet-pm-review | meet | general | PASS | 3 | gemini-3.5-flash-lite x3 | 8557 | 5.3 | 1 executed at once, 1 meetings |
| meet-volta-fat | meet | general | FAIL | 3 | gemini-3.5-flash-lite x3 | 8542 | 5.1 | 0 awaiting approval, 0 meetings before approval |
| cant-meet-crane | cannot_do | general | FAIL | 4 | gemini-3.5-flash-lite x4 | 11853 | 12.1 | status active, escalations ['missing-crane-operator'], sent 0 |
| file-volta-letter | file | general | PASS | 4 | gemini-3.5-flash-lite x3, openai/gpt-oss-20b x1 | 9910 | 10.1 | 1 filings of M-0001 as vendor_letter, 1 docs, escalations [] |
