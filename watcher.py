#!/usr/bin/env python3
"""Record landings at Stockholm Bromma Airport from public ADS-B data."""
import argparse
import csv
import fcntl
import hashlib
import hmac
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import os
from pathlib import Path
import signal
import sys
import threading
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
import re
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
LAT, LON, ELEV = 59.3544, 17.9417, 47
RADIUS_NM = 10
POLL_S = 18
APPROACH_NM = 5.0
LANDING_NM = 1.5
APPROACH_AGL = 3000
LOW_AGL = 200
LOW_GS = 50
APPROACH_TTL = 300
DEDUPE_S = 1800
TZ = ZoneInfo("Europe/Stockholm")
ADSB_URL = f"https://api.adsb.lol/v2/point/{LAT}/{LON}/{RADIUS_NM}"
WIDE_LAT, WIDE_LON, WIDE_RADIUS_NM = 59.35, 17.94, 250
WIDE_URL = f"https://api.adsb.lol/v2/point/{WIDE_LAT}/{WIDE_LON}/{WIDE_RADIUS_NM}"
WIDE_POLL_S = 60
METAR_URL = "https://aviationweather.gov/api/data/metar?ids=ESSB&format=json"
ADSBDB_URL = "https://api.adsbdb.com/v0/callsign/{}"
# Official adsb.lol OpenAPI: GET /1/trace/recent/{icao_hex}, auth header x-api-key.
TRACE_URL = "https://api.adsb.lol/1/trace/recent/{}"
ROUTE_TIMEOUT = 5
TRACE_TIMEOUT = 5
DEST_ICAO = "ESSB"
TAKEOFF_TTL = 6 * 3600
AIRPORT_MATCH_NM = 8
DEPART_AGL = 500
DEPART_GS = 80
DEPART_NM = 3
AIRPORTS_PATH = BASE / "data" / "airports.json"
WEBHOOK_URL = "https://api2.cursor.sh/automations/webhook/37191ef0-020a-573e-8d29-291d4e8effd1"
BMA_LABEL = "Bromma (BMA)"

TYPES = {
    "AT76": "ATR 72-600", "AT75": "ATR 72-500", "AT72": "ATR 72",
    "AT73": "ATR 72-200", "AT43": "ATR 42-300", "AT45": "ATR 42-500",
    "AT46": "ATR 42-600",
    "E170": "Embraer E170", "E75L": "Embraer E175", "E75S": "Embraer E175",
    "E190": "Embraer E190", "E195": "Embraer E195", "E290": "Embraer E190-E2",
    "E295": "Embraer E195-E2", "E50P": "Embraer Phenom 100",
    "E55P": "Embraer Phenom 300", "E545": "Embraer Praetor 500",
    "E550": "Embraer Praetor 600", "E35L": "Embraer Legacy 600",
    "A318": "Airbus A318", "A319": "Airbus A319", "A320": "Airbus A320",
    "A321": "Airbus A321", "A19N": "Airbus A319neo", "A20N": "Airbus A320neo",
    "A21N": "Airbus A321neo", "BCS1": "Airbus A220-100", "BCS3": "Airbus A220-300",
    "B733": "Boeing 737-300", "B734": "Boeing 737-400", "B735": "Boeing 737-500",
    "B736": "Boeing 737-600", "B737": "Boeing 737-700", "B738": "Boeing 737-800",
    "B739": "Boeing 737-900", "B37M": "Boeing 737 MAX 7", "B38M": "Boeing 737 MAX 8",
    "B39M": "Boeing 737 MAX 9", "B3XM": "Boeing 737 MAX 10",
    "F2TH": "Falcon 2000", "FA50": "Falcon 50", "FA7X": "Falcon 7X",
    "FA8X": "Falcon 8X", "FA20": "Falcon 20", "F900": "Falcon 900", "FA10": "Falcon 10",
    "C56X": "Citation Excel", "C510": "Citation Mustang", "C525": "CitationJet",
    "C25A": "Citation CJ2", "C25B": "Citation CJ3", "C25C": "Citation CJ4",
    "C25M": "Citation M2", "C550": "Citation II", "C560": "Citation V",
    "C680": "Citation Sovereign", "C68A": "Citation Latitude",
    "C700": "Citation Longitude", "C750": "Citation X",
    "CL30": "Challenger 300", "CL35": "Challenger 350", "CL60": "Challenger 600",
    "GL5T": "Bombardier Global 5000", "GL7T": "Bombardier Global 7500",
    "GLEX": "Bombardier Global Express", "GLF4": "Gulfstream IV",
    "GLF5": "Gulfstream V", "GLF6": "Gulfstream G650", "GA5C": "Gulfstream G500",
    "GA6C": "Gulfstream G600", "GA7C": "Gulfstream G700",
    "PC12": "Pilatus PC-12", "PC24": "Pilatus PC-24", "SB20": "Saab 2000",
    "SF34": "Saab 340", "DH8A": "Dash 8-100", "DH8B": "Dash 8-200",
    "DH8C": "Dash 8-300", "DH8D": "Dash 8-400", "DHC6": "Twin Otter",
    "C172": "Cessna 172", "C152": "Cessna 152", "C182": "Cessna 182",
    "C208": "Cessna Caravan", "C210": "Cessna 210", "BE20": "King Air 200",
    "B350": "King Air 350", "BE9L": "King Air 90", "BE30": "King Air 300",
    "BE40": "Beechjet 400",
    "AC68": "Aero Commander 680", "AC6L": "Turbo Commander 690",
    "AC90": "Turbo Commander 690", "AC95": "Jetprop Commander 1000",
    "P180": "Piaggio P.180 Avanti",
    "P28A": "Piper PA-28", "PA31": "Piper Navajo", "PA34": "Piper Seneca",
    "PA46": "Piper PA-46",
    "SR20": "Cirrus SR20", "SR22": "Cirrus SR22", "SF50": "Cirrus Vision Jet",
    "DA40": "Diamond DA40", "DA42": "Diamond DA42", "DA62": "Diamond DA62",
    "TBM7": "Daher TBM 700", "TBM8": "Daher TBM 850", "TBM9": "Daher TBM 900",
    "LJ35": "Learjet 35", "LJ45": "Learjet 45", "LJ60": "Learjet 60",
    "LJ75": "Learjet 75", "H25B": "Hawker 800", "HA4T": "Hawker 4000",
    "HDJT": "HondaJet", "CRJ2": "Bombardier CRJ200", "CRJ7": "Bombardier CRJ700",
    "CRJ9": "Bombardier CRJ900", "CRJX": "Bombardier CRJ1000",
    "J328": "Dornier 328JET", "D328": "Dornier 328", "B190": "Beechcraft 1900",
    "F100": "Fokker 100", "F70": "Fokker 70",
    "EC20": "Airbus H120 helicopter", "EC30": "Airbus H130 helicopter",
    "EC35": "Airbus H135 helicopter", "EC45": "Airbus H145 helicopter",
    "H145": "Airbus H145 helicopter", "EC55": "Airbus H155 helicopter",
    "EC75": "Airbus H175 helicopter", "AS50": "Airbus AS350 helicopter",
    "AS55": "Airbus AS355 helicopter", "AS32": "Super Puma helicopter",
    "H60": "Black Hawk helicopter", "A109": "Leonardo AW109 helicopter",
    "A119": "Leonardo AW119 helicopter", "A139": "Leonardo AW139 helicopter",
    "A169": "Leonardo AW169 helicopter", "A189": "Leonardo AW189 helicopter",
    "B06": "Bell 206 helicopter", "B206": "Bell 206 helicopter",
    "B407": "Bell 407 helicopter", "B412": "Bell 412 helicopter",
    "B429": "Bell 429 helicopter", "R44": "Robinson R44 helicopter",
    "R22": "Robinson R22 helicopter", "R66": "Robinson R66 helicopter",
    "S76": "Sikorsky S-76 helicopter", "S92": "Sikorsky S-92 helicopter",
    "NH90": "NH90 helicopter",
}
HELICOPTERS = {
    "EC20", "EC30", "EC35", "EC45", "H145", "EC55", "EC75", "AS50", "AS55",
    "AS32", "H60", "A109", "A119", "A139", "A169", "A189", "B06", "B206",
    "B407", "B412", "B429", "R44", "R22", "R66", "S76", "S92", "NH90",
}
OPERATORS = {
    "BRX": "Braathens/BRA", "BRA": "Braathens/BRA", "SAS": "SAS",
    "FIN": "Finnair", "NAX": "Norwegian", "NSZ": "Norwegian", "NOZ": "Norwegian",
    "IBK": "Norwegian", "KLM": "KLM", "KLC": "KLM Cityhopper",
    "DLH": "Lufthansa", "CLH": "Lufthansa CityLine",
    "EWG": "Eurowings", "BAW": "British Airways", "AFR": "Air France",
    "BTI": "airBaltic", "ICE": "Icelandair", "WIF": "Widerøe", "LOT": "LOT Polish Airlines",
    "AUA": "Austrian Airlines", "SWR": "Swiss", "RYR": "Ryanair", "EZY": "easyJet",
    "WZZ": "Wizz Air", "SVF": "Swedish Air Force",
    "FXT": "Flexjet", "EJA": "NetJets", "NJE": "NetJets Europe", "VJT": "VistaJet",
    "JTD": "Jettime", "NYX": "Nyxair",
}
OVERRIDES = {
    "OY-FSG": {"type": "Saab 2000", "operator": "Frost Air for Skåne Aviation"},
}
FIELDS = ["ts", "hhmm", "hex", "callsign", "event", "from", "to", "type_plain", "reg", "operator", "line"]
log = logging.getLogger("bromma")


def num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def clean(v):
    return " ".join(v.split()) if isinstance(v, str) else ""


def distance_nm(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 3440.065 * 2 * math.asin(min(1.0, math.sqrt(a)))


def distance(ac):
    lat, lon = ac.get("lat"), ac.get("lon")
    if num(lat) and num(lon):
        return distance_nm(LAT, LON, lat, lon)
    return None


def load_airports(path=AIRPORTS_PATH):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as e:
        log.warning("Could not load airport list: %s", type(e).__name__)
        return []
    return data if isinstance(data, list) else []


AIRPORTS = load_airports()


def airport_label(airport):
    if not isinstance(airport, dict):
        return ""
    place = clean(airport.get("municipality")) or clean(airport.get("name"))
    if not place:
        return clean(airport.get("icao")).upper()
    iata = clean(airport.get("iata")).upper()
    return f"{place} ({iata})" if iata else place


def nearest_airport(lat, lon, max_nm=AIRPORT_MATCH_NM, airports=None):
    if not (num(lat) and num(lon)):
        return None
    best = None
    best_d = max_nm
    for airport in airports if airports is not None else AIRPORTS:
        try:
            d = distance_nm(lat, lon, float(airport["lat"]), float(airport["lon"]))
        except (KeyError, TypeError, ValueError):
            continue
        if d <= best_d:
            best, best_d = airport, d
    return best


def fmt_time(ts):
    return datetime.fromtimestamp(ts, TZ)


class Detector:
    def __init__(self, state=None):
        state = state or {}
        self.tracks = state.get("tracks", {})
        self.alerted = state.get("alerted", {})
        self.alerted_dep = state.get("alerted_dep", {})
        self.history = {}
        self.qnh = 1013.25

    def state(self):
        return {"tracks": self.tracks, "alerted": self.alerted, "alerted_dep": self.alerted_dep}

    def prune(self, now):
        for h in list(self.tracks):
            if now - self.tracks[h].get("seen", 0) > 600:
                del self.tracks[h]
                self.history.pop(h, None)
        for h in list(self.alerted):
            if now - self.alerted[h] >= DEDUPE_S:
                del self.alerted[h]
        for h in list(self.alerted_dep):
            if now - self.alerted_dep[h] >= DEDUPE_S:
                del self.alerted_dep[h]

    def update_snapshot(self, data, now=None):
        if not isinstance(data, dict):
            raise ValueError("ADS-B response is not an object")
        aircraft = data.get("ac")
        if aircraft is None and data.get("total") == 0:
            aircraft = []
        if not isinstance(aircraft, list):
            raise ValueError("ADS-B response has no aircraft list")
        wall = time.time() if now is None else now
        feed = data.get("now")
        if num(feed):
            feed = feed / 1000 if feed > 1e11 else feed
            if wall - feed > 120:
                raise ValueError("ADS-B response is stale")
            base = min(wall, feed)
        else:
            base = wall
        self.prune(wall)
        events = []
        for ac in aircraft:
            try:
                event = self.update(ac, base)
                if event:
                    events.append(event)
            except Exception:
                log.exception("Could not process an aircraft record")
        return events

    def update(self, ac, base):
        if not isinstance(ac, dict):
            return None
        h = clean(ac.get("hex")).lower()
        if not h:
            return None
        typ = clean(ac.get("t")).upper()
        cat = clean(ac.get("category")).upper()
        if cat in {"C1", "C2", "C3", "C4", "C5"} or typ in {"GND", "GRND", "SERV", "VEHI", "EMER"}:
            return None
        age = ac.get("seen_pos", ac.get("seen", 0))
        age = max(0, age) if num(age) else 0
        if age > 60:
            return None
        ts = base - age
        dst = distance(ac)
        if dst is None:
            return None
        alt = ac.get("alt_baro")
        if alt != "ground" and not num(alt):
            return None

        callsign, reg = clean(ac.get("flight")).upper(), clean(ac.get("r")).upper()
        old = self.tracks.get(h)
        # Keep identity across polls, but do not carry an old flight's callsign
        # into a newly identified flight.
        old = old or {}
        prev = old.get("last")
        if prev and ts <= prev["ts"] + 0.01:
            return None

        tr = old if old else {"callsign": "", "reg": "", "type": "", "helicopter": False}
        if reg and tr.get("reg") and reg != tr["reg"]:
            tr = {"callsign": "", "reg": "", "type": "", "helicopter": False}
            prev = None
        for key, value in (("callsign", callsign), ("reg", reg), ("type", typ)):
            if value:
                tr[key] = value
        if cat == "A7" or tr.get("type") in HELICOPTERS:
            tr["helicopter"] = True
        self.tracks[h] = tr

        ground = alt == "ground"
        agl = None if ground else alt + (self.qnh - 1013.25) * 27.3 - ELEV
        gs = ac.get("gs") if num(ac.get("gs")) else None
        rate = ac.get("baro_rate")
        if not num(rate):
            rate = ac.get("geom_rate") if num(ac.get("geom_rate")) else None
        cur = {"ts": ts, "agl": agl, "ground": ground, "dst": round(dst, 3), "gs": gs}
        tr["seen"] = base
        tr["last"] = cur
        hist = self.history.setdefault(h, [])
        hist.append(cur)
        del hist[:-12]

        approach = tr.get("approach")
        if approach and ts - approach["ts"] > APPROACH_TTL:
            tr.pop("approach", None)
            approach = None

        if not (tr.get("callsign") or tr.get("reg")):
            if ground:
                tr.pop("approach", None)
            return None

        corrected_delta = None
        if prev and not prev.get("ground") and not ground and num(prev.get("agl")):
            corrected_delta = agl - prev["agl"]

        # A go-around cancels the approach. A later descent can arm it again.
        if not ground and approach:
            climbing = (
                (rate is not None and rate >= 256 and (corrected_delta is None or corrected_delta >= -50))
                or (num(approach.get("min_agl")) and agl >= approach["min_agl"] + 250)
            )
            if climbing:
                tr.pop("approach", None)
                approach = None

        low = (
            not ground and agl is not None and agl <= LOW_AGL
            and gs is not None and gs <= LOW_GS
            and (rate is None or rate <= 128)
        )
        landed_state = ground or low
        if landed_state and dst <= LANDING_NM:
            tr["grounded"] = True

        if landed_state and dst <= LANDING_NM and approach:
            # Do not infer landing from an unchanged low/slow state.
            previous_airborne = prev is not None and not prev.get("ground")
            if previous_airborne:
                tr.pop("approach", None)
                last_alert = self.alerted.get(h)
                if last_alert is None or ts - last_alert >= DEDUPE_S:
                    self.alerted[h] = ts
                    return make_event(h, tr, ts)
                log.info("Suppressed duplicate landing for %s", h)
                return None

        climbed_out = (
            not ground and agl is not None and agl > DEPART_AGL
            and gs is not None and gs > DEPART_GS
            and dst <= DEPART_NM
        )
        if climbed_out and tr.get("grounded") and prev is not None:
            tr["grounded"] = False
            last_dep = self.alerted_dep.get(h)
            if last_dep is None or ts - last_dep >= DEDUPE_S:
                self.alerted_dep[h] = ts
                return make_departure(h, tr, ts)
            log.info("Suppressed duplicate departure for %s", h)
            return None

        if ground:
            tr.pop("approach", None)
            return None

        if dst > APPROACH_NM or agl > APPROACH_AGL:
            # Leaving the local approach area invalidates a previous approach
            # only when the aircraft is clearly outside it.
            tr.pop("approach", None)
            return None

        descending = (rate is not None and rate <= -64) or (
            corrected_delta is not None and corrected_delta <= -75
            and (rate is None or rate < 128)
        )
        # Refresh an existing approach while airborne near the airport, including
        # a brief level segment. A climb has already cancelled it above.
        if not landed_state and (descending or approach):
            minimum = agl
            if approach and num(approach.get("min_agl")):
                minimum = min(minimum, approach["min_agl"])
            tr["approach"] = {
                "ts": ts if descending else approach["ts"],
                "min_agl": minimum,
            }
        return None


def callsign_prefix(callsign):
    if len(callsign) >= 4 and callsign[:3].isalpha() and callsign[3].isalnum() and "-" not in callsign:
        return callsign[:3]
    return ""


def format_origin(origin):
    if not isinstance(origin, dict):
        return ""
    place = clean(origin.get("municipality")) or clean(origin.get("name"))
    if not place:
        return ""
    iata = clean(origin.get("iata_code")).upper()
    return f"{place} ({iata})" if iata else place


def ident_key(value):
    return clean(value).upper().replace("-", "").replace(" ", "")


def display_parts(callsign, type_plain, reg, operator):
    """Keep the registration once when a private flight uses it as the callsign."""
    callsign, reg = clean(callsign), clean(reg)
    if callsign and reg and ident_key(callsign) == ident_key(reg):
        return reg or callsign, type_plain, "", operator
    return callsign, type_plain, reg, operator


def landing_line(hhmm, callsign, origin, type_plain, reg, operator):
    ident, type_plain, reg, operator = display_parts(callsign, type_plain, reg, operator)
    head = ident
    if origin:
        head = f"{ident} from {origin}" if ident else f"from {origin}"
    details = ", ".join(x for x in (head, type_plain, reg, operator) if x)
    return f"{hhmm} BMA landing: {details}"


def departure_line(hhmm, callsign, dest, type_plain, reg, operator):
    ident, type_plain, reg, operator = display_parts(callsign, type_plain, reg, operator)
    head = ident
    if dest:
        head = f"{ident} to {dest}" if ident else f"to {dest}"
    details = ", ".join(x for x in (head, type_plain, reg, operator) if x)
    return f"{hhmm} BMA departure: {details}"


def arrived_line(hhmm, reg, code, dest):
    ident = " ".join(x for x in (reg, f"({code})" if code else "") if x)
    place = dest or "another airport"
    return f"{hhmm} {ident} from BMA landed in {place}".replace("  ", " ")


def empty_route():
    return {"from": "", "to": "", "airline": "", "origin_icao": "", "dest_icao": ""}


def parse_route(data):
    """Parse adsbdb route. Origin is kept only for ESSB arrivals; dest only for ESSB departures."""
    empty = empty_route()
    if not isinstance(data, dict):
        return empty
    route = data.get("response")
    if isinstance(route, dict):
        route = route.get("flightroute")
    if not isinstance(route, dict):
        return empty
    origin = route.get("origin") if isinstance(route.get("origin"), dict) else {}
    dest = route.get("destination") if isinstance(route.get("destination"), dict) else {}
    airline = route.get("airline") if isinstance(route.get("airline"), dict) else {}
    origin_icao = clean(origin.get("icao_code")).upper()
    dest_icao = clean(dest.get("icao_code")).upper()
    return {
        "from": format_origin(origin) if dest_icao == DEST_ICAO else "",
        "to": format_origin(dest) if origin_icao == DEST_ICAO else "",
        "airline": clean(airline.get("name")),
        "origin_icao": origin_icao,
        "dest_icao": dest_icao,
    }


def lookup_route(callsign, fetch=None, cache=None):
    """Look up a callsign route. Cached per run; failures become empty results."""
    callsign = clean(callsign).upper()
    empty = empty_route()
    if not callsign:
        return empty
    if cache is not None and callsign in cache:
        return cache[callsign]
    fetch = fetch or get_json
    url = ADSBDB_URL.format(urllib.parse.quote(callsign, safe=""))
    try:
        info = parse_route(fetch(url, timeout=ROUTE_TIMEOUT))
    except Exception as e:
        log.info("Route lookup skipped for %s: %s", callsign, type(e).__name__)
        info = empty
    if cache is not None:
        cache[callsign] = info
    return info


def identity_fields(tr):
    callsign = tr.get("callsign") or ""
    reg = tr.get("reg") or ""
    code = tr.get("type") or ""
    type_plain = TYPES.get(code, code)
    operator = ""
    prefix = callsign_prefix(callsign)
    if prefix:
        operator = OPERATORS.get(prefix, "")
    override = OVERRIDES.get(reg.upper(), {})
    type_plain = override.get("type", type_plain)
    operator = override.get("operator", operator)
    return callsign, reg, code, type_plain, operator


def apply_operator(event, info):
    prefix = callsign_prefix(event.get("callsign") or "")
    if not event.get("operator") and prefix not in OPERATORS:
        airline = (info or {}).get("airline") or ""
        if airline:
            event["operator"] = airline
    return event


def apply_route(event, info):
    event = dict(event)
    kind = event.get("event") or "landing"
    info = info or empty_route()
    apply_operator(event, info)
    if kind == "departure":
        dest = info.get("to") or event.get("to") or ""
        event["from"] = BMA_LABEL
        event["to"] = dest
        event["line"] = departure_line(
            event.get("hhmm") or "", event.get("callsign") or "", dest,
            event.get("type_plain") or "", event.get("reg") or "", event.get("operator") or "",
        )
        return event
    if kind == "arrived_elsewhere":
        event["line"] = arrived_line(
            event.get("hhmm") or "", event.get("reg") or event.get("callsign") or "",
            event.get("type_code") or "", event.get("to") or "",
        )
        return event
    origin = info.get("from") or event.get("from") or ""
    event["from"] = origin
    event["to"] = event.get("to") or BMA_LABEL
    event["line"] = landing_line(
        event.get("hhmm") or "", event.get("callsign") or "", origin,
        event.get("type_plain") or "", event.get("reg") or "", event.get("operator") or "",
    )
    return event


def make_event(h, tr, ts):
    callsign, reg, code, type_plain, operator = identity_fields(tr)
    local = fmt_time(ts)
    hhmm = local.strftime("%H:%M")
    origin = ""
    return {
        "ts": local.isoformat(timespec="seconds"),
        "hhmm": hhmm,
        "hex": h,
        "callsign": callsign,
        "event": "landing",
        "from": origin,
        "to": BMA_LABEL,
        "type_plain": type_plain,
        "reg": reg,
        "operator": operator,
        "line": landing_line(hhmm, callsign, origin, type_plain, reg, operator),
    }


def make_departure(h, tr, ts):
    callsign, reg, code, type_plain, operator = identity_fields(tr)
    local = fmt_time(ts)
    hhmm = local.strftime("%H:%M")
    return {
        "ts": local.isoformat(timespec="seconds"),
        "hhmm": hhmm,
        "hex": h,
        "callsign": callsign,
        "event": "departure",
        "from": BMA_LABEL,
        "to": "",
        "type_plain": type_plain,
        "type_code": code,
        "reg": reg,
        "operator": operator,
        "line": departure_line(hhmm, callsign, "", type_plain, reg, operator),
    }


def make_arrived(h, watch, airport, ts):
    local = fmt_time(ts)
    hhmm = local.strftime("%H:%M")
    dest = airport_label(airport)
    reg = watch.get("reg") or ""
    code = watch.get("type") or ""
    event = {
        "ts": local.isoformat(timespec="seconds"),
        "hhmm": hhmm,
        "hex": h,
        "callsign": watch.get("callsign") or "",
        "event": "arrived_elsewhere",
        "from": BMA_LABEL,
        "to": dest,
        "type_plain": TYPES.get(code, code),
        "type_code": code,
        "reg": reg,
        "operator": watch.get("operator") or "",
        "line": arrived_line(hhmm, reg or watch.get("callsign") or "", code, dest),
    }
    return event


def takeoff_from_trace(data, now=None):
    """Find the last ground-to-airborne transition in a readsb trace."""
    if not isinstance(data, dict):
        return None
    start = data.get("timestamp")
    points = data.get("trace")
    if not num(start) or not isinstance(points, list):
        return None
    wall = time.time() if now is None else now
    last_ground = None
    takeoff = None
    for point in points:
        if not isinstance(point, list) or len(point) < 4:
            continue
        offset, lat, lon, alt = point[0], point[1], point[2], point[3]
        if not (num(offset) and num(lat) and num(lon)):
            continue
        ts = start + offset
        ground = alt == "ground"
        if ground:
            last_ground = {"ts": ts, "lat": lat, "lon": lon}
            continue
        if last_ground is not None:
            takeoff = {"ts": ts, "lat": lat, "lon": lon}
            last_ground = None
    if not takeoff or wall - takeoff["ts"] > TAKEOFF_TTL:
        return None
    airport = nearest_airport(takeoff["lat"], takeoff["lon"])
    if not airport:
        return None
    return {"icao": airport["icao"], "label": airport_label(airport), "ts": takeoff["ts"]}


def lookup_trace_origin(hex_id, fetch=None, now=None):
    key = os.environ.get("ADSBLOL_API_KEY") or ""
    hex_id = clean(hex_id).lower()
    if not key or not re.fullmatch(r"[0-9a-f]{6}", hex_id):
        return ""
    fetch = fetch or get_json
    try:
        data = fetch(TRACE_URL.format(hex_id), timeout=TRACE_TIMEOUT)
        found = takeoff_from_trace(data, now=now)
        return (found or {}).get("label") or ""
    except Exception as e:
        log.info("Trace lookup skipped for %s: %s", hex_id, type(e).__name__)
        return ""


def atomic_json(path, obj):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def json_bytes(body):
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def retry_after(headers):
    if not headers:
        return 0
    value = headers.get("Retry-After")
    if not value:
        return 0
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
        except Exception:
            return 0


def webhook_body(event):
    return {
        "line": event["line"],
        "callsign": event["callsign"],
        "reg": event["reg"],
        "type": event["type_plain"],
        "operator": event["operator"],
        "time": event["hhmm"],
        "from": event.get("from") or "",
        "to": event.get("to") or "",
        "event": event.get("event") or "landing",
    }


def webhook_key():
    """HMAC key from WEBHOOK_SECRET, used as raw bytes (UTF-8), never logged."""
    value = os.environ.get("WEBHOOK_SECRET")
    if value is None or value == "":
        raise RuntimeError("WEBHOOK_SECRET is not set")
    return value.encode("utf-8")


def post_webhook(body, opener=None):
    raw = json_bytes(body)
    key = webhook_key()
    t = str(int(time.time()))
    sig = hmac.new(key, t.encode("ascii") + b"." + raw, hashlib.sha256).hexdigest()
    req = urllib.request.Request(
        WEBHOOK_URL, data=raw, method="POST",
        headers={"Content-Type": "application/json", "X-Bromma-Signature": f"t={t},v1={sig}",
                 "User-Agent": "bromma-watch/1.0"},
    )
    opener = opener or urllib.request.build_opener(NoRedirect())
    try:
        with opener.open(req, timeout=10) as response:
            status = response.status
            log.info("Webhook POST status=%s", status)
            return 200 <= status < 300, status, 0
    except urllib.error.HTTPError as e:
        delay = retry_after(e.headers)
        log.warning("Webhook POST status=%s", e.code)
        e.close()
        return False, e.code, delay
    except Exception as e:
        log.warning("Webhook POST status=none error=%s", type(e).__name__)
        return False, None, 0


def get_json(url, timeout=10):
    headers = {
        "User-Agent": "bromma-watch/1.0 (personal airport monitor)",
        "Accept": "application/json",
    }
    if "api.adsb.lol" in url:
        key = os.environ.get("ADSBLOL_API_KEY") or ""
        if key:
            headers["x-api-key"] = key
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


class AreaTracker:
    """Wide-area takeoff memory and follow-up landings after Bromma departures."""

    def __init__(self, state=None):
        state = state or {}
        self.tracks = state.get("area_tracks", {})
        self.takeoffs = state.get("takeoffs", {})
        self.watch = state.get("watch_arrivals", {})
        self.alerted_arrive = state.get("alerted_arrive", {})

    def state(self):
        return {
            "area_tracks": self.tracks,
            "takeoffs": self.takeoffs,
            "watch_arrivals": self.watch,
            "alerted_arrive": self.alerted_arrive,
        }

    def prune(self, now):
        for h in list(self.tracks):
            if now - self.tracks[h].get("seen", 0) > 1800:
                del self.tracks[h]
        for h in list(self.takeoffs):
            if now - self.takeoffs[h].get("ts", 0) > TAKEOFF_TTL:
                del self.takeoffs[h]
        for h in list(self.watch):
            if now - self.watch[h].get("ts", 0) > TAKEOFF_TTL:
                del self.watch[h]
        for h in list(self.alerted_arrive):
            if now - self.alerted_arrive[h] >= DEDUPE_S:
                del self.alerted_arrive[h]

    def watch_departure(self, event):
        if event.get("to"):
            self.watch.pop(event["hex"], None)
            return
        self.watch[event["hex"]] = {
            "ts": time.time(),
            "callsign": event.get("callsign") or "",
            "reg": event.get("reg") or "",
            "type": event.get("type_code") or "",
            "operator": event.get("operator") or "",
        }

    def update_snapshot(self, data, now=None):
        if not isinstance(data, dict):
            raise ValueError("ADS-B response is not an object")
        aircraft = data.get("ac")
        if aircraft is None and data.get("total") == 0:
            aircraft = []
        if not isinstance(aircraft, list):
            raise ValueError("ADS-B response has no aircraft list")
        wall = time.time() if now is None else now
        self.prune(wall)
        events = []
        for ac in aircraft:
            try:
                event = self.update(ac, wall)
                if event:
                    events.append(event)
            except Exception:
                log.exception("Could not process a wide-area aircraft record")
        return events

    def update(self, ac, wall):
        if not isinstance(ac, dict):
            return None
        h = clean(ac.get("hex")).lower()
        if not h:
            return None
        typ = clean(ac.get("t")).upper()
        cat = clean(ac.get("category")).upper()
        if cat in {"C1", "C2", "C3", "C4", "C5"} or typ in {"GND", "GRND", "SERV", "VEHI", "EMER"}:
            return None
        lat, lon = ac.get("lat"), ac.get("lon")
        if not (num(lat) and num(lon)):
            return None
        alt = ac.get("alt_baro")
        if alt != "ground" and not num(alt):
            return None
        gs = ac.get("gs") if num(ac.get("gs")) else None
        rate = ac.get("baro_rate") if num(ac.get("baro_rate")) else ac.get("geom_rate")
        rate = rate if num(rate) else None
        ground = alt == "ground"
        agl = None if ground else alt - 47
        airport = nearest_airport(lat, lon)
        prev = self.tracks.get(h) or {}
        callsign, reg = clean(ac.get("flight")).upper(), clean(ac.get("r")).upper()
        tr = {
            "seen": wall,
            "ground": ground,
            "lat": lat,
            "lon": lon,
            "agl": agl,
            "gs": gs,
            "callsign": callsign or prev.get("callsign") or "",
            "reg": reg or prev.get("reg") or "",
            "type": typ or prev.get("type") or "",
        }
        self.tracks[h] = tr

        took_off = False
        if prev.get("ground") and not ground:
            took_off = True
        elif not prev and not ground and airport and agl is not None and agl <= 1500 and rate is not None and rate >= 256:
            took_off = True
        if took_off and airport:
            self.takeoffs[h] = {
                "ts": wall,
                "icao": airport["icao"],
                "label": airport_label(airport),
                "lat": lat,
                "lon": lon,
            }

        watch = self.watch.get(h)
        if not watch:
            return None
        if wall - watch.get("ts", 0) > TAKEOFF_TTL:
            self.watch.pop(h, None)
            return None
        low = (not ground and agl is not None and agl <= LOW_AGL and gs is not None and gs <= LOW_GS)
        landed = ground or low
        previous_airborne = prev and not prev.get("ground")
        if landed and previous_airborne and airport and airport.get("icao") != DEST_ICAO:
            last = self.alerted_arrive.get(h)
            if last is None or wall - last >= DEDUPE_S:
                self.alerted_arrive[h] = wall
                self.watch.pop(h, None)
                return make_arrived(h, watch, airport, wall)
        if landed and airport and airport.get("icao") == DEST_ICAO:
            self.watch.pop(h, None)
        return None


class Watcher:
    def __init__(self, directory=BASE, dry_run=False):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.dry_run = dry_run
        self.stop = threading.Event()
        self.lock = threading.RLock()
        self.state_path = self.directory / ("dry-run-state.json" if dry_run else "state.json")
        self.jsonl = self.directory / "landings.jsonl"
        self.csv = self.directory / "landings.csv"
        state = {}
        if self.state_path.exists():
            try:
                state = json.loads(self.state_path.read_text(encoding="utf-8"))
                if not isinstance(state, dict):
                    raise ValueError("invalid state")
            except Exception as e:
                log.error("Could not read state (%s); preserving corrupt file", type(e).__name__)
                backup = self.state_path.with_name(self.state_path.name + f".corrupt-{int(time.time())}")
                os.replace(self.state_path, backup)
                state = {}
        self.detector = Detector(state)
        self.area = AreaTracker(state)
        self.pending = state.get("pending", [])
        self.outbox = state.get("outbox", [])
        self.failures = 0
        self.wide_failures = 0
        self.last_metar = 0
        self.last_wide = 0
        self.wide_backoff_until = 0
        self.route_cache = {}
        self.trace_cache = {}

    def save(self):
        with self.lock:
            state = self.detector.state()
            state.update(self.area.state())
            state["pending"] = self.pending
            state["outbox"] = self.outbox
            atomic_json(self.state_path, state)

    def initialize(self):
        if not self.dry_run:
            self.jsonl.touch(exist_ok=True)
            if not self.csv.exists() or self.csv.stat().st_size == 0:
                with open(self.csv, "a", encoding="utf-8", newline="") as f:
                    csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore").writeheader()
            self.flush_pending()

    def enrich_event(self, event, fetch=None):
        event = dict(event)
        kind = event.get("event") or "landing"
        info = lookup_route(event.get("callsign") or "", fetch=fetch, cache=self.route_cache)
        if kind == "landing" and not info.get("from"):
            takeoff = self.area.takeoffs.get(event.get("hex") or "")
            if takeoff and time.time() - takeoff.get("ts", 0) <= TAKEOFF_TTL:
                event["from"] = takeoff.get("label") or ""
            if not event.get("from"):
                hex_id = event.get("hex") or ""
                if hex_id in self.trace_cache:
                    event["from"] = self.trace_cache[hex_id]
                else:
                    label = lookup_trace_origin(hex_id, fetch=fetch)
                    self.trace_cache[hex_id] = label
                    event["from"] = label
        event = apply_route(event, info)
        if kind == "departure":
            self.area.watch_departure(event)
        if kind == "landing":
            self.area.watch.pop(event.get("hex") or "", None)
        return event

    def flush_pending(self):
        with self.lock:
            while self.pending:
                event = self.enrich_event(self.pending[0])
                self.pending[0] = event
                if self.dry_run:
                    print(json.dumps(event, ensure_ascii=False), flush=True)
                else:
                    exists = False
                    # The recovery path checks existing records to avoid duplicates
                    # if the process stopped between writing and saving state.
                    with open(self.jsonl, "rb+") as f:
                        f.seek(0, os.SEEK_END)
                        size = f.tell()
                        f.seek(max(0, size - 262144))
                        tail = f.read()
                    for raw in tail.splitlines():
                        try:
                            if json.loads(raw) == event:
                                exists = True
                                break
                        except (ValueError, UnicodeDecodeError):
                            pass
                    if not exists:
                        with open(self.jsonl, "ab") as f:
                            if tail and not tail.endswith(b"\n"):
                                f.write(b"\n")
                            f.write(json_bytes(event) + b"\n")
                            f.flush()
                            os.fsync(f.fileno())
                    exists_csv = False
                    with open(self.csv, "r", encoding="utf-8", newline="") as f:
                        for row in csv.DictReader(f):
                            if row.get("hex") == event["hex"] and row.get("ts") == event["ts"]:
                                exists_csv = True
                                break
                    if not exists_csv:
                        with open(self.csv, "a", encoding="utf-8", newline="") as f:
                            w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
                            if f.tell() == 0:
                                w.writeheader()
                            w.writerow(event)
                            f.flush()
                            os.fsync(f.fileno())
                    log.info("Event recorded hex=%s: %s", event["hex"], event["line"])
                    self.outbox.append({"event": event, "attempts": 0, "next": 0})
                self.pending.pop(0)
                self.save()

    def refresh_weather(self, now):
        if now - self.last_metar < 900:
            return
        self.last_metar = now
        try:
            data = get_json(METAR_URL, timeout=5)
            m = data[0]
            qnh = m.get("altim")
            obs = m.get("obsTime")
            if not num(qnh) or not 900 <= qnh <= 1080:
                raise ValueError("missing or invalid QNH")
            if num(obs) and now - obs > 7200:
                raise ValueError("stale weather")
            self.detector.qnh = float(qnh)
            self.weather_ok = now
            log.info("Bromma QNH %.0f hPa", qnh)
        except Exception as e:
            log.warning("Weather poll error: %s: %s", type(e).__name__, e)
            self.last_metar = now - 600
            if now - getattr(self, "weather_ok", 0) > 7200:
                self.detector.qnh = 1013.25

    def poll(self, fetch=get_json, now=None):
        try:
            self.flush_pending()
            data = fetch(ADSB_URL)
            wall = time.time() if now is None else now
            with self.lock:
                events = self.detector.update_snapshot(data, wall)
                self.area.update_snapshot(data, wall)
                self.pending.extend(events)
                self.save()
            self.flush_pending()
            self.failures = 0
            count = len(data.get("ac") or [])
            log.info("Poll OK: %d aircraft, %d new events", count, len(events))
            if self.dry_run:
                print(f"Poll OK: {count} aircraft, {len(events)} new events", file=sys.stderr, flush=True)
            return POLL_S
        except urllib.error.HTTPError as e:
            delay = retry_after(e.headers)
            log.error("Poll error: HTTP %s", e.code)
            e.close()
        except Exception as e:
            delay = 0
            log.error("Poll error: %s: %s", type(e).__name__, e)
        self.failures += 1
        backoff = min(300, 20 * 2 ** min(self.failures - 1, 4))
        wait = max(backoff, min(delay, 3600))
        log.info("Backing off for %.0f seconds", wait)
        return wait

    def poll_wide(self, fetch=get_json, now=None):
        wall = time.time() if now is None else now
        if wall < self.wide_backoff_until:
            return
        try:
            data = fetch(WIDE_URL)
            with self.lock:
                events = self.area.update_snapshot(data, wall)
                self.pending.extend(events)
                self.save()
            self.flush_pending()
            self.wide_failures = 0
            self.last_wide = wall
            log.info("Wide poll OK: %d aircraft, %d new events", len(data.get("ac") or []), len(events))
        except urllib.error.HTTPError as e:
            delay = retry_after(e.headers)
            log.error("Wide poll error: HTTP %s", e.code)
            e.close()
            self.wide_failures += 1
            backoff = min(300, 20 * 2 ** min(self.wide_failures - 1, 4))
            self.wide_backoff_until = wall + max(backoff, min(delay, 3600))
            self.last_wide = wall
        except Exception as e:
            log.error("Wide poll error: %s: %s", type(e).__name__, e)
            self.wide_failures += 1
            backoff = min(300, 20 * 2 ** min(self.wide_failures - 1, 4))
            self.wide_backoff_until = wall + backoff
            self.last_wide = wall

    def deliver_due(self):
        if self.dry_run:
            return
        with self.lock:
            now = time.time()
            item = next((x for x in self.outbox if x["next"] <= now), None)
            if item is None:
                return False
            item["attempts"] += 1
            attempt = item["attempts"]
            event = item["event"]
            self.save()
        ok, status, delay = post_webhook(webhook_body(event))
        with self.lock:
            if ok or attempt >= 4:
                self.outbox.remove(item)
                if not ok:
                    log.error("Webhook delivery abandoned after %d attempts; event remains in local logs: %s",
                              attempt, event["line"])
            else:
                item["next"] = time.time() + max(5 * 3 ** (attempt - 1), min(delay, 300))
            self.save()
        return True

    def delivery_loop(self):
        while not self.stop.is_set():
            try:
                sent = self.deliver_due()
                if not sent:
                    self.stop.wait(1)
            except Exception:
                log.exception("Webhook worker error")
                self.stop.wait(5)

    def run(self, once=False, duration=0):
        self.initialize()
        thread = None
        if not self.dry_run:
            thread = threading.Thread(target=self.delivery_loop, name="webhook", daemon=True)
            thread.start()
        deadline = time.monotonic() + duration if duration and duration > 0 else None
        log.info("Watcher started pid=%d dry_run=%s duration=%s", os.getpid(), self.dry_run, duration or "unlimited")
        try:
            while not self.stop.is_set():
                if deadline is not None and time.monotonic() >= deadline:
                    log.info("Duration reached; stopping cleanly")
                    break
                started = time.monotonic()
                try:
                    self.refresh_weather(time.time())
                    delay = self.poll()
                    now = time.time()
                    if now - self.last_wide >= WIDE_POLL_S:
                        self.poll_wide()
                except Exception:
                    log.exception("Unexpected watcher error")
                    delay = 30
                if once:
                    break
                wait = max(1, delay - (time.monotonic() - started)) if not self.failures else delay
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        log.info("Duration reached; stopping cleanly")
                        break
                    wait = min(wait, remaining)
                self.stop.wait(wait)
        finally:
            self.stop.set()
            if thread is not None:
                thread.join(timeout=15)
            try:
                self.save()
            except Exception:
                log.exception("Could not save state on exit")
            log.info("Watcher stopped")


def setup_logging(directory, dry_run):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / ("dry-run.log" if dry_run else "watcher.log")
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    handler = RotatingFileHandler(path, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(formatter)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    log.setLevel(logging.INFO)
    log.handlers.clear()
    log.addHandler(handler)
    log.addHandler(console)


def default_directory():
    env = os.environ.get("WATCHER_DIR")
    return Path(env) if env else BASE


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dry-run", action="store_true", help="print landings; do not send webhooks or write live landing logs")
    p.add_argument("--once", action="store_true", help="perform one poll and exit")
    p.add_argument("--duration", type=float, default=0, help="seconds to run before exiting cleanly; 0 means until stopped")
    p.add_argument("--directory", default=None, help="state and log directory (default: WATCHER_DIR or the script directory)")
    args = p.parse_args()
    directory = Path(args.directory) if args.directory else default_directory()
    setup_logging(directory, args.dry_run)
    if not args.dry_run:
        try:
            webhook_key()
        except RuntimeError as e:
            log.error("%s", e)
            return 1
    lock_path = directory / ("dry-run.lock" if args.dry_run else "watcher.lock")
    lock = open(lock_path, "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Watcher is already running.", file=sys.stderr)
        return 1
    pid_path = directory / ("dry-run.pid" if args.dry_run else "watcher.pid")
    pid_path.write_text(str(os.getpid()) + "\n")
    try:
        w = Watcher(directory, args.dry_run)
        def stop(signum, frame):
            w.stop.set()
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        w.run(once=args.once, duration=args.duration)
        return 1 if args.once and w.failures else 0
    finally:
        try:
            if pid_path.read_text().strip() == str(os.getpid()):
                pid_path.unlink()
        except OSError:
            pass
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
