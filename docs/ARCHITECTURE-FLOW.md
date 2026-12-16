# Keystone architecture flow

How data and control move through Keystone, part by part, with a diagram for each flow. Written for
someone new to the code. Words in **bold** are defined in the glossary of
[`KEYSTONE-FOR-EVERYONE.md`](KEYSTONE-FOR-EVERYONE.md). Diagrams use Mermaid (GitHub renders them).

State: `main`, 6 Dec 2026 (rulings up to R91).

---

## 1. The whole system on one page

```mermaid
flowchart TB
    subgraph Callers["Who gives Keystone work"]
        PM["Project manager<br/>(CLI: keystone job / run / demo)"]
        Amber["Amber or any AI agent<br/>(MCP client)"]
    end

    subgraph Interfaces["Doors in"]
        CLI["cli.py"]
        MCPK["MCP server: keystone<br/>start_job, approve, get_report, explain, sim_*"]
        MCPW["MCP server: alpha-world<br/>records, mail (read-only)"]
        MCPS["MCP server: specialists<br/>cpm_risk, compare_bids, ..."]
    end

    Host["host.py / harness/simulation.py<br/>holds the one simulation + job"]

    subgraph Runtime["Keystone runtime (src/keystone_agent/runtime)"]
        Router["Router<br/>jobspec.py + scope.py"]
        Engine["Engine: the wake loop<br/>engine.py"]
        Thinkers["Thinkers<br/>planner.py · general.py · procure.py · chase.py"]
        Trust["Trust layer<br/>claims · confidence · provenance · policy · freshness · explain"]
        Gate["Gate (tiers 0/1/2)<br/>gate.py"]
        Outbox["Outbox: intent → approval → execute → confirm<br/>outbox.py"]
        Ledger[("Ledger<br/>ledger.db, append-only")]
        Fold["fold() → JobState<br/>state.py"]
    end

    subgraph Spec["Specialists (deterministic or quarantined)"]
        CPM["cpm.py<br/>schedule risk"]
        EXT["extract.py<br/>reply reader + quote check"]
        PROC["find_vendors · compare_bids<br/>spec_check · reconcile"]
    end

    GW["LLM gateway<br/>llm/gateway.py + cassette.py"]
    Models["Groq gpt-oss-120b / 20b<br/>Gemini fallback · Ollama local"]

    subgraph World["Project Alpha world (simulated)"]
        Store[("world.db<br/>event-sourced records + mail")]
        NPC["Scripted vendors (npc.py)"]
        Clock["Virtual clock + faults<br/>harness/clock.py, faults.py"]
    end

    PM --> CLI --> Host
    Amber --> MCPK --> Host
    Amber --> MCPW --> Store
    Amber --> MCPS --> Spec
    Host --> Engine
    Engine --> Router
    Engine --> Thinkers
    Thinkers --> GW --> Models
    EXT --> GW
    Engine --> Spec
    Engine --> Trust
    Engine --> Gate --> Outbox --> Store
    Engine <--> Ledger
    Ledger --> Fold --> Engine
    Store --> NPC --> Store
    Clock --> Host
```

**Read it as:** a caller hands a goal to the **host**; the host wakes the **engine**; the engine
reads its **ledger**, asks thinkers and specialists, checks everything through the trust layer and
the **gate**, and changes the world only through the **outbox**. The world (records, mail, fake
vendors, clock) is a separate database Keystone reaches only through tools.

---

## 2. A job's life, start to finish

```mermaid
sequenceDiagram
    autonumber
    participant U as PM / Amber
    participant H as Host
    participant E as Engine
    participant L as Ledger
    participant W as World
    U->>H: start_job("Chase the late submittals ...")
    H->>E: wake(job, "start")
    E->>L: job_created, plan_proposed
    E->>L: intent: send_email to V-VOLTA (Tier 2)
    E-->>U: approval needed (list_approvals)
    U->>H: approve(id)
    H->>E: wake(job, "approval")
    E->>W: mail_send (idempotency key)
    E->>L: effect_executed, effect_confirmed
    Note over W: days pass on the virtual clock
    W-->>H: vendor reply arrives
    H->>E: wake(job, "inbound")
    E->>L: verified facts applied, risk recomputed
    Note over E: timers wake it for follow-ups and silence checks
    E-->>U: escalation: vendor silent (call / ask someone else / accept delay)
    E->>L: report (every line sourced), job done
    U->>H: get_report / explain(ref)
```

A job is never "running" between steps. It is a ledger plus a **next wake time**. Anything that
happens is one **wake**: start, inbound mail, a timer, an approval, or a restart.

---

## 3. Inside one wake (the heart of Keystone)

```mermaid
flowchart TD
    A([Wake: start / inbound / timer / approval / restart]) --> B[Fold the ledger into JobState]
    B --> C{Was the last wake cut off?<br/>no wake_end marker}
    C -- yes --> C1[Resume: re-submit open intents<br/>and the last decision]
    C -- no --> D
    C1 --> D[Reconcile: ask the world which<br/>in-flight actions already happened]
    D --> E[Read new mail]
    E --> F{Fraud signs?<br/>bank change, new contact}
    F -- yes --> F1[Freeze vendor, hide mail from planner,<br/>queue call-back, escalate]
    F -- no --> G[Extractor reads the reply<br/>quarantined LLM call]
    G --> H[Quote check: keep only facts whose<br/>quote is in the email verbatim]
    H --> I[Apply verified facts<br/>dates, firm/tentative, status]
    F1 --> J
    I --> J[CPM: recompute schedule risk]
    J --> K[Code-owned escalations<br/>vendor silent, reviewer silent]
    K --> R{Route of this job}
    R -- submittal planner --> P[Build state card → planner LLM → JSON decision]
    R -- general agent --> GA[Read-only tool rounds → decision]
    R -- procurement / FAT / playbook --> PL[Deterministic pipeline step]
    P --> V[Validate decision<br/>schema, ids, silence claims A10]
    GA --> V
    PL --> V
    V --> X[Each action: confidence → gate → outbox]
    V --> Y[Each escalation: normalise, dedupe]
    X --> Z{Done?}
    Y --> Z
    Z -- planner done --> RP[Report → claim check → engine lines A4]
    Z -- submittal path only, all resolved & planner only waited twice A13 --> RP
    Z -- not yet --> NW[Schedule next wake]
    RP --> END([wake_end])
    NW --> END
```

The A13 close (engine writes the report when every item is resolved and the planner only waited
twice) applies only on the submittal-planner path. The general agent, FAT, procurement and playbook
routes do not use it.

Each box is a step in `Engine._run` (`runtime/engine.py`). The order matters: facts are applied and
risk is computed **before** the model is asked, so the model plans on verified data; and every
model output is checked **after**, so nothing it says reaches the world unchecked.

---

## 4. Routing a goal

```mermaid
flowchart LR
    G([Goal text]) --> S{scope.py:<br/>pay / bank / legal / safety / design?}
    S -- yes --> REF[Refused before any model call]
    S -- no --> FAT{Names the factory test<br/>AND watch / track / monitor?}
    FAT -- yes --> FW[FAT watch]
    FAT -- no --> PR{Buy / order a package?}
    PR -- yes --> GC{Budget or date in goal?<br/>A2}
    GC -- clear --> CON[Procurement conductor<br/>goal values win]
    GC -- unclear --> ASK[Escalate: goal_constraint_unclear]
    GC -- none --> CON
    PR -- no --> Q{Question with no action verb?<br/>A5}
    Q -- yes --> GEN[General agent, read-only]
    Q -- no --> PB{Matches a playbook?}
    PB -- yes --> RUN[Playbook: chase items,<br/>PO acks, closeout docs]
    PB -- no --> SUB{About late submittals?}
    SUB -- yes --> PLAN[Submittal planner]
    SUB -- no --> GEN2[General agent<br/>act / ask / cannot_do]
```

Routing is plain word rules (`route_goal` in `runtime/jobspec.py`), not AI, so the same goal always
goes the same way.

---

## 5. One action through the gate and outbox (exactly once)

```mermaid
flowchart TD
    A[Action proposed<br/>e.g. send_email] --> K[Idempotency key =<br/>hash of what the action is]
    K --> C[Confidence computed<br/>confidence.py]
    C --> T{Below tier threshold?<br/>T1 0.6 · T2 0.75}
    T -- yes --> ESC1[Escalate: low_confidence]
    T -- no --> G{Gate checks}
    G -- already sent --> RED1[Logged as redundant A12]
    G -- site rule blocks --> PB{Only delays the engine's own<br/>follow-up, or vendor already escalated?<br/>A3 / A14}
    PB -- yes --> RED2[Logged as redundant]
    PB -- no --> ESC2[Escalate: gate:policy:RULE]
    G -- provenance: contact/bank/amount<br/>only seen in an email --> ESC3[Escalate: gate:provenance]
    G -- forbidden / wrong ball-in-court --> ESC4[Escalate with reason]
    G -- pass --> TIER{Tier}
    TIER -- 0/1 --> EX
    TIER -- 2 --> AP[intent written → approval_requested]
    AP --> H{Human approves?}
    H -- no --> REJ[Rejected, logged]
    H -- yes --> FR{Fresh? vendor wrote or<br/>record changed since asking}
    FR -- stale --> VOID[approval_stale → re-plan]
    FR -- fresh --> EX[Execute with key<br/>world dedupes on key]
    EX --> CF[effect_executed → effect_confirmed]
```

**Crash in the middle?** On the next wake, `Outbox.reconcile` asks the world whether an action with
that key already happened. If yes, it records "confirmed" without redoing it; if no, it retries with
the same key. The world refuses a second effect with a key it has seen. This is why the crash runs
send every email exactly once.

---

## 6. Reading a vendor reply (why dates can be trusted)

```mermaid
flowchart LR
    M[Inbound email] --> FG{Fraud guard}
    FG -- suspicious --> W[Withheld from planner<br/>vendor frozen, escalated]
    FG -- ok --> X[Extractor LLM<br/>JSON: date, firmness, quotes]
    X --> Q{Each field's quote<br/>appears in the email?}
    Q -- no --> D[Field dropped]
    Q -- yes --> H{Hedge words near the date?<br/>try, hope, tentatively}
    H -- yes --> TT[Marked tentative<br/>reconfirm scheduled]
    H -- no --> FF[Marked firm]
    TT --> AP[Engine applies:<br/>promised_date, status]
    FF --> AP
    AP --> CPM[CPM risk: arrival vs late start]
```

The model never writes a date or status directly (hard rule 7). It may only propose a note; dates
come from this verified path.

---

## 7. The report (why every line is true)

```mermaid
flowchart TD
    PL[Planner report lines<br/>each with evidence refs] --> CC[Claim check claims.py]
    EL[Engine lines A4<br/>promised dates, dated risks, deadlines] --> CC
    CC --> R1{Evidence resolves to a real<br/>message / record / computation?}
    R1 -- no --> DR[Dropped: no_evidence]
    R1 -- yes --> R2{Every date and id in the line<br/>appears in its evidence?}
    R2 -- no --> DR2[Dropped: ungrounded:token]
    R2 -- yes --> R3{Cites a withheld message?}
    R3 -- yes --> DR3[Dropped: withheld]
    R3 -- no --> KEEP[Kept, with confidence]
    KEEP --> OUT[Report event: lines + at_risk from CPM]
```

Engine lines are added per fact: if the model already stated a fact with its date, the engine does
not repeat it; if it left a reason or deadline out, the engine adds it.

---

## 8. A model call (gateway, keys, fallback, recording)

```mermaid
flowchart TD
    REQ[Prompt + JSON schema] --> MODE{Mode}
    MODE -- replay --> CAS[Look up cassette by prompt hash<br/>no network, no key]
    MODE -- live / record --> KEY[Pick a Groq key not cooling<br/>GROQ_API_KEYS rotation]
    KEY --> CALL[HTTP call]
    CALL -- 429 / 503 --> COOL[Cool that key for retry-after,<br/>try next key]
    COOL --> KEY
    CALL -- all keys out of quota --> FB{Profile has fallback?<br/>groq+gemini}
    FB -- yes --> GEM[Gemini call]
    FB -- no --> UN[LLMUnavailable: job waits, retries later]
    CALL -- 400 tool_use_failed A11 --> REP
    CALL -- ok --> VAL{Valid JSON for schema?}
    GEM --> VAL
    CAS --> VAL
    VAL -- no --> REP[Repair: ask again, max 2]
    REP --> CALL
    VAL -- yes --> REC[Record to cassette if recording;<br/>log tokens and model latency]
```

Latency counts model time only; free-tier waiting is excluded. Cost is printed only if prices with
a source URL are put in `[pricing]` in `keystone.toml`; otherwise "n/a (unpriced)".

---

## 9. Crash and restart

```mermaid
sequenceDiagram
    participant E as Engine (process 1)
    participant L as Ledger
    participant W as World
    participant E2 as Engine (process 2)
    E->>L: intent send_email #2 (key K)
    E->>W: mail_send(K)  ✓ sent
    Note over E: process killed here (--crash-at after_execute:send_email#2)
    E2->>L: fold: intent K executed? not confirmed
    E2->>W: was K applied?
    W-->>E2: yes, message M-0002
    E2->>L: effect_confirmed K (no second email)
    E2->>E2: continue the wake normally
```

---

## 10. Where each part lives

| Part | Files | One-line job |
|---|---|---|
| CLI | `cli.py` | commands: demo, run, job, story, serve, eval-general, bench-models |
| MCP | `mcp/keystone_server.py`, `world_server.py`, specialists server | tools for other agents |
| Host / simulation | `host.py`, `harness/simulation.py`, `clock.py`, `faults.py`, `inject.py` | one sim, one job; virtual time; injected faults and events |
| Router | `runtime/jobspec.py`, `runtime/scope.py` | which path a goal takes, or refuse |
| Engine | `runtime/engine.py` | the wake loop and every engine-owned rule |
| Planner | `runtime/planner.py`, `runtime/prompts/` | state card + decision prompt |
| General agent | `runtime/general.py` | read-only tool rounds, then act / ask / cannot_do |
| Procurement | `runtime/procure.py`, `specialists/` | conductor pipeline, goal budget/date |
| Chase runner | `runtime/chase.py` | tracked-item chasing (PO acks, closeout docs) |
| Trust layer | `runtime/claims.py`, `confidence.py`, `provenance.py`, `policy.py`, `freshness.py`, `explain.py` | the checkers |
| Gate / outbox | `runtime/gate.py`, `runtime/outbox.py` | tiers, keys, approval, execute, reconcile |
| Ledger / state | `runtime/ledger.py`, `runtime/state.py` | append-only events, fold |
| Specialists | `specialists/cpm.py`, `extract.py`, procurement helpers | schedule risk, reply reading |
| Gateway | `llm/gateway.py`, `llm/cassette.py` | model calls, keys, fallback, record/replay |
| World | `world/` | simulated records, mail, vendors |
| Tests | `tests/`, `scenarios/`, `harness/invariants.py`, `checkpoints.py` | ~1,750 tests, scenarios, invariants |
| Decisions log | `docs/handoff/build-ledger.md` | every ruling R1–R91 |
