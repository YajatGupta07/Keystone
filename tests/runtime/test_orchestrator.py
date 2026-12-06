"""R69 O1: the cascade orchestrator. Pure over stub entries: no engine, no model."""

from keystone_agent.runtime.orchestrator import REGISTRY, CascadeCtx, Entry, cascade


def entry(name, consumes, produces, out):
    """A stub: returns ``out(ctx)`` (a dict of produced fields); its verifier always agrees."""
    return Entry(
        name=name,
        rule=f"rule of {name}",
        consumes=frozenset(consumes),
        produces=frozenset(produces),
        run=lambda ctx: out(ctx),
        verifier=lambda ctx, output: (True, "ok"),
    )


def ctx_with(values):
    logged = []

    def log(call):
        logged.append(call)
        return 100 + len(logged)  # the seq the ledger would give

    return CascadeCtx(cascade_id="CAS-1", trigger_seq=7, values=dict(values), log=log), logged


def test_registry_names_and_order():
    assert [e.name for e in REGISTRY] == [
        "fat_apply", "fat_file_report", "slip_impact", "schedule_apply", "ship_release_check",
        "delivery_reconfirm", "retest_meeting", "pm_alert",
    ]
    produced = set().union(*(e.produces for e in REGISTRY))
    assert all(e.consumes <= produced | {"fat_report"} for e in REGISTRY)  # no dangling input


def test_entries_run_when_their_input_changed_in_registry_order_and_chain():
    reg = [
        entry("c", {"y"}, {"z"}, lambda c: {"z": c.values["y"] + 1}),
        entry("a", {"x"}, {"y"}, lambda c: {"y": c.values["x"] + 1}),
        entry("b", {"x"}, {"w"}, lambda c: {"w": 0}),
    ]
    ctx, logged = ctx_with({"x": 1})
    result = cascade(ctx, reg, changed={"x"})
    assert [c.name for c in logged] == ["a", "b", "c"]  # round 1 in registry order, then round 2
    assert result.values == {"x": 1, "y": 2, "w": 0, "z": 3} and result.limit is None
    assert [c.depth for c in logged] == [1, 1, 2]


def test_each_call_names_its_cause_by_parent_seq():
    reg = [entry("a", {"x"}, {"y"}, lambda c: {"y": 1}), entry("b", {"y"}, {"z"}, lambda c: {"z": 1})]
    ctx, logged = ctx_with({"x": 0})
    cascade(ctx, reg, changed={"x"})
    assert [c.parent_seq for c in logged] == [7, 101]  # the trigger event, then call a's seq


def test_an_entry_that_changes_nothing_ends_the_cascade():
    reg = [entry("a", {"x"}, {"y"}, lambda c: {"y": 1}), entry("b", {"y"}, {"x"}, lambda c: {})]
    ctx, logged = ctx_with({"x": 0})
    result = cascade(ctx, reg, changed={"x"})
    assert [c.name for c in logged] == ["a", "b"] and result.limit is None


def test_a_rejected_output_is_logged_and_changes_nothing():
    bad = Entry("a", "r", frozenset({"x"}), frozenset({"y"}), lambda c: {"y": 1},
                lambda c, o: (False, "no"))
    ctx, logged = ctx_with({"x": 0})
    result = cascade(ctx, [bad, entry("b", {"y"}, {"z"}, lambda c: {"z": 1})], changed={"x"})
    assert [(c.name, c.verdict) for c in logged] == [("a", "rejected")]
    assert "y" not in result.values


def test_an_entry_may_only_set_the_fields_it_declares():
    sneaky = entry("a", {"x"}, {"y"}, lambda c: {"y": 1, "secret": 2})
    ctx, logged = ctx_with({"x": 0})
    result = cascade(ctx, [sneaky], changed={"x"})
    assert logged[0].verdict == "rejected" and "secret" not in result.values


def test_ping_pong_stops_when_a_field_is_set_twice():
    reg = [
        entry("a", {"x"}, {"y"}, lambda c: {"y": c.values["x"] + 1}),
        entry("b", {"y"}, {"x"}, lambda c: {"x": c.values["y"] + 1}),
    ]
    ctx, logged = ctx_with({"x": 0})
    result = cascade(ctx, reg, changed={"x"})
    assert result.limit == "field_set_twice:x"
    assert [c.name for c in logged] == ["a", "b"]  # b tried to set x again: nothing runs after
    assert result.values["x"] == 0  # and the second write was not applied


def test_depth_limit():
    reg = [entry(f"e{i}", {f"f{i}"}, {f"f{i + 1}"}, lambda c, i=i: {f"f{i + 1}": 1}) for i in range(9)]
    ctx, logged = ctx_with({})
    result = cascade(ctx, reg, changed={"f0"})
    assert result.limit == "depth" and len(logged) == 6  # depth <= 6


def test_call_limit_per_wake():
    reg = [entry(f"e{i}", {"x"}, {f"o{i}"}, lambda c, i=i: {f"o{i}": 1}) for i in range(20)]
    ctx, logged = ctx_with({})
    result = cascade(ctx, reg, changed={"x"})
    assert result.limit == "calls" and len(logged) == 12  # <= 12 calls
    ctx2, logged2 = ctx_with({})
    assert cascade(ctx2, reg, changed={"x"}, max_calls=3).limit == "calls" and len(logged2) == 3


def test_the_same_inputs_derive_the_same_call_sequence():
    def run():
        reg = [entry("a", {"x"}, {"y"}, lambda c: {"y": 5}), entry("b", {"y"}, {"z"}, lambda c: {"z": 6})]
        ctx, logged = ctx_with({"x": 1})
        cascade(ctx, reg, changed={"x"})
        return [(c.name, c.rule, c.output_sha256, c.verdict, c.parent_seq) for c in logged]

    assert run() == run()


def test_registry_entries_declare_schemas_and_list_as_tools():
    from keystone_agent.runtime.orchestrator import registry_tools

    tools = registry_tools()
    assert [t["name"] for t in tools] == [e.name for e in REGISTRY]
    for e, t in zip(REGISTRY, tools, strict=True):
        assert e.description and e.input_schema and e.output_schema
        assert set(e.consumes) <= set(t["inputSchema"]["properties"])
        assert set(e.produces) <= set(t["outputSchema"]["properties"])
        assert t["annotations"]["readOnlyHint"] is e.read_only and t["tier"] == e.tier in (0, 1, 2)
