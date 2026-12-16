# Walkthrough: bring your own data (Google Sheets, P6, MS Project)

Goal: a company can point Keystone at the files it already has, with no retyping.

## 1. Google Sheets (read)
- `connectors/sheets.py`: `SheetsClient`, two calls on the Sheets REST API. `read` fetches a range;
  `update_cells` writes single cells with `valueInputOption=RAW` (text is stored as typed, so nothing
  runs as a formula). It uses the shared `_http.call`, so a 401/403 becomes `ConnectorAuthError` and any
  other failure `ToolUnavailable`, like Gmail and Calendar.
- `importer.import_sheet(rows)`: turns the cells into the same dicts a CSV gives, then goes through the
  same `_log_columns`, `_log_tables` and validation. A sheet and the same data as a CSV give identical
  seed JSON and identical error messages. Google drops trailing empty cells, so short rows are padded.
- `keystone import --sheet <id> --range 'Submittals!A1:Z' --out seed.json`.

## 2. Permissions
`auth.py` adds the Sheets scope to the login. Tokens are now loaded with the scopes they were granted, so an
older token without Sheets still refreshes for Gmail and Calendar. Only the Sheets channel checks for the
scope; if it is missing the error tells you to run `keystone connect google --client-secrets <json>` again.

## 3. Write-back (`sheet_sync.py`, `keystone sheet-sync`)
- `recorded_facts` reads the run's ledger read-only (`story.load_run`): every `update_record` on a submittal
  that was executed or confirmed (those come only from verified vendor replies). The latest value of
  `promised_date` and `status` per submittal wins; each keeps its ledger seq.
- `plan_sync` finds each row by its id column and builds the cell changes for two columns, "Keystone promised
  date" and "Keystone status". Missing headings are created after the last used cell of the range, so no
  existing cell is ever overwritten. Only cells whose text differs are listed, so a second run writes nothing.
  A submittal with no recorded fact gets no cell (no fabrication). Duplicate ids are skipped with a note.
- Default is a dry run that prints `cell <- value (submittal field, ledger seq N)`; `--apply` writes in one batch.

## 4. Schedules (`schedule_import.py`)
- `read_xer`: P6 tab-delimited file (`%T` table, `%F` fields, `%R` rows). Tasks from TASK, links from TASKPRED.
  Activity id = task code. Duration = target hours (else remaining hours) / 8, rounded up.
- `read_msp_xml`: `Tasks/Task`, summary rows skipped, `PredecessorLink`. Activity id = `T<UID>` (UID is stable
  when rows move; ID and WBS are not). Files with DOCTYPE/ENTITY are refused (XML entity attacks).
- Our CPM only knows finish-to-start with no lag. Any other link is **refused and listed**, because turning it
  into finish-to-start would silently change float, which decides which submittals are at risk. Links to
  unknown (or summary) tasks and cycles are refused too (cycles via `cpm.compute`).
- `keystone import log.csv --schedule plan.xer`: each submittal's "Needed for" column must name an activity;
  bad ones are listed. Without `--schedule`, that column is ignored and reported as not used.

Tests: `tests/connectors/test_sheets.py`, `tests/test_sheet_sync.py`, `tests/test_schedule_import.py`
(fake Sheets via `httpx.MockTransport`, fictional plans in `tests/fixtures/`). No live Google test was run.
