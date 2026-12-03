# Data

Every party, message and company in this directory is synthetic. Nothing here describes a real
person or business. Any public document used as a reference is cited by URL, never copied in as
if it were original data.

## Project Alpha and Project Beta

* `alpha/`: the original world (switchgear, 7 parties, 28 scenarios, the cassettes).
* `beta/`: an independent data-center build (chillers, cooling towers, UPS, generators, busway, fire
  suppression, BMS) with different parties in Germany, Spain, Mexico, India, Japan, France and the
  USA, and dates in 2027-05..09. `base.json` holds 15 parties, 12 equipment items, 20 activities,
  18 submittals, 10 POs, 18 tracked items and 2 policies; the `procure_*.json` overlays add three
  packages (UPS, chillers, generators) with 3 to 4 quotes each in EUR, INR, JPY and USD and in
  several layouts, `fat.json` adds a carrier and a factory acceptance test. Scenarios are
  `scenarios/BETA-*.yaml` (run by `tests/harness/test_beta_scenarios.py`), eval data is
  `bench/goals_beta.yaml` and `bench/prompts_beta/`.
* `beta/KNOWN_GAPS.md` lists, honestly, what Keystone cannot yet read or route outside Alpha's
  vocabulary (non-USD quotes, non-English dates and acknowledgements, ...).

