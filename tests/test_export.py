from keystone_agent.export import _flat


def test_csv_cells_that_start_like_formulas_are_escaped_but_empty_stays_empty():
    row = _flat({"record": "x", "subject": "=1+1", "to_party": "", "key": "\tcmd", "approver": "\rx"})
    assert row["subject"] == "'=1+1" and row["key"] == "'\tcmd" and row["approver"] == "'\rx"
    assert row["to_party"] == ""
