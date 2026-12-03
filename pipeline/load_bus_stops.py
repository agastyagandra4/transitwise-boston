import os
import sys
import time
from datetime import datetime, timezone

import requests

# Let this script import agents/ from the project folder
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agents.db import get_connection

os.environ["SNOWFLAKE_ROLE"] = "TW_LOADER"   # log in with write access
MBTA_KEY = os.getenv("MBTA_KEY")
CHUNK = 1000


def insert_chunks(cur, sql, rows):
    for i in range(0, len(rows), CHUNK):
        cur.executemany(sql, rows[i:i + CHUNK])


conn = get_connection()
cur = conn.cursor()

bus_routes = [r[0] for r in cur.execute(
    "SELECT DISTINCT ROUTE_ID FROM RAW.ROUTES WHERE ROUTE_TYPE = 3").fetchall()]
known_stations = {r[0] for r in cur.execute(
    "SELECT DISTINCT STATION_ID FROM RAW.STATIONS").fetchall()}
loaded_routes = {r[0] for r in cur.execute(
    "SELECT DISTINCT ROUTE_ID FROM RAW.ROUTE_STOPS").fetchall()}

now = datetime.now(timezone.utc).replace(tzinfo=None)
route_rows, new_stations = [], {}

for i, route in enumerate(bus_routes, 1):
    if route in loaded_routes:
        continue                      # safe to re-run: skips routes already loaded
    resp = requests.get("https://api-v3.mbta.com/stops",
                        params={"filter[route]": route, "filter[direction_id]": 0,
                                "api_key": MBTA_KEY},
                        timeout=30)
    resp.raise_for_status()
    stops = resp.json()["data"]
    for seq, stop in enumerate(stops, 1):
        a = stop["attributes"]
        route_rows.append((route, seq, stop["id"], a["name"], now))
        if stop["id"] not in known_stations:
            new_stations[stop["id"]] = (stop["id"], a["name"], a.get("municipality"),
                                        a.get("address"), a["latitude"], a["longitude"],
                                        a.get("wheelchair_boarding"))
    print(f"{i}/{len(bus_routes)}  route {route}: {len(stops)} stops", flush=True)
    time.sleep(0.1)

insert_chunks(cur,
    "INSERT INTO RAW.STATIONS (STATION_ID, NAME, MUNICIPALITY, ADDRESS, "
    "LATITUDE, LONGITUDE, WHEELCHAIR_BOARDING) VALUES (%s, %s, %s, %s, %s, %s, %s)",
    list(new_stations.values()))
insert_chunks(cur,
    "INSERT INTO RAW.ROUTE_STOPS (ROUTE_ID, STOP_SEQUENCE, STATION_ID, STATION_NAME, "
    "LOADED_AT) VALUES (%s, %s, %s, %s, %s)",
    route_rows)

print(f"Done: {len(route_rows)} route-stop rows, {len(new_stations)} new stops added.")
conn.close()