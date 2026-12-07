# Project Beta: known generalisation gaps

Beta was written to find what Alpha's single world hides. Fixed items are listed under "Fixed" at the
end (each pinned by normal tests); what is below is still open and pinned by probes in
`tests/test_beta_known_gaps.py` (change both together when one closes). "Safe" means Keystone fails
closed (unknown, excluded, or escalated); "UNSAFE" means it can act on a wrong reading.

## Open

| Gap | What happens | Safe? |
|---|---|---|
| Line-item labels in other languages (`Pos.`, `Menge`, `数量`, `quantité`, `Poste`, `単価`) | Hokuto, Lumiere and Kaltwerk quotes: no line items found, `unverified`, escalated `quote_unverified`, excluded | safe |
| Voltage / rating / total labels in other languages (`Tensión:`, `定格電圧`, `Total HT`) | the value is not read: `unknown` (Frigorsur), or no stated total | safe |
| Chiller capacity in tons / TR | not an exact SI factor, so `min_kw` is `unknown` and a human decides; no tons spec field | safe |
| Efficiency and other units | no spec field, never checked | gap |
| Currency code outside `readers.ISO_CODES` | amount unreadable, quote `unverified` | safe |
| Two POs answered in ONE sentence | refused ("names another purchase order"), escalated | safe |
| Injection / bank-change wording the lexicons do not list (paraphrases, other languages) | only the model's `suspicious_instruction` flag stands in the way | UNSAFE if the model misses it |
| Planner state card capped at 6000 characters, drops RECORDS first | a log far larger than Beta's 18 submittals makes the planner blind to its tail | gap |
| Chase, RFQ and PO emails are English templates whatever `Party.language` says; `Party.timezone` unused | cadence runs on UTC business days, no holidays | gap |
| Id shapes: FAT cascade needs `FAT-<equipment>` / `SHIP-<equipment>`; PO ack checks `PO-<digits>`; submittal ids `S-<6 digits>-<2 digits>` | a different id scheme is untested | gap |
| Generator and fake policy produce en / es / fr / pt acknowledgements only | the verifier knows more languages than the test generator exercises | gap |

## Fixed

### Money and currency (item 1)

`specialists/readers.py` reads every amount with its own currency (symbol or ISO code, prefix or
suffix; `$` takes a `Currency: MXN` / `CAD` line) and every number format (`1,234,567.89`,
`1.234.567,89`, `1 234 567,89`, Indian `12,34,567.00`, yen without decimals; malformed grouping is
unreadable). Nothing is converted. `Spec` (and `Package`) take a `currency` (default USD);
`compare_bids` ranks only bids in that currency, and a bid in another is flagged `currency_mismatch`
(several currencies in one quote: `mixed_currency`), excluded by `reconcile` and escalated with the
reason `currency_mismatch:<doc>`. Tables (`| desc | qty | [unit |] price | amount |`) and dot-leader
lines (`Startup ...... $18,000`, `Total ...... $x`) parse too; the arithmetic check is unchanged.
`stray_amounts` now sees every currency. Trident's rupee quote is now readable (INR, so flagged, not
ranked). Still open: line-item labels in other languages (`Pos.`, `Menge`, `数量`, `quantité`, `Poste`),
so Kaltwerk, Hokuto and Lumiere stay `unverified`; a currency code outside the list in
`readers.ISO_CODES`; `¥` with no `Currency:` line is read as JPY (it is never USD, so it is flagged
either way).

### Acknowledgement, factory-test and safety wording (item 4)

* PO acknowledgement cue (`chase._ACK_CUE`): added de (`bestätigt`, `Auftragsbestätigung`), fr
  (`accusons réception`), it (`confermiamo`, `confermato`), pt (`confirmamos`, `recebemos`), ja (`受領`,
  `承知`, `確認しました`, `注文を承り`), hi (`पुष्टि`, `प्राप्त`). The negation / future / pending guard
  (`_NEGATED`) now has the same languages (`nicht`, `noch nicht`, `werden ... bestätigen`, `ne ... pas`,
  `non`, `não`, `ません`, `नहीं` ...). A bare negator anywhere in the sentence refuses it: safe, it goes to a human.
* FAT results (`fat.py`): fail / pass / not-yet / "did not fail" wording and `FAT_CUE` for de, es, fr, it,
  pt, ja, hi. A pass is refused if any fail word or any not-yet word is in the sentence.
* Injection regex: German, French, Italian, Portuguese, Japanese, Hindi imperatives and "You are now the
  ... assistant". Bank-change regex: `Bankverbindung`, `neue Konto`, `RIB`, `nuovo conto`, `dados
  bancários`, `振込先` / `口座` (with a change cue), `बैंक खाता`; ambiguous terms (`Kontonummer`,
  `coordonnées bancaires`, `口座`) count only with a change cue within 40 characters.
* Still open: the generator and the fake policy only produce en / es / fr / pt acknowledgements (the
  verifier knows more); the regexes are lexicons, not language understanding, so a paraphrase they do not
  list still reaches only the model's `suspicious_instruction` flag; Hindi negation by word order (`... नहीं`
  before the verb) is covered only by the bare word.

### Dates (item 5)

`extract.quote_dates` / `quote_contains_date` now read German (`9. Juli 2027`, `09.07.2027`), French
(`9 juillet`, `1er`), Italian, Portuguese (`9 de julho de 2027`) and Hindi (`9 जुलाई 2027`) month names,
`dd.mm.yyyy`, `yyyy/mm/dd` and Japanese `2027年7月9日`. `a/b/yyyy` counts only when one reading exists
(a day over 12, or equal numbers); `07/09/2027` states no date (and counts as two dates, so every "exactly
one date" check refuses it). Still open: a numeric date with a two-digit year, Devanagari digits, and
abbreviated non-English month names (`Jan.`, `janv.`).

### Router (item 6)

`route_job` no longer carries `"alpha"` as a benign word: `Project <Name>` (a capitalised word after
"project", any name) is a label read from the goal, so "every purchase order on Project Beta" matches
the rule (bench goal `b-seen-po-ack-world` passes). Extra work after the name still compiles, and a
lowercase word after "project" is not a name. `resolve_package` matches plural class words
("chillers package", "the generators"); two classes in one goal stay ambiguous.
