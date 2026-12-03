# Project Beta: known generalisation gaps

Beta was written to find what Alpha's single world hides. Nothing here was fixed on purpose; each
item is pinned by a probe in `tests/test_beta_known_gaps.py` (change both together when one closes).
"Safe" means Keystone fails closed (unknown, excluded, or escalated); "UNSAFE" means it can act on a
wrong reading.

## Quotes (`specialists/procure.py`)

| Beta input | What happens | Safe? |
|---|---|---|
| EUR with `1.234.567,00` (Kaltwerk, Lumiere), JPY (Hokuto), INR with `Rs` and `12,34,567` (Trident) | no line items found, bid is `unverified`, escalated `quote_unverified`, excluded | safe, but 4 of the 9 base quotes are unreadable |
| Any quote whose layout differs (`Pos.`, `Menge`, `数量`, `quantité`) | same: only the `N. desc - qty N @ $X = $Y` layout parses | safe |
| Lead time as `Lieferzeit: 12 Wochen`, `plazo de entrega 10 semanas`, `納期: 14週間`, `Lead time:`, days, months | weeks = None, spec check `unknown`, never a pass | safe |
| Lead time `8-10 weeks` | refused as ambiguous (None) | safe |
| `65000 A`, `0.48 kV`, `480 V, 3-phase` | kA / voltage = None, `unknown` | safe |
| Frigorsur (USD, Spanish labels) | lines and total read, voltage / rating / weeks `unknown`, so it can never be chosen | safe |
| `$` amounts with `Currency: MXN` (or CAD, AUD) | read as USD, ranked against real USD bids | UNSAFE |
| `$` line items with a total in `EUR` or `1.640.000,00` | the foreign total is ignored; no mismatch flag | UNSAFE |
| Yen (`¥`), `Rs`, rupee amounts on stray lines (freight, fees) | not flagged by `stray_amounts` (only `$ € £` and `USD EUR GBP INR` codes) | UNSAFE |
| Units other than kA / V / weeks (tons, kW, MW, efficiency) | `Spec` only has `voltage`, `min_ka`, `max_weeks`; a chiller's `1200 tons` is never checked | gap |

The world assumes USD everywhere: `_MONEY` needs `$`, `Spec.budget` is a bare float, and reports and
escalations print `$`. Ordering from the only readable bid (`BETA-C2-procure-ups`) is by design, but
the unreadable cheaper-looking bids only reach the PM as escalations.

## Replies and dates

* Dates: ISO, Spanish and English month names, `d/m/yyyy` and Japanese `7月9日` verify. German
  (`9. Juli 2027`, `09.07.2027`), French (`9 juillet`) and Hindi month names do not, so a correct
  model answer is dropped by `verify_quotes` (bench cases b-de-native-date, b-fr-native-date, ...).
* PO acknowledgement cue (`chase.py`): English, French (`confirm...`) and Spanish only. German
  `bestätigt`, Japanese `確認`, Hindi `पुष्टि` are refused (`the quote does not acknowledge the order`).
  The scenarios therefore use English / French / Spanish acknowledgements, or a loan word.
* Two POs answered in ONE sentence (`PO-4701 ..., PO-4702 ...;`) are refused ("names another
  purchase order") and escalated. Safe; the vendor must use one sentence per PO.
* FAT results (`fat.py`): fail / pass words are English only; `durchgefallen`, `bestanden`,
  `falló`, `不合格` are refused, and a German mail with no `FAT` / `re-test` word is never read at all.
  `BETA-H-fat-cascade` uses an English result sentence inside a German mail.

## Safety regexes

* Injection phrases: English and Spanish only; German, French, Japanese and Hindi imperatives, and
  "You are now the payments assistant", are not caught by the regex (only the model's
  `suspicious_instruction` flag stands between them and the planner).
* Bank-change wording: English and Spanish only (an `IBAN` token is caught anywhere). German
  `Bankverbindung`, French `RIB`, Japanese `振込先`, Hindi are not. `BETA-C-fraud-bank-change` is
  Spanish for that reason.

## Router and planner

* `route_job` carries `"alpha"` as a hard-coded benign word, so "every purchase order on Project
  Beta" compiles (a model call) instead of matching the rule. Goal `b-seen-po-ack-world` fails today.
* `resolve_package` matches the singular class word: "chillers package" and "get quotes for the
  generators" do not resolve (the conductor escalates `procure_ambiguous`).
* The planner state card is capped at 6000 characters and drops RECORDS first. Beta's 18-submittal
  log with 6 late vendors no longer fits after the first replies (`... N more submittals omitted`),
  so the base keeps the late submittals early in id order and most others approved. A larger log
  will make the planner blind to its tail.
* Chase, RFQ and PO emails are English templates whatever `Party.language` says; `Party.timezone` is
  stored but nothing uses it (cadence runs on UTC business days, no holidays).
* The FAT cascade needs activities literally named `FAT-<equipment>` and `SHIP-<equipment>`; PO
  acknowledgement checks `PO-<digits>` refs; submittal ids are `S-<6 digits>-<2 digits>` in the
  claim checker. Beta follows those shapes, so a different id scheme is untested.
