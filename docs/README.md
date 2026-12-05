# TransitWise Boston

**An AI trip planner for MBTA riders who need step-free access.**

TransitWise plans a wheelchair-accessible route, checks it against **live MBTA elevator outages**, reroutes around any broken elevator, and explains what to do in plain language, citing official MBTA accessibility policy.

> Other apps plan a route. TransitWise makes sure you can actually complete it, step-free, today.

DAMG 6300 · Generative AI with LLMs in Data Engineering · Northeastern University · Fall 2026
Team (Group 7): Ishika Vishnu Bhatia, Tejas Tadla, Agastya Venkata Sai Gandra

---

## The problem

The MBTA publishes live elevator outages, but trip planners don't check a rider's specific route against them. A wheelchair user can reach a transfer station and find the elevator out of service, with no backup plan.

## What TransitWise does

- **Plans step-free routes** on subway, light rail and bus, including short walks between nearby stops.
- **Checks live outages** at every station where the rider boards, transfers or exits.
- **Reroutes automatically** around blocked stations (trains can still pass through them).
- **Explains the change** in plain language with Claude, citing official MBTA policy documents.
- **Monitors the trip** and replans only when a *new* outage appears.
- **Understands plain-English requests**, such as "Kendall to Back Bay, I hate changing trains" (based on the ChatPlanner research paper).
- **Exposes its tools over MCP**, so any MCP-compatible AI assistant can use them.

**Core design rule:** the LLM never computes routes. Code plans the route; Claude only parses requests and explains results. Every AI answer is checked by guardrails before it is shown.

---

## Architecture

```mermaid
flowchart TD
    API["MBTA V3 API"]
    DOCS["MBTA policy PDFs"]
    PIPE["Alert pipeline<br/>GitHub Actions"]
    RAGSETUP["RAG setup<br/>chunk + embed"]
    SF[("Snowflake<br/>RAW · CLEAN · RAG · LOGS")]
    APP["Streamlit app"]
    PARSE["Request parser<br/>(ChatPlanner)"]
    REPLAN["Replanner"]
    PLAN["Planner"]
    CHECK["Checker"]
    RET["Retriever"]
    LLM["Claude"]
    MON["Monitor"]
    LOG["Logger"]
    MCP["MCP server"]

    API --> PIPE --> SF
    DOCS --> RAGSETUP --> SF
    APP --> PARSE --> REPLAN
    APP --> REPLAN
    REPLAN --> PLAN
    SF -->|routes, stations, bus stops| PLAN
    REPLAN --> CHECK
    API -->|live alerts| CHECK
    REPLAN -->|if blocked| RET
    SF -->|policy passages| RET
    RET --> LLM
    REPLAN --> LLM
    LLM -->|guardrails| REPLAN
    REPLAN --> LOG --> SF
    MON --> CHECK
    MON --> REPLAN
    MCP --> PLAN
    MCP --> CHECK
    MCP --> RET
```

### How a request flows

1. The rider picks a start and destination in the app: map clicks, current location, addresses, station names, or a plain-English request.
2. **Planner** builds a graph of the network from Snowflake and finds the fastest step-free route with Dijkstra's algorithm.
3. **Checker** compares the route with live MBTA elevator and escalator alerts.
4. If an outage blocks a boarding, transfer or exit station, **Replanner** reroutes around it (up to 3 attempts).
5. **Retriever** finds the most relevant MBTA policy passages (hybrid vector + keyword search in Snowflake).
6. **Claude** explains the problem and the new route, with citations. **Guardrails** check the answer.
7. **Logger** saves the trip to Snowflake. **Monitor** can keep re-checking the route during the trip.

---

## The agents

| Agent | File | What it does |
|---|---|---|
| Planner | `agents/planner.py` | NetworkX graph of (station, line) nodes; ride, transfer and walking edges; Dijkstra shortest path |
| Checker | `agents/checker.py` | Pulls live alerts from the MBTA API and decides which ones block the route |
| Retriever | `agents/retriever.py` | Hybrid search: cosine similarity on MiniLM embeddings, plus a boost for exact IDs like "Elevator 869" |
| Replanner | `agents/replanner.py` | Coordinates plan → check → reroute → retrieve → explain → guardrails |
| Monitor | `agents/monitor.py` | Re-checks a trip and replans only for new outages |
| Request parser | `agents/request_parser.py` | LLM + RAG parsing of plain-English requests into structured input |
| Logger | `agents/logger.py` | Writes each trip to `LOGS.AGENT_LOG` |
| LLM | `agents/llm.py` | Calls Claude (Haiku) |
| Database | `agents/db.py` | Snowflake connection (key pair or password) |

### Guardrails

| Guardrail | What it prevents |
|---|---|
| Citation check | Claude citing a document it was not given |
| Retrieval confidence (score ≥ 0.3) | Using policy text that isn't relevant enough |
| Unexpected-station check | Claude naming stations outside the planned routes |
| Prompt-injection protection | Instructions hidden in alerts or documents (outside text is wrapped in tags and treated as data) |
| Fallbacks | Claiming a route is safe when the MBTA API, retrieval or Claude fails |

---

## Data

All data lives in Snowflake, database `TRANSITWISE_DB`, in four layers:

| Schema | Contents |
|---|---|
| `RAW` | Routes (rail and bus), stations and bus stops, ordered route stops, elevators and escalators, alert history |
| `CLEAN` | `CURRENT_ELEVATOR_OUTAGES` view |
| `RAG` | `POLICY_CHUNKS`: MBTA policy passages with 384-dimension embeddings |
| `LOGS` | `AGENT_LOG`: one row per trip planned |

The full data model, ER diagram and table details are in [`docs/README.md`](docs/README.md).

### Data sources

- **MBTA V3 API:** routes, stops, facilities, alerts.
- **MBTA policy documents** (`policy_docs/`): six official pages saved as PDFs; see [`policy_docs/sources.md`](policy_docs/sources.md).

### Alert pipeline

`pipeline/load_alerts.py` runs on a GitHub Actions schedule (`.github/workflows/load_alerts.yml`). It pulls every current MBTA alert, flattens it into rows with affected station, facility and route IDs, and appends a snapshot to `RAW.ALERTS_HISTORY`. It logs in to Snowflake as a **service user with key-pair authentication** and a least-privilege role.

---

## Repository structure

```
transitwise-boston/
├── app.py                     Streamlit web app
├── mcp_server.py              MCP server (4 tools)
├── test_mcp_client.py         Script that calls the MCP tools
├── requirements.txt
├── agents/                    Planner, Checker, Retriever, Replanner, Monitor,
│                              request parser, logger, LLM and DB helpers
├── pipeline/
│   ├── load_alerts.py         Scheduled alert ingestion
│   ├── load_bus_stops.py      One-time bus route and stop loader
│   └── requirements.txt
├── policy_docs/               MBTA policy PDFs + sources.md
├── docs/                      Data model README and ER diagram
├── .github/workflows/
│   └── load_alerts.yml        Alert pipeline schedule
└── *.ipynb                    RAG setup, demo, evaluation and exploration notebooks
```

---

## Setup

### 1. Install

```bash
git clone https://github.com/agastyagandra4/transitwise-boston.git
cd transitwise-boston
pip install -r requirements.txt
```

Python 3.11 or later is recommended.

### 2. Configure `.env`

Create a `.env` file in the project root (it is git-ignored):

```
SNOWFLAKE_ACCOUNT=your-account-identifier
SNOWFLAKE_USER=your-user
SNOWFLAKE_PASSWORD=your-password          # or use a key pair (below)
SNOWFLAKE_PRIVATE_KEY_FILE=rsa_key.p8     # optional: key-pair login
SNOWFLAKE_ROLE=TW_APP                     # used with the key pair
MBTA_KEY=your-mbta-v3-api-key
LLM_API_KEY=your-anthropic-api-key
APP_PASSWORD=optional-app-password
```

Get a free MBTA API key at [api-v3.mbta.com](https://api-v3.mbta.com).

### 3. Run the app

```bash
streamlit run app.py
```

### 4. Run the MCP server

```bash
python mcp_server.py          # start the server
python test_mcp_client.py     # in another terminal: list and call the tools
```

**MCP tools:** `plan_route`, `check_route`, `get_accessibility_alerts`, `search_mbta_policy`.

### 5. Notebooks

| Notebook | Purpose |
|---|---|
| `rag_setup.ipynb` | Chunk and embed the policy PDFs into `RAG.POLICY_CHUNKS` |
| `demo.ipynb` | Step-by-step demo of every agent |
| `evaluation.ipnyb.ipynb` | Planner, Checker, retrieval and guardrail tests |

---

## Evaluation

| Component | Test | Result |
|---|---|---|
| Planner | 10 scenarios (branches, transfers, avoided stations, unknown names) | **10/10** |
| Checker | 8 scenarios with simulated alerts | **8/8** |
| Retrieval (RAG) | 10 questions | **Hit@1 80%, Hit@4 100%, MRR 0.90** |
| Guardrails | 8 failure scenarios (MBTA, retrieval or Claude down; bad citations) | **8/8** |

### Research: ChatPlanner

We adapted ideas from *ChatPlanner: A Large Language Model Framework for Personalized Public Transit Routing* (Yang, Xue & Chen, arXiv 2026): an LLM interprets the request, and a routing algorithm computes the route.

| Measure | Result |
|---|---|
| Both stations parsed correctly | 62.5% (keyword baseline) → 100% (Claude + RAG) |
| Valid routes when Claude plans directly vs. our Planner | 73–80% vs. 100% |
| Route computation time | 2–10 s (Claude) vs. about 2 ms (Planner) |

This result is why routing stays in deterministic code.

---

## Security and privacy

- Secrets are stored in `.env` locally and in encrypted GitHub Actions secrets, never in code.
- The app and the pipeline log in to Snowflake with **key-pair authentication** and **separate least-privilege roles** (`TW_APP`, `TW_LOADER`).
- Trip logs round coordinates to about 100 m, so exact home locations are never stored.

## Known limitations

- Travel times are estimated from distance and average speed, not real schedules.
- Bus routes are loaded in one direction, and the graph treats connections as two-way.
- Line matching in the Checker relies on words in the alert text.
- Test sets were written by the team.
- GitHub Actions schedules are best-effort, so alert snapshots arrive every few hours rather than every 30 minutes.

## Future work

- Elevator reliability scores from the collected outage history.
- Real schedules and both bus directions with a directed graph.
- A production scheduler (for example, Airflow) for the pipeline.
- Evaluation with outside, real-rider requests.10-23 have empty ID columns.
- The Checker agent reads live alerts from the MBTA API. The CLEAN view is used for analysis and reporting.
