# TransitWise Boston: Data Model

TransitWise stores its data in **Snowflake**, in the database `TRANSITWISE_DB`, organized into four layers:

| Schema | Purpose |
|---|---|
| `RAW` | Data loaded from the MBTA V3 API: rail and bus routes, stations and bus stops, route stops, facilities, alert history |
| `CLEAN` | SQL views built from RAW data |
| `RAG` | MBTA policy documents, split into passages with vector embeddings |
| `LOGS` | One row per trip planned by the app |

![TransitWise data model](TransitWise_Data_Model.png)

## ER diagram (as code)

```mermaid
erDiagram
    RAW_ROUTES ||--o{ RAW_ROUTE_STOPS : "serves"
    RAW_STATIONS ||--o{ RAW_ROUTE_STOPS : "on route"
    RAW_STATIONS ||--o{ RAW_FACILITIES : "has"
    RAW_FACILITIES }o--o{ RAW_ALERTS_HISTORY : "affected by"
    RAW_STATIONS }o--o{ RAW_ALERTS_HISTORY : "affected by"
    RAW_ROUTES }o--o{ RAW_ALERTS_HISTORY : "affected by"
    RAW_STATIONS ||--o{ CLEAN_CURRENT_ELEVATOR_OUTAGES : "summarized in"
    LOGS_AGENT_LOG }o--o{ RAG_POLICY_CHUNKS : "cites (by file name)"

    RAW_ROUTES {
        string ROUTE_ID PK
        string LONG_NAME
        int ROUTE_TYPE
    }
    RAW_STATIONS {
        string STATION_ID PK
        string NAME
        string MUNICIPALITY
        string ADDRESS
        float LATITUDE
        float LONGITUDE
        int WHEELCHAIR_BOARDING
    }
    RAW_ROUTE_STOPS {
        string ROUTE_ID PK,FK
        int STOP_SEQUENCE PK
        string STATION_ID FK
        string STATION_NAME
        timestamp LOADED_AT
    }
    RAW_FACILITIES {
        string FACILITY_ID PK
        string TYPE
        string LONG_NAME
        string STATION_ID FK
    }
    RAW_ALERTS_HISTORY {
        string ID PK
        timestamp LOADED_AT PK
        string EFFECT
        string HEADER
        string FACILITY_IDS
        string STATION_IDS
        string ROUTE_IDS
    }
    CLEAN_CURRENT_ELEVATOR_OUTAGES {
        string STATION_ID FK
        string STATION
        string ELEVATOR
        string HEADER
    }
    RAG_POLICY_CHUNKS {
        string SOURCE PK
        int CHUNK_NO PK
        string CHUNK
        vector EMBEDDING
    }
    LOGS_AGENT_LOG {
        string SOURCE
        string ORIGIN
        string DESTINATION
        boolean OK
        boolean SAFE
        boolean REROUTED
        string ORIGINAL_ROUTE
        string NEW_ROUTE
        number MINUTES
        variant BLOCKING_STATIONS
        variant GUARDRAILS
        variant SOURCES
        string REASON
        string EXPLANATION
    }
```

## Tables

### RAW layer

**`ROUTES`**: subway, light rail and bus lines
| Key | Column | Type | Notes |
|---|---|---|---|
| PK | ROUTE_ID | string | e.g. `Red`, `Green-B`, `39` |
| | LONG_NAME | string | |
| | ROUTE_TYPE | int | 0 light rail · 1 subway · 3 bus |

**`STATIONS`**: rail stations and bus stops; the hub table (3,997 rows: 257 rail stations + 3,740 bus stops)
| Key | Column | Type |
|---|---|---|
| PK | STATION_ID | string |
| | NAME | string |
| | MUNICIPALITY | string |
| | ADDRESS | string |
| | LATITUDE | float |
| | LONGITUDE | float |
| | WHEELCHAIR_BOARDING | int (1 = accessible) |

**`ROUTE_STOPS`**: ordered stops on every rail and bus route
| Key | Column | Type |
|---|---|---|
| PK, FK → ROUTES | ROUTE_ID | string |
| PK | STOP_SEQUENCE | int |
| FK → STATIONS | STATION_ID | string |
| | STATION_NAME | string |
| | LOADED_AT | timestamp |

**`FACILITIES`**: elevators, escalators and boarding lifts
| Key | Column | Type |
|---|---|---|
| PK | FACILITY_ID | string |
| | TYPE | string |
| | LONG_NAME | string |
| FK → STATIONS | STATION_ID | string |

**`ALERTS_HISTORY`**: append-only alert snapshots from the pipeline
| Key | Column | Type |
|---|---|---|
| PK | ID | string |
| PK | LOADED_AT | timestamp (UTC) |
| | EFFECT | string |
| | HEADER | string |
| | FACILITY_IDS | comma-separated list |
| | STATION_IDS | comma-separated list |
| | ROUTE_IDS | comma-separated list |

Also stored: `CAUSE`, `SEVERITY`, `LIFECYCLE`, `DESCRIPTION`, `ACTIVE_START`, `ACTIVE_END`, `UPDATED_AT`.

### CLEAN layer

**`CURRENT_ELEVATOR_OUTAGES`** (view): elevators out of service in the latest snapshot
| Key | Column | Type |
|---|---|---|
| FK → STATIONS | STATION_ID | string |
| | STATION | string |
| | ELEVATOR | string |
| | HEADER | string |

### RAG layer

**`POLICY_CHUNKS`**: MBTA policy passages, searched by meaning (63 passages from 6 PDFs)
| Key | Column | Type |
|---|---|---|
| PK | SOURCE | string (PDF file name) |
| PK | CHUNK_NO | int |
| | CHUNK | text (~1,000 characters, 200 overlap) |
| | EMBEDDING | VECTOR(FLOAT, 384) |

### LOGS layer

**`AGENT_LOG`**: one row per trip planned
| Column | Type | Notes |
|---|---|---|
| SOURCE | string | Input mode: `notebook`, `app-map`, `app-here`, `app-address`, `app-nl` |
| ORIGIN, DESTINATION | string | Station names, or map points rounded to ~100 m |
| OK, SAFE, REROUTED | boolean | Outcome of the trip check |
| ORIGINAL_ROUTE, NEW_ROUTE | string | Station sequences |
| MINUTES | number | Estimated trip time |
| BLOCKING_STATIONS, GUARDRAILS, SOURCES | JSON | Stations that blocked the trip, guardrails that fired, policy files cited |
| REASON, EXPLANATION | string | Failure reason or the explanation shown |

## Relationships

| From | To | Type |
|---|---|---|
| ROUTES | ROUTE_STOPS | One-to-many |
| STATIONS | ROUTE_STOPS | One-to-many |
| STATIONS | FACILITIES | One-to-many |
| ROUTES, STATIONS, FACILITIES | ALERTS_HISTORY | Many-to-many, through ID lists |
| ALERTS_HISTORY + STATIONS | CURRENT_ELEVATOR_OUTAGES | Feed the view |
| AGENT_LOG | POLICY_CHUNKS | Logical reference: cited file names |

`POLICY_CHUNKS` has no foreign keys; it is searched by vector similarity.

## How buses are stored

Buses share the same tables as rail, so the Planner builds a single graph:

- Bus routes are rows in `ROUTES` with `ROUTE_TYPE = 3`.
- Bus stops are rows in `STATIONS`.
- Each bus route's stop order is in `ROUTE_STOPS`.

They are loaded by `pipeline/load_bus_stops.py`, which skips routes already loaded, so it is safe to re-run.

## How the tables are created

| Object | Created by | Load pattern |
|---|---|---|
| Database and schemas | `sql/01_setup.sql` | One time |
| ROUTES, STATIONS, ROUTE_STOPS, FACILITIES (rail) | Python (MBTA API → pandas → `write_pandas`) | Loaded once, refreshed by overwrite |
| Bus routes and stops | `pipeline/load_bus_stops.py` | One time, inserted into STATIONS and ROUTE_STOPS |
| ALERTS_HISTORY | `pipeline/load_alerts.py` on GitHub Actions | Appended on a schedule |
| CURRENT_ELEVATOR_OUTAGES | SQL `CREATE VIEW` | Recomputed on every query |
| POLICY_CHUNKS | `rag_setup.ipynb` | Loaded once |
| AGENT_LOG | `agents/logger.py` | One row per trip |

## Access and roles

| User / role | Used by | Access |
|---|---|---|
| `TW_APP` | The app (key-pair login) | Reads data, writes trip logs |
| `TW_LOADER` via `TW_PIPELINE_USER` (service user, key pair) | Alert pipeline and loaders | Writes to RAW |

## Notes

- Only key columns are shown in the diagram; some tables have additional columns.
- Keys are logical. Snowflake records but does not enforce them; the code joins on these keys.
- `ALERTS_HISTORY` repeats an alert in every snapshot while it is active, so its key is `ID` + `LOADED_AT`.
- `STATION_IDS` includes platform and entrance IDs as well; `place-` IDs match rail stations in `STATIONS`.
- Alert snapshots before 2026-10-23 have empty ID columns. There is a gap from 2026-11-08 to 2026-12-04, when the pipeline was moved to key-pair authentication.
- The Checker reads **live** alerts from the MBTA API; `ALERTS_HISTORY` and the CLEAN view are for history and analysis.
- Bus routes are loaded in one direction.
