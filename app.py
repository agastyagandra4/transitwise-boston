import os
import streamlit as st
from dotenv import load_dotenv

st.set_page_config(page_title="TransitWise Boston", page_icon="♿", layout="centered")
load_dotenv()

status = st.empty()
status.info("Starting up…")
print("app: starting", flush=True)

# ---------- optional password gate ----------
APP_PASSWORD = os.getenv("APP_PASSWORD")
if APP_PASSWORD and not st.session_state.get("authed"):
    status.empty()
    entered = st.text_input("App password", type="password")
    if entered == APP_PASSWORD:
        st.session_state.authed = True
        st.rerun()
    st.stop()

# ---------- secrets check ----------
missing = [k for k in ("MBTA_KEY", "LLM_API_KEY") if not os.getenv(k)]
if not (os.getenv("SNOWFLAKE_PRIVATE_KEY_FILE") or os.getenv("SNOWFLAKE_PASSWORD")):
    missing.append("SNOWFLAKE_PRIVATE_KEY_FILE or SNOWFLAKE_PASSWORD")
if missing:
    status.empty()
    st.error("Missing secrets: " + ", ".join(missing))
    st.stop()

MBTA_KEY = os.getenv("MBTA_KEY")

# ---------- load agents ----------
status.info("Loading agents…")
print("app: importing agents", flush=True)
import folium
from streamlit_folium import st_folium
from geopy.geocoders import Nominatim
from geopy.extra.rate_limiter import RateLimiter
from streamlit_js_eval import get_geolocation
from agents import planner as planner_module
from agents.db import get_connection
from agents.planner import build_graph, rail_stations
from agents.replanner import replanner_agent, place_label
from agents.monitor import start_trip, check_trip
from agents.request_parser import parse_request, penalty_for
print("app: agents imported", flush=True)


@st.cache_resource
def get_conn():
    print("app: connecting to Snowflake", flush=True)
    c = get_connection()
    print("app: connected", flush=True)
    return c


@st.cache_resource
def get_stations():
    print("app: building graph", flush=True)
    G, names, accessible, lines_at = build_graph(get_conn())
    step_free = {names[s]: accessible.get(s, False) for s in rail_stations(lines_at)}
    print("app: graph ready", flush=True)
    return sorted(step_free), step_free, dict(planner_module._coords)


status.info("Connecting to Snowflake…")
conn = get_conn()
status.info("Building the subway and bus map…")
stations, step_free, COORDS = get_stations()
status.empty()

st.session_state.setdefault("pick", {"start": None, "end": None})


@st.cache_resource
def get_geocoder():
    geocoder = Nominatim(user_agent="transitwise-boston-student-project", timeout=10)
    return RateLimiter(geocoder.geocode, min_delay_seconds=1)   # Nominatim allows ~1 lookup/sec


@st.cache_data(show_spinner=False, ttl=24 * 3600)
def geocode(address):
    """Address text -> (lat, lon, matched address), searching only the Boston area."""
    try:
        loc = get_geocoder()(address, country_codes="us",
                             viewbox=[(42.10, -71.40), (42.60, -70.80)], bounded=True)
    except Exception:
        return None
    if loc is None:
        return None
    return (loc.latitude, loc.longitude, loc.address)

def label(name):
    return name if step_free.get(name) else f"{name} (not step-free)"


# ---------- route text ----------
ICONS = {"rail": "🚇", "bus": "🚌"}
SILVER = {"741": "SL1", "742": "SL2", "743": "SL3", "746": "SLW", "749": "SL5", "751": "SL4"}


def line_label(leg):
    line = leg["line"]
    if line in SILVER:
        return f"Silver Line {SILVER[line]}"
    if leg["mode"] == "bus":
        return f"Bus {line}"
    if line.startswith("Green-"):
        return f"Green Line {line[-1]} branch"
    return f"{line} Line"


def show_route(plan, heading):
    st.markdown(f"**{heading}** (about {plan['minutes']} min)")
    legs = plan.get("legs")
    if not legs:  # older plans without legs
        st.write(" → ".join(plan["stations"]))
        if plan["transfers"]:
            st.caption("Change at: " + ", ".join(plan["transfers"]))
        return
    for leg in legs:
        if leg["mode"] == "walk":
            st.markdown(f"🚶 **Walk or roll** from {leg['from']} to {leg['to']}")
        else:
            n = leg["stops"]
            st.markdown(f"{ICONS[leg['mode']]} **{line_label(leg)}**: {leg['from']} → {leg['to']} "
                        f"({n} stop{'s' if n != 1 else ''})")
    with st.expander("All stops"):
        st.write(" → ".join(plan["stations"]))


# ---------- map ----------
LINE_COLORS = {"Red": "#DA291C", "Mattapan": "#DA291C", "Orange": "#ED8B00", "Blue": "#003DA5"}


def leg_color(leg):
    if leg["mode"] == "walk":
        return "#6B6B6B"
    line = leg["line"]
    if line.startswith("Green"):
        return "#00843D"
    if line in SILVER:
        return "#7C878E"
    if leg["mode"] == "bus":
        return "#E0A800"
    return LINE_COLORS.get(line, "#555555")


def leg_points(leg, plan):
    pts = [COORDS[s] for s in leg["ids"] if s in COORDS]
    if leg["mode"] == "walk" and leg["from"] == "your start" and plan.get("start_coords"):
        pts = [tuple(plan["start_coords"])] + pts
    if leg["mode"] == "walk" and leg["to"] == "your destination" and plan.get("end_coords"):
        pts = pts + [tuple(plan["end_coords"])]
    return pts


def plan_to_draw(r):
    if not r or not r.get("ok"):
        return None
    return r.get("new_plan") or r.get("plan") or r.get("original_plan")


def build_map(result):
    m = folium.Map(location=[42.355, -71.07], zoom_start=12, tiles="OpenStreetMap")
    pick = st.session_state.pick
    if pick["start"]:
        folium.Marker(pick["start"], tooltip="Your start",
                      icon=folium.Icon(color="green", icon="play")).add_to(m)
    if pick["end"]:
        folium.Marker(pick["end"], tooltip="Your destination",
                      icon=folium.Icon(color="blue", icon="flag")).add_to(m)

    bounds = []
    plan = plan_to_draw(result)
    if plan:
        for leg in plan.get("legs", []):
            pts = leg_points(leg, plan)
            if len(pts) < 2:
                continue
            walk = leg["mode"] == "walk"
            tip = "Walk or roll" if walk else line_label(leg)
            style = {"dash_array": "6 8"} if walk else {}
            folium.PolyLine(pts, color=leg_color(leg), weight=4 if walk else 6,
                            opacity=0.9, tooltip=tip, **style).add_to(m)
            bounds += pts
        for s in plan["path"][:1] + plan["path"][-1:]:
            if s in COORDS:
                folium.CircleMarker(COORDS[s], radius=5, color="#222222", fill=True,
                                    fill_opacity=1).add_to(m)
    for p in (result or {}).get("problems", []):
        c = COORDS.get(p.get("station_id"))
        if c:
            folium.CircleMarker(c, radius=10, color="#C00000", fill=True, fill_opacity=0.85,
                                tooltip=f"Elevator outage: {p['station']}").add_to(m)
            bounds.append(c)
    if bounds:
        m.fit_bounds(bounds, padding=(30, 30))
    return m


# ---------- trip input: map ----------
st.title("♿ TransitWise Boston")
st.caption("Step-free MBTA subway and bus trips, checked against live elevator outages")

st.markdown("**Click the map to set your start, then click again to set your destination**")
pick = st.session_state.pick
out = st_folium(build_map(st.session_state.get("result")), height=460,
                use_container_width=True, key="trip_map", returned_objects=["last_clicked"])

click = (out or {}).get("last_clicked")
if click:
    pt = (round(click["lat"], 6), round(click["lng"], 6))
    if pt != st.session_state.get("last_click"):
        st.session_state.last_click = pt
        if pick["start"] is None or pick["end"] is not None:
            pick["start"], pick["end"] = pt, None
        else:
            pick["end"] = pt
        st.rerun()

st.caption(f"Start: {place_label(pick['start']) if pick['start'] else 'not set'}  ·  "
           f"Destination: {place_label(pick['end']) if pick['end'] else 'not set'}")

m1, m2 = st.columns(2)
ready = bool(pick["start"] and pick["end"])
if m1.button("Plan from map points", type="primary", disabled=not ready, use_container_width=True):
    with st.spinner("Planning your route and checking live elevator outages..."):
        st.session_state.result = replanner_agent(conn, pick["start"], pick["end"], MBTA_KEY,
                                                  log_source="app-map")
        st.session_state.od = (pick["start"], pick["end"])
        st.session_state.pop("trip", None)
        st.session_state.pop("parsed", None)
    st.rerun()
if m2.button("Clear points", use_container_width=True):
    st.session_state.pick = {"start": None, "end": None}
    st.session_state.pop("result", None)
    st.session_state.pop("trip", None)
    st.rerun()

# ---------- trip input: current location ----------
st.markdown("**Or go from where you are now**")
here_dest = st.selectbox("Where to?", stations, format_func=label, key="here_dest",
                         index=stations.index("Ruggles") if "Ruggles" in stations else 0)
if st.button("📍 Use my location and plan", use_container_width=True):
    st.session_state.want_loc = True

if st.session_state.get("want_loc"):
    loc = get_geolocation()
    if loc is None:
        st.info("Getting your location… if your browser asks, click Allow.")
    elif "coords" not in loc:
        st.session_state.want_loc = False
        st.error("Couldn't get your location. Allow location access in your browser, "
                 "or click your start point on the map instead.")
    else:
        st.session_state.want_loc = False
        here = (loc["coords"]["latitude"], loc["coords"]["longitude"])
        st.session_state.here_accuracy = loc["coords"].get("accuracy")
        st.session_state.pick = {"start": here, "end": None}
        with st.spinner("Planning your route and checking live elevator outages..."):
            st.session_state.result = replanner_agent(conn, here, here_dest, MBTA_KEY,
                                                      log_source="app-here")
            st.session_state.od = (here, here_dest)
            st.session_state.pop("trip", None)
            st.session_state.pop("parsed", None)
        st.rerun()

if st.session_state.get("here_accuracy"):
    st.caption(f"Your location is accurate to about {round(st.session_state.here_accuracy)} m.")

# ---------- trip input: addresses ----------
st.markdown("**Or type two addresses**")
addr_from = st.text_input("From address", key="addr_from",
                          placeholder="e.g. 360 Huntington Ave, Boston")
addr_to = st.text_input("To address", key="addr_to",
                        placeholder="e.g. 1 Kendall Square, Cambridge")
if st.button("Find addresses and plan", use_container_width=True):
    if not (addr_from.strip() and addr_to.strip()):
        st.warning("Type both addresses.")
    else:
        with st.spinner("Finding those addresses..."):
            start, end = geocode(addr_from.strip()), geocode(addr_to.strip())
        if not start or not end:
            which = "start" if not start else "destination"
            st.error(f"Couldn't find the {which} address in the Boston area. "
                     "Try adding the city or ZIP code.")
        else:
            st.session_state.found = (start[2], end[2])
            st.session_state.pick = {"start": start[:2], "end": end[:2]}
            with st.spinner("Planning your route and checking live elevator outages..."):
                st.session_state.result = replanner_agent(conn, start[:2], end[:2], MBTA_KEY,
                                                          log_source="app-address")
                st.session_state.od = (start[:2], end[:2])
                st.session_state.pop("trip", None)
                st.session_state.pop("parsed", None)
            st.rerun()

found = st.session_state.get("found")
if found:
    st.caption(f"Matched: {found[0]}  →  {found[1]}")

# ---------- trip input: stations ----------
st.markdown("**Or pick two stations**")
c1, c2 = st.columns(2)
origin = c1.selectbox("From", stations, format_func=label,
                      index=stations.index("Harvard") if "Harvard" in stations else 0)
dest = c2.selectbox("To", stations, format_func=label,
                    index=stations.index("Back Bay") if "Back Bay" in stations else 1)

if st.button("Plan step-free trip", use_container_width=True):
    if origin == dest:
        st.warning("Pick two different stations.")
    else:
        with st.spinner("Planning your route and checking live elevator outages..."):
            st.session_state.result = replanner_agent(conn, origin, dest, MBTA_KEY, log_source="app")
            st.session_state.od = (origin, dest)
            st.session_state.pop("trip", None)
            st.session_state.pop("parsed", None)
        st.rerun()

# ---------- trip input: natural language ----------
st.markdown("**Or describe your trip in your own words**")
nl_text = st.text_input("Trip request", label_visibility="collapsed",
                        placeholder="e.g. I use a wheelchair, Kendall to Back Bay, and I hate changing trains")
if st.button("Understand and plan", use_container_width=True) and nl_text.strip():
    with st.spinner("Understanding your request..."):
        parsed = parse_request(nl_text, stations)
    st.session_state.parsed = parsed
    if parsed["origin"] and parsed["destination"]:
        with st.spinner("Planning your route and checking live elevator outages..."):
            st.session_state.result = replanner_agent(
                conn, parsed["origin"], parsed["destination"], MBTA_KEY, log_source="app-nl",
                transfer_penalty=penalty_for(parsed), avoid_names=parsed["avoid"])
            st.session_state.od = (parsed["origin"], parsed["destination"])
            st.session_state.pop("trip", None)
        st.rerun()

p = st.session_state.get("parsed")
if p:
    if not (p["origin"] and p["destination"]):
        st.warning("I couldn't match both stations. Try official station names, or use the map.")
    pref = "fewer transfers" if p["fewer_transfers"] >= 0.6 else "fastest route"
    st.caption(f"Understood: {p['origin']} → {p['destination']}, preference: {pref}"
               + (f", wants to avoid {', '.join(p['avoid'])}" if p["avoid"] else "")
               + f" ({p['seconds']} s)")

# ---------- results ----------
r = st.session_state.get("result")
if r:
    st.divider()
    if not r["ok"]:
        st.error(r["reason"])
    elif not r["changed"]:
        st.success("Your route is clear. No elevator outages affect this trip.")
        show_route(r["plan"], "Your route")
    else:
        st.error(f"{len(r['problems'])} elevator problem(s) affect your usual route")
        for prob in r["problems"]:
            st.markdown(f"- **{prob['station']}** ({prob['role']}): {prob['alert']}")
        show_route(r["original_plan"], "Usual route")
        if r["new_plan"]:
            st.success("Step-free alternative found")
            show_route(r["new_plan"], "Recommended route")
        else:
            st.warning("No fully step-free route right now.")
        st.subheader("What to do")
        st.markdown(r["explanation"])
        if r["sources"]:
            st.caption("Sources: " + ", ".join(r["sources"]))
        if r.get("guardrails"):
            st.caption("Safety checks applied: " + ", ".join(r["guardrails"]))

    # ---------- monitor ----------
    if r["ok"]:
        st.divider()
        st.subheader("Trip monitor")
        o, d = st.session_state.od
        if "trip" not in st.session_state:
            st.caption("Watches your trip for new elevator outages while you travel.")
            if st.button("Start monitoring this trip"):
                st.session_state.trip = start_trip(conn, o, d, MBTA_KEY)
                st.rerun()
        else:
            trip = st.session_state.trip
            if not trip["ok"]:
                st.error(trip["reason"])
            else:
                b1, b2 = st.columns(2)
                if b1.button("Check again now", use_container_width=True):
                    with st.spinner("Checking live outages..."):
                        check_trip(conn, trip, MBTA_KEY)
                if b2.button("Simulate a new outage (demo)", use_container_width=True):
                    trip["known_alerts"] = set()
                    with st.spinner("Re-checking and replanning..."):
                        check_trip(conn, trip, MBTA_KEY)
                st.caption(f"Monitoring {place_label(o)} → {place_label(d)}. "
                           f"Checks so far: {len(trip['history'])}")
                for ev in reversed(trip["history"]):
                    if ev["new_problems"]:
                        names_ = ", ".join(pr["station"] for pr in ev["new_problems"])
                        st.error(f"{ev['time']}: new outage at {names_}. Trip replanned.")
                        if ev["replan"] and ev["replan"].get("explanation"):
                            with st.expander("See updated guidance"):
                                st.markdown(ev["replan"]["explanation"])
                    elif ev["resolved"]:
                        st.success(f"{ev['time']}: an outage on your route was resolved.")
                    else:
                        st.info(f"{ev['time']}: no new problems on your route.")
                        #py -3.12 -m streamlit run app.py