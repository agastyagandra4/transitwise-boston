import math
from collections import defaultdict

import networkx as nx
from agents.db import query_df

_cache = None
_bus_routes = set()
_coords = {}

INCLUDE_BUS = True        # False = subway only (to reproduce the old evals)

SPEED_KM_PER_MIN = 0.5    # ~30 km/h average train speed
BUS_KM_PER_MIN = 0.25     # ~15 km/h average bus speed in traffic
DWELL_MIN = 0.5           # time stopped at each stop
TRANSFER_MIN = 5.0        # walking + waiting when changing lines
WALK_KM = 0.2             # max walk between a bus stop and another stop
WALK_KM_PER_MIN = 0.07    # ~4 km/h, a cautious wheelchair pace
ACCESS_KM = 0.4           # max walk from a start/end point (coordinates) to a stop

# Red Line data lists both branches as one chain; these consecutive pairs are fake links
RED_FAKE_LINKS = [{"place-asmnl", "place-nqncy"}, {"place-brntn", "place-shmnl"}]


def _km(a, b):
    """Straight-line distance in km between two (lat, lon) points."""
    lat1, lon1, lat2, lon2 = map(math.radians, [a[0], a[1], b[0], b[1]])
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(h))


def _ride_minutes(a, b, coords, speed=SPEED_KM_PER_MIN):
    if a in coords and b in coords:
        return _km(coords[a], coords[b]) / speed + DWELL_MIN
    return 2.0


def rail_stations(lines_at):
    """Stations served by at least one subway or light-rail line (used for dropdowns and lookup)."""
    return {s for s, lines in lines_at.items() if lines - _bus_routes}


def build_graph(conn):
    global _bus_routes, _coords
    types = "(0, 1, 3)" if INCLUDE_BUS else "(0, 1)"
    stops = query_df(conn, f"""
        SELECT rs.ROUTE_ID, rs.STOP_SEQUENCE, rs.STATION_ID, rs.STATION_NAME, r.ROUTE_TYPE
        FROM ROUTE_STOPS rs
        JOIN ROUTES r ON r.ROUTE_ID = rs.ROUTE_ID
        WHERE r.ROUTE_TYPE IN {types}
        ORDER BY rs.ROUTE_ID, rs.STOP_SEQUENCE
    """)
    stops = stops.drop_duplicates(["ROUTE_ID", "STOP_SEQUENCE"])
    _bus_routes = set(stops.loc[stops["ROUTE_TYPE"].astype(int) == 3, "ROUTE_ID"])

    stations = query_df(conn, "SELECT * FROM STATIONS")
    wc_col = [c for c in stations.columns if c.startswith("WHEELCHAIR")][0]
    accessible = dict(zip(stations["STATION_ID"], stations[wc_col].astype(str) == "1"))
    coords = {r.STATION_ID: (float(r.LATITUDE), float(r.LONGITUDE))
              for r in stations.itertuples() if r.LATITUDE is not None}
    _coords = coords
    names = dict(zip(stops["STATION_ID"], stops["STATION_NAME"]))

    G = nx.Graph()
    lines_at = {}

    # Ride edges: consecutive stops on the same line
    for route, group in stops.groupby("ROUTE_ID"):
        ids = group["STATION_ID"].tolist()
        speed = BUS_KM_PER_MIN if route in _bus_routes else SPEED_KM_PER_MIN
        for s in ids:
            lines_at.setdefault(s, set()).add(route)
        for a, b in zip(ids, ids[1:]):
            if route == "Red" and {a, b} in RED_FAKE_LINKS:
                continue
            G.add_edge((a, route), (b, route), kind="ride",
                       minutes=_ride_minutes(a, b, coords, speed))

    # Red Line branches both start at JFK/UMass
    for branch_start in ["place-nqncy", "place-shmnl"]:
        G.add_edge(("place-jfk", "Red"), (branch_start, "Red"), kind="ride",
                   minutes=_ride_minutes("place-jfk", branch_start, coords))

    # Transfer edges: changing lines inside the same station
    for s, lines in lines_at.items():
        lines = sorted(lines)
        for i in range(len(lines)):
            for j in range(i + 1, len(lines)):
                G.add_edge((s, lines[i]), (s, lines[j]), kind="transfer",
                           walk=0.0, minutes=TRANSFER_MIN)

    # Walking edges: a bus stop to any other stop within WALK_KM (counts as a transfer)
    if _bus_routes:
        cell = 0.003  # grid cells of ~250-330 m, so only nearby stops are compared
        grid = defaultdict(list)
        for s in lines_at:
            if s in coords:
                grid[(math.floor(coords[s][0] / cell), math.floor(coords[s][1] / cell))].append(s)
        for a, a_lines in lines_at.items():
            if a not in coords or not (a_lines & _bus_routes):
                continue
            ci, cj = math.floor(coords[a][0] / cell), math.floor(coords[a][1] / cell)
            for di in (-1, 0, 1):
                for dj in (-1, 0, 1):
                    for b in grid.get((ci + di, cj + dj), []):
                        if b == a:
                            continue
                        d = _km(coords[a], coords[b])
                        if d > WALK_KM:
                            continue
                        walk = d / WALK_KM_PER_MIN
                        for la in a_lines:
                            for lb in lines_at[b]:
                                if la != lb and not G.has_edge((a, la), (b, lb)):
                                    G.add_edge((a, la), (b, lb), kind="transfer",
                                               walk=walk, minutes=TRANSFER_MIN + walk)

    return G, names, accessible, lines_at


def _remove_transfers(graph, station, lines_at):
    """Remove every transfer or walking edge at this station; rides still pass through."""
    for line in lines_at.get(station, []):
        node = (station, line)
        if node not in graph:
            continue
        for nb in list(graph.neighbors(node)):
            if graph[node][nb].get("kind") == "transfer":
                graph.remove_edge(node, nb)


def _resolve(endpoint, lookup, accessible, lines_at, label):
    """Turn a station name or a (lat, lon) pair into a list of ((stop, line), walk_minutes)."""
    if isinstance(endpoint, str):
        sid = lookup.get(endpoint.lower())
        if not sid:
            return None, "Station name not found"
        if not accessible.get(sid):
            return None, f"{endpoint} is not wheelchair accessible"
        return [((sid, line), 0.0) for line in lines_at[sid]], None

    point = (float(endpoint[0]), float(endpoint[1]))
    edges = []
    for s, lines in lines_at.items():
        if s in _coords and accessible.get(s):
            d = _km(point, _coords[s])
            if d <= ACCESS_KM:
                edges += [((s, line), d / WALK_KM_PER_MIN) for line in lines]
    if not edges:
        return None, f"No wheelchair-accessible stop within {int(ACCESS_KM * 1000)} m of your {label}"
    return edges, None


def planner_agent(conn, origin, dest, avoid=None, transfer_penalty=None):
    """origin and dest can each be a subway station name or a (lat, lon) pair."""
    global _cache
    if _cache is None:
        _cache = build_graph(conn)
    G, names, accessible, lines_at = _cache

    lookup = {names[sid].lower(): sid for sid in rail_stations(lines_at)}
    start, err = _resolve(origin, lookup, accessible, lines_at, "start")
    if err:
        return {"ok": False, "reason": err}
    end, err = _resolve(dest, lookup, accessible, lines_at, "destination")
    if err:
        return {"ok": False, "reason": err}
    endpoint_ids = {n[0] for n, _ in start} | {n[0] for n, _ in end}

    graph = G.copy()

    # No transfers at inaccessible stations or stops (vehicles can still pass through)
    for s in lines_at:
        if not accessible.get(s):
            _remove_transfers(graph, s, lines_at)

    # Avoided stations can't be used to transfer, but vehicles pass through
    for s in (avoid or []):
        if s not in endpoint_ids:
            _remove_transfers(graph, s, lines_at)

    # Virtual start/end nodes: board/exit on any line at the chosen stop(s)
    for node, m in start:
        graph.add_edge("START", node, kind="access", minutes=m)
    for node, m in end:
        graph.add_edge(node, "END", kind="access", minutes=m)

    if transfer_penalty is not None:
        for _, _, data in graph.edges(data=True):
            if data.get("kind") == "transfer":
                data["minutes"] = transfer_penalty + data.get("walk", 0)

    try:
        nodes = nx.shortest_path(graph, "START", "END", weight="minutes")  # Dijkstra
    except nx.NetworkXNoPath:
        return {"ok": False, "reason": "No step-free route found avoiding those stations"}

    nodes = nodes[1:-1]  # drop START and END
    too_close = {"ok": False, "reason": "Your start and destination are close enough to walk or roll"}
    if len(nodes) < 2:
        return too_close
    start_walk = graph["START"][nodes[0]]["minutes"]
    end_walk = graph[nodes[-1]]["END"]["minutes"]
    minutes = start_walk + end_walk + sum(G[a][b]["minutes"] for a, b in zip(nodes, nodes[1:]))

    path, station_lines = [], {}
    for s, line in nodes:
        if not path or path[-1] != s:
            path.append(s)
        station_lines.setdefault(s, []).append(line)

    # Group the trip into legs: one per line ridden, plus walks between different stops
    legs, cur = [], None
    for i, (s, line) in enumerate(nodes):
        if cur and cur["line"] == line:
            if cur["ids"][-1] != s:
                cur["ids"].append(s)
            continue
        if cur and nodes[i - 1][0] != s:
            legs.append({"mode": "walk", "line": None, "ids": [nodes[i - 1][0], s]})
        cur = {"mode": "bus" if line in _bus_routes else "rail", "line": line, "ids": [s]}
        legs.append(cur)
    legs = [l for l in legs if len(l["ids"]) > 1]   # drop lines boarded and left at once
    if not any(l["mode"] != "walk" for l in legs):
        return too_close
    for l in legs:
        l["from"], l["to"] = names[l["ids"][0]], names[l["ids"][-1]]
        l["stops"] = len(l["ids"]) - 1

    # Walks from a start point / to an end point given as coordinates
    if start_walk > 0:
        legs.insert(0, {"mode": "walk", "line": None, "ids": [path[0]],
                        "from": "your start", "to": names[path[0]], "stops": 0})
    if end_walk > 0:
        legs.append({"mode": "walk", "line": None, "ids": [path[-1]],
                     "from": names[path[-1]], "to": "your destination", "stops": 0})

    # Every station where the rider changes vehicles, including both ends of a walk
    transfer_ids = []
    for a, b in zip(nodes, nodes[1:]):
        if G[a][b].get("kind") == "transfer":
            for s in (a[0], b[0]):
                if s not in transfer_ids:
                    transfer_ids.append(s)

    return {
        "ok": True,
        "path": path,
        "stations": [names[s] for s in path],
        "transfers": [names[s] for s in transfer_ids],
        "transfer_ids": transfer_ids,
        "minutes": round(minutes),
        "station_lines": station_lines,
        "legs": legs,
        "start_coords": None if isinstance(origin, str) else tuple(origin),
        "end_coords": None if isinstance(dest, str) else tuple(dest),
    }