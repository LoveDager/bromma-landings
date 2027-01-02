#!/usr/bin/env python3
import csv
import hashlib
import hmac
import json
import os
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import watcher as w

T0 = 1798624800.0

def ac(distance_nm=1.0, alt=600, rate=-600, gs=110, **kw):
    a = {
        "hex": "4abcde", "flight": "BRX123  ", "r": "SE-MKA", "t": "AT76",
        "alt_baro": alt, "baro_rate": rate, "gs": gs,
        "lat": w.LAT - distance_nm * 0.573576 / 60,
        "lon": w.LON + distance_nm * 0.819152 / (60 * 0.5098),
        "category": "A3", "seen_pos": 0,
    }
    a.update(kw)
    return a

class DetectionTests(unittest.TestCase):
    def run_track(self, track, d=None):
        d = d or w.Detector()
        events = []
        for i, a in enumerate(track):
            t = T0 + i * 18
            events += d.update_snapshot({"ac": [a], "now": t * 1000, "total": 1}, t)
        return events

    def test_bromma_landing_and_dedupe(self):
        track = [
            ac(4.8, 1600), ac(3.8, 1250), ac(2.8, 900),
            ac(1.8, 550), ac(0.8, 250), ac(0.1, "ground", 0, 60),
            ac(0.2, "ground", 0, 10),
            ac(1.0, 400, -400), ac(0.1, "ground", 0, 20),
        ]
        d = w.Detector()
        events = self.run_track(track, d)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["callsign"], "BRX123")
        self.assertTrue(events[0]["line"].endswith("BMA landing: BRX123, ATR 72-600, SE-MKA, Braathens/BRA"))
        self.assertEqual(events[0]["from"], "")
        self.assertEqual(list(events[0]), w.FIELDS)
        restored = w.Detector(json.loads(json.dumps(d.state())))
        t = T0 + 400
        self.assertIsNone(restored.update(ac(1, 400), t))
        self.assertIsNone(restored.update(ac(.1, "ground", 0, 10), t + 18))

    def test_landing_after_dedupe_window(self):
        d = w.Detector()
        self.assertEqual(len(self.run_track([ac(1, 400), ac(.1, "ground", 0, 20)], d)), 1)
        t = T0 + 2000
        self.assertIsNone(d.update(ac(1, 400), t))
        self.assertIsNotNone(d.update(ac(.1, "ground", 0, 20), t + 18))

    def test_arlanda_arrival(self):
        arlanda = [
            ac(4, 4500, -1000, 220), ac(2, 3500, -900, 210),
            ac(1, 2500, -800, 200), ac(4, 1800, -800, 190),
            ac(8, 1000, -800, 150),
            ac(0, "ground", 0, 30, lat=59.6519, lon=17.9186),
        ]
        self.assertEqual(self.run_track(arlanda), [])
        self.assertEqual(self.run_track([ac(4, 1400), ac(2, 800), ac(1.7, "ground", 0, 40)]), [])

    def test_parked_and_departing(self):
        events = self.run_track([
            ac(.2, "ground", 0, 0), ac(.2, "ground", 0, 0),
            ac(.1, "ground", 0, 40), ac(.4, 150, 900, 45),
            ac(1.2, 500, 1200, 120), ac(3, 1200, 1200, 150),
        ])
        self.assertTrue(all(e.get("event") != "landing" for e in events))

    def test_go_around(self):
        track = [
            ac(4, 1400), ac(3, 1050), ac(2, 700), ac(1, 350),
            ac(.1, 300, 1000, 120), ac(-1, 700, 1200, 140),
        ]
        d = w.Detector()
        self.assertEqual(self.run_track(track, d), [])
        self.assertNotIn("approach", d.tracks["4abcde"])
        self.assertIsNone(d.update(ac(.1, "ground", 0, 10), T0 + 120))
        track2 = [ac(.8, 300), ac(.1, "ground", 0, 30)]
        self.assertEqual(len(self.run_track(track + track2, w.Detector())), 1)

    def test_low_altitude_fallback_and_helicopter(self):
        self.assertEqual(len(self.run_track([
            ac(2, 700), ac(.8, 300), ac(.1, 80, 0, 35), ac(.1, "ground", 0, 0)
        ])), 1)
        heli = dict(t="EC35", category="A7", flight="ABC123", r="SE-JAA")
        self.assertEqual(len(self.run_track([
            ac(1, 600, -300, 65, **heli), ac(.2, 350, -200, 30, **heli),
            ac(.1, 100, -100, 5, **heli),
        ])), 1)

    def test_short_final_not_landing(self):
        self.assertEqual(self.run_track([ac(2, 650), ac(.7, 250, -650, 105), ac(.4, 150, -600, 100)]), [])

    def test_vehicles_and_unidentified(self):
        self.assertEqual(self.run_track([
            ac(.2, "ground", 0, 10, category="C2"),
            ac(.1, "ground", 0, 0, category="C2"),
        ]), [])
        self.assertEqual(self.run_track([
            ac(1, 400, category="C1"), ac(.1, "ground", 0, 0, category="C1")
        ]), [])
        self.assertEqual(self.run_track([
            ac(1, 400, flight="", r=""), ac(.1, "ground", 0, 0, flight="", r="")
        ]), [])

    def test_override_and_missing_fields(self):
        kw = dict(r="OY-FSG", t="F2TH", flight="TEST1")
        e = self.run_track([ac(1, 400, **kw), ac(.1, "ground", 0, 20, **kw)])[0]
        self.assertEqual(e["type_plain"], "Saab 2000")
        self.assertEqual(e["operator"], "Frost Air for Skåne Aviation")
        e = w.make_event("abc", {"reg": "SE-ABC", "type": "ZZZZ"}, T0)
        self.assertTrue(e["line"].endswith("BMA landing: ZZZZ, SE-ABC"))
        self.assertNotIn("None", e["line"])
        self.assertEqual(w.fmt_time(T0).utcoffset().total_seconds(), 3600)

    def test_ac90_and_missing_type_names(self):
        self.assertEqual(w.TYPES["AC90"], "Turbo Commander 690")
        for code, name in (
            ("AC68", "Aero Commander 680"), ("AC6L", "Turbo Commander 690"),
            ("AC95", "Jetprop Commander 1000"), ("BE30", "King Air 300"),
            ("P180", "Piaggio P.180 Avanti"), ("PA34", "Piper Seneca"),
            ("BE20", "King Air 200"), ("C525", "CitationJet"),
            ("E55P", "Embraer Phenom 300"), ("GLF5", "Gulfstream V"),
            ("P180", "Piaggio P.180 Avanti"), ("EC45", "Airbus H145 helicopter"),
        ):
            self.assertEqual(w.TYPES[code], name)
        e = w.make_event("abc", {"callsign": "SEABC", "reg": "SE-ABC", "type": "AC90"}, T0)
        self.assertEqual(e["type_plain"], "Turbo Commander 690")
        self.assertIn("Turbo Commander 690", e["line"])
        self.assertNotIn("AC90", e["line"])

    def test_private_callsign_does_not_repeat_registration(self):
        e = w.make_event("abc", {"callsign": "SEABC", "reg": "SE-ABC", "type": "AC90"}, T0)
        self.assertTrue(e["line"].endswith("BMA landing: SE-ABC, Turbo Commander 690"))
        self.assertEqual(e["line"].count("SE-ABC"), 1)
        self.assertNotIn("SEABC", e["line"])
        dep = w.make_departure("abc", {"callsign": "OYABC", "reg": "OY-ABC", "type": "CL35"}, T0)
        self.assertTrue(dep["line"].endswith("BMA departure: OY-ABC, Challenger 350"))
        self.assertEqual(dep["line"].count("OY-ABC"), 1)
        named = w.make_event("abc", {"callsign": "BRX123", "reg": "SE-MKA", "type": "AT76"}, T0)
        self.assertIn("BRX123", named["line"])
        self.assertIn("SE-MKA", named["line"])

    def test_expiry_and_stale(self):
        d = w.Detector()
        d.update(ac(1, 400), T0)
        self.assertIsNone(d.update(ac(.1, "ground", 0, 10), T0 + 301))
        d = w.Detector()
        self.assertEqual(d.update_snapshot({"ac": [ac(1, 400, seen_pos=100)]}, T0), [])

    def test_pressure_correction(self):
        d = w.Detector()
        d.qnh = 996
        events = self.run_track([ac(1, 850), ac(.1, 600, 0, 30)], d)
        self.assertEqual(len(events), 1)

class StorageTests(unittest.TestCase):
    def test_live_storage_and_dry_run(self):
        for dry in (False, True):
            with self.subTest(dry=dry), tempfile.TemporaryDirectory() as tmp:
                watcher = w.Watcher(tmp, dry_run=dry)
                watcher.initialize()
                with mock.patch.object(w, "lookup_route", return_value={"from": "", "airline": ""}), mock.patch.object(w, "post_webhook", return_value=(True, 200, 0)) as post:
                    watcher.poll(lambda _: {"ac": [ac(1, 400)]}, T0)
                    watcher.poll(lambda _: {"ac": [ac(.1, "ground", 0, 20)]}, T0 + 18)
                    watcher.deliver_due()
                if dry:
                    post.assert_not_called()
                    self.assertFalse(Path(tmp, "landings.jsonl").exists())
                    self.assertFalse(Path(tmp, "landings.csv").exists())
                else:
                    post.assert_called_once()
                    rows = [json.loads(x) for x in Path(tmp, "landings.jsonl").read_text().splitlines()]
                    self.assertEqual(len(rows), 1)
                    with open(Path(tmp, "landings.csv")) as f:
                        self.assertEqual(list(csv.DictReader(f)), rows)
                    self.assertEqual(set(post.call_args.args[0]), {"line", "callsign", "reg", "type", "operator", "time", "from", "to", "event"})

    def test_poll_backoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            watcher = w.Watcher(tmp, dry_run=True)
            def fail(_):
                raise TimeoutError("test timeout")
            self.assertEqual(watcher.poll(fail), 20)
            self.assertEqual(watcher.poll(fail), 40)
            self.assertEqual(watcher.poll(lambda _: {"ac": []}), 18)

    def test_webhook_retries_mocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            watcher = w.Watcher(tmp)
            watcher.initialize()
            watcher.outbox.append({"event": w.make_event("a", {"reg": "SE-ABC"}, T0), "attempts": 0, "next": 0})
            with mock.patch.object(w, "post_webhook", return_value=(False, 503, 0)) as post:
                for _ in range(6):
                    if watcher.outbox:
                        watcher.outbox[0]["next"] = 0
                    watcher.deliver_due()
                self.assertEqual(post.call_count, 4)
                self.assertEqual(watcher.outbox, [])

    def test_signature_mocked(self):
        response = mock.MagicMock()
        response.__enter__.return_value.status = 200
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.dict(os.environ, {"WEBHOOK_SECRET": "dummy"}, clear=False), mock.patch.object(w.time, "time", return_value=12345):
            self.assertTrue(w.post_webhook({"test": True}, opener=opener)[0])
        req = opener.open.call_args.args[0]
        expected = hmac.new(b"dummy", b"12345." + req.data, hashlib.sha256).hexdigest()
        self.assertEqual(req.get_header("X-bromma-signature"), "t=12345,v1=" + expected)

    def test_webhook_secret_required_and_utf8_bytes(self):
        with mock.patch.dict(os.environ, {"WEBHOOK_SECRET": ""}, clear=False):
            os.environ.pop("WEBHOOK_SECRET", None)
            with self.assertRaises(RuntimeError):
                w.webhook_key()
        secret = "nøgle-with-bytes"
        with mock.patch.dict(os.environ, {"WEBHOOK_SECRET": secret}, clear=False):
            self.assertEqual(w.webhook_key(), secret.encode("utf-8"))

    def test_state_roundtrip_across_watcher_instances(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = w.Watcher(tmp)
            first.initialize()
            with mock.patch.object(w, "lookup_route", return_value={"from": "", "airline": ""}), mock.patch.object(w, "post_webhook", return_value=(True, 200, 0)):
                first.poll(lambda _: {"ac": [ac(1, 400)]}, T0)
                first.poll(lambda _: {"ac": [ac(.1, "ground", 0, 20)]}, T0 + 18)
                first.deliver_due()
            first.save()
            second = w.Watcher(tmp)
            self.assertIn("4abcde", second.detector.alerted)
            with mock.patch.object(w, "lookup_route", return_value={"from": "", "airline": ""}), mock.patch.object(w, "post_webhook", return_value=(True, 200, 0)) as post:
                second.poll(lambda _: {"ac": [ac(1, 400)]}, T0 + 36)
                second.poll(lambda _: {"ac": [ac(.1, "ground", 0, 20)]}, T0 + 54)
                second.deliver_due()
                post.assert_not_called()

    def test_duration_stops_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            watcher = w.Watcher(tmp, dry_run=True)
            with mock.patch.object(watcher, "refresh_weather"), mock.patch.object(watcher, "poll", return_value=18), mock.patch.object(watcher, "poll_wide"):
                started = time.monotonic()
                watcher.run(duration=0.4)
                self.assertLess(time.monotonic() - started, 5)
                self.assertTrue(watcher.stop.is_set())


def route_payload(dest="ESSB", municipality="Visby", name="Visby Airport", iata="VBY", airline="NyxAir"):
    return {
        "response": {
            "flightroute": {
                "airline": {"name": airline, "icao": "NYX"},
                "origin": {
                    "municipality": municipality,
                    "name": name,
                    "iata_code": iata,
                    "icao_code": "ESSV",
                },
                "destination": {"icao_code": dest, "iata_code": "BMA", "municipality": "Stockholm"},
            }
        }
    }


class RouteTests(unittest.TestCase):
    def test_nyx_origin_and_operator_in_line_and_webhook(self):
        event = w.make_event("abc", {"callsign": "NYX805", "reg": "ES-NTA", "type": "AT45"}, T0)
        self.assertEqual(event["operator"], "Nyxair")
        info = w.parse_route(route_payload())
        enriched = w.apply_route(event, info)
        self.assertEqual(enriched["from"], "Visby (VBY)")
        self.assertEqual(enriched["operator"], "Nyxair")
        self.assertTrue(enriched["line"].endswith("BMA landing: NYX805 from Visby (VBY), ATR 42-500, ES-NTA, Nyxair"))
        body = w.webhook_body(enriched)
        self.assertEqual(body["from"], "Visby (VBY)")
        self.assertEqual(body["operator"], "Nyxair")

    def test_municipality_falls_back_to_airport_name(self):
        info = w.parse_route(route_payload(municipality="", name="Visby Airport", iata="VBY"))
        self.assertEqual(info["from"], "Visby Airport (VBY)")
        info = w.parse_route(route_payload(municipality="Visby", iata=""))
        self.assertEqual(info["from"], "Visby")

    def test_wrong_destination_omits_origin(self):
        info = w.parse_route(route_payload(dest="ESSA"))
        self.assertEqual(info["from"], "")
        self.assertEqual(info["to"], "")
        event = w.apply_route(w.make_event("abc", {"callsign": "NYX805", "reg": "ES-NTA", "type": "AT45"}, T0), info)
        self.assertEqual(event["from"], "")
        self.assertNotIn(" from ", event["line"])

    def test_known_operator_beats_adsbdb_airline(self):
        event = w.make_event("abc", {"callsign": "BRX123", "reg": "SE-MKA", "type": "AT76"}, T0)
        info = w.parse_route(route_payload(municipality="Malmö", name="Malmö Sturup Airport", iata="MMX", airline="Buffalo Express Airlines"))
        enriched = w.apply_route(event, info)
        self.assertEqual(enriched["operator"], "Braathens/BRA")
        self.assertNotIn("Buffalo", enriched["line"])
        self.assertIn("from Malmö (MMX)", enriched["line"])

    def test_unknown_prefix_can_use_airline_name(self):
        event = w.make_event("abc", {"callsign": "ZZZ99", "reg": "SE-ZZZ", "type": "AT76"}, T0)
        self.assertEqual(event["operator"], "")
        enriched = w.apply_route(event, {"from": "Visby (VBY)", "airline": "Example Air"})
        self.assertEqual(enriched["operator"], "Example Air")

    def test_lookup_caches_and_uses_short_timeout(self):
        calls = []

        def fetch(url, timeout=10):
            calls.append((url, timeout))
            return route_payload()

        cache = {}
        first = w.lookup_route("NYX805", fetch=fetch, cache=cache)
        second = w.lookup_route("nyx805", fetch=fetch, cache=cache)
        self.assertEqual(first["from"], "Visby (VBY)")
        self.assertEqual(second, first)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], 5)
        self.assertIn("/callsign/NYX805", calls[0][0])

    def test_lookup_404_timeout_and_error_omit_origin(self):
        def not_found(url, timeout=10):
            raise urllib.error.HTTPError(url, 404, "Not Found", hdrs=None, fp=None)

        def timed_out(url, timeout=10):
            raise TimeoutError("slow")

        cache = {}
        self.assertEqual(w.lookup_route("NONE1", fetch=not_found, cache=cache)["from"], "")
        self.assertEqual(w.lookup_route("NONE1", fetch=timed_out, cache=cache)["from"], "")
        self.assertEqual(w.lookup_route("NONE2", fetch=timed_out, cache=cache)["from"], "")

    def test_flush_enriches_landing_without_blocking_on_cached_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            watcher = w.Watcher(tmp)
            watcher.initialize()
            calls = []

            def fetch(url, timeout=10):
                calls.append(url)
                return route_payload(municipality="Malmö", name="Malmö Sturup Airport", iata="MMX", airline="Buffalo Express Airlines")

            with mock.patch.object(w, "get_json", side_effect=fetch), mock.patch.object(w, "post_webhook", return_value=(True, 200, 0)) as post:
                watcher.poll(lambda _: {"ac": [ac(1, 400)]}, T0)
                watcher.poll(lambda _: {"ac": [ac(.1, "ground", 0, 20)]}, T0 + 18)
                watcher.deliver_due()
            post.assert_called_once()
            body = post.call_args.args[0]
            self.assertEqual(body["from"], "Malmö (MMX)")
            self.assertEqual(body["operator"], "Braathens/BRA")
            self.assertIn("BRX123 from Malmö (MMX)", body["line"])
            self.assertEqual(len(calls), 1)


def at_airport(icao, alt="ground", rate=0, gs=0, **kw):
    airport = next(a for a in w.AIRPORTS if a["icao"] == icao)
    return ac(0, alt, rate, gs, lat=airport["lat"], lon=airport["lon"], **kw)


class WideAndDepartureTests(unittest.TestCase):
    def test_departure_line_and_destination_from_route(self):
        d = w.Detector()
        events = []
        track = [
            ac(.2, "ground", 0, 0, flight="BRX102", r="SE-MKB"),
            ac(.4, 200, 900, 70, flight="BRX102", r="SE-MKB"),
            ac(1.0, 700, 1400, 120, flight="BRX102", r="SE-MKB"),
        ]
        for i, a in enumerate(track):
            t = T0 + i * 18
            events += d.update_snapshot({"ac": [a], "now": t * 1000, "total": 1}, t)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event"], "departure")
        route = {
            "response": {"flightroute": {
                "origin": {"icao_code": "ESSB", "iata_code": "BMA", "municipality": "Stockholm"},
                "destination": {"icao_code": "ESNU", "iata_code": "UME", "municipality": "Umeå", "name": "Umeå Airport"},
                "airline": {"name": "Buffalo Express Airlines"},
            }}
        }
        enriched = w.apply_route(events[0], w.parse_route(route))
        self.assertEqual(enriched["to"], "Umeå (UME)")
        self.assertEqual(enriched["operator"], "Braathens/BRA")
        self.assertTrue(enriched["line"].endswith("BMA departure: BRX102 to Umeå (UME), ATR 72-600, SE-MKB, Braathens/BRA"))
        body = w.webhook_body(enriched)
        self.assertEqual(body["event"], "departure")
        self.assertEqual(body["to"], "Umeå (UME)")
        self.assertEqual(body["from"], "Bromma (BMA)")

    def test_unrouted_departure_then_landed_elsewhere(self):
        tracker = w.AreaTracker()
        dep = w.make_departure("abc123", {"callsign": "", "reg": "OY-ABC", "type": "CL35"}, T0)
        tracker.watch_departure(dep)
        cruise = at_airport("ESGG", 12000, 0, 280, hex="abc123", flight="", r="OY-ABC", t="CL35")
        landed = at_airport("ESGG", "ground", 0, 10, hex="abc123", flight="", r="OY-ABC", t="CL35")
        self.assertEqual(tracker.update_snapshot({"ac": [cruise], "now": (T0 + 60) * 1000}, T0 + 60), [])
        events = tracker.update_snapshot({"ac": [landed], "now": (T0 + 120) * 1000}, T0 + 120)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event"], "arrived_elsewhere")
        self.assertIn("OY-ABC (CL35) from BMA landed in Göteborg (GOT)", events[0]["line"])
        self.assertEqual(w.webhook_body(events[0])["event"], "arrived_elsewhere")

    def test_landing_origin_falls_back_to_tracked_takeoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            watcher = w.Watcher(tmp)
            watcher.initialize()
            watcher.area.takeoffs["4abcde"] = {"ts": time.time(), "icao": "ESSV", "label": "Visby (VBY)"}
            with mock.patch.object(w, "lookup_route", return_value=w.empty_route()), mock.patch.object(w, "lookup_trace_origin", return_value="") as trace, mock.patch.object(w, "post_webhook", return_value=(True, 200, 0)) as post:
                watcher.poll(lambda _: {"ac": [ac(1, 400, flight="", r="SE-PRI")]}, T0)
                watcher.poll(lambda _: {"ac": [ac(.1, "ground", 0, 20, flight="", r="SE-PRI")]}, T0 + 18)
                watcher.deliver_due()
            post.assert_called_once()
            self.assertEqual(post.call_args.args[0]["from"], "Visby (VBY)")
            self.assertIn("from Visby (VBY)", post.call_args.args[0]["line"])
            trace.assert_not_called()

    def test_trace_lookup_only_with_key_and_uses_documented_endpoint(self):
        self.assertEqual(w.lookup_trace_origin("4abcde"), "")
        calls = []

        def fetch(url, timeout=10):
            calls.append((url, timeout))
            return {
                "icao": "4abcde",
                "timestamp": T0,
                "trace": [
                    [0, 57.6628, 18.3462, "ground", 0, 0, 0, 0],
                    [30, 57.6700, 18.3500, 800, 120, 10, 0, 800],
                ],
            }

        with mock.patch.dict(os.environ, {"ADSBLOL_API_KEY": "test-key"}, clear=False):
            label = w.lookup_trace_origin("4abcde", fetch=fetch, now=T0 + 120)
        self.assertEqual(label, "Visby (VBY)")
        self.assertEqual(calls[0][0], "https://api.adsb.lol/1/trace/recent/4abcde")
        self.assertEqual(calls[0][1], 5)

    def test_adsb_requests_send_optional_api_key(self):
        captured = {}

        class Resp:
            def read(self):
                return b'{"ac":[]}'
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=10):
            captured["headers"] = dict(req.header_items())
            return Resp()

        with mock.patch.dict(os.environ, {"ADSBLOL_API_KEY": "secret-key"}, clear=False), mock.patch.object(w.urllib.request, "urlopen", side_effect=fake_urlopen):
            w.get_json(w.WIDE_URL)
        headers = {k.lower(): v for k, v in captured["headers"].items()}
        self.assertEqual(headers.get("x-api-key"), "secret-key")

    def test_wide_poll_429_backs_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            watcher = w.Watcher(tmp, dry_run=True)
            def boom(url, timeout=10):
                raise urllib.error.HTTPError(url, 429, "slow down", hdrs={"Retry-After": "90"}, fp=None)
            watcher.poll_wide(boom, now=T0)
            self.assertGreaterEqual(watcher.wide_backoff_until, T0 + 90)
            watcher.poll_wide(lambda url, timeout=10: {"ac": []}, now=T0 + 10)
            self.assertEqual(watcher.wide_failures, 1)

    def test_wide_takeoff_is_recorded(self):
        tracker = w.AreaTracker()
        ground = at_airport("ESSV", "ground", 0, 0, hex="abcdef", flight="SEPRI", r="SE-PRI", t="C172")
        air = at_airport("ESSV", 900, 800, 90, hex="abcdef", flight="SEPRI", r="SE-PRI", t="C172")
        tracker.update_snapshot({"ac": [ground]}, T0)
        tracker.update_snapshot({"ac": [air]}, T0 + 60)
        self.assertEqual(tracker.takeoffs["abcdef"]["icao"], "ESSV")
        self.assertEqual(tracker.takeoffs["abcdef"]["label"], "Visby (VBY)")

if __name__ == "__main__":
    unittest.main()
