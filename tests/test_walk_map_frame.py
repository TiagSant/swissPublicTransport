"""The map of a walk is framed on the walk: while a journey is followed the rider's position and the live distance
are shown, but the view does not zoom out to include the rider. When the walking route arrives and leaves the
straight line's box, the whole route is framed — unless the rider has already moved the map.
A platform's own map (tapping a platform chip) still frames the rider and the platform together, as before.

Plan (asked at 07:30): tram 12 → Genève, Bel-Air (platform B), walk 2 min, bus 3 from Bel-Air platform D.
The rider is still at Plainpalais, about 700 m from the walk."""
import os, json, datetime as dt, re
from pathlib import Path
from urllib.parse import urlparse, urlsplit, parse_qs
from zoneinfo import ZoneInfo
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PAGE = (ROOT / "prototype/index.html").as_uri()
OUT = ROOT / "tests" / "out"; OUT.mkdir(exist_ok=True)
LEAFLET_DIR, TILE = os.environ.get("LEAFLET_DIR"), os.environ.get("TILE_PNG")
tz = ZoneInfo("Europe/Zurich")
NOW = dt.datetime(2026, 11, 12, 7, 30, tzinfo=tz)
fmt = lambda t: t.strftime("%Y-%m-%dT%H:%M:%S%z")
at = lambda m: NOW + dt.timedelta(minutes=m)

def st(id_, name, x, y): return {"id": id_, "name": name, "coordinate": {"type": "WGS84", "x": x, "y": y}}
PLAINPALAIS = st("8587391", "Genève, Plainpalais", 46.198300, 6.141600)
BELAIR = st("8587387", "Genève, Bel-Air", 46.204728, 6.143048)
CORNAVIN = st("8587057", "Genève, gare Cornavin", 46.209652, 6.14233)

def end(s, m, kind, plat=""):
    return {"station": s, kind: fmt(at(m)), kind + "Timestamp": int(at(m).timestamp()), "platform": plat, "prognosis": {}, "delay": None}
def call(s, arr=None, dep=None): return {"station": s, "arrival": fmt(at(arr)) if arr is not None else None, "departure": fmt(at(dep)) if dep is not None else None}
def section(cat, num, to, calls, a, b, ma, mb, plat, arr_plat):
    return {"journey": {"category": cat, "number": num, "to": to, "operator": "TPG", "passList": calls}, "walk": None,
            "departure": end(a, ma, "departure", plat), "arrival": end(b, mb, "arrival", arr_plat)}
def plan(): return {"sections": [
    section("T", "12", "Genève, Bel-Air", [call(PLAINPALAIS, dep=10), call(BELAIR, arr=15)], PLAINPALAIS, BELAIR, 10, 15, "C", "B"),
    {"journey": None, "walk": {"duration": 120}, "departure": end(BELAIR, 15, "departure"), "arrival": end(BELAIR, 17, "arrival")},
    section("B", "3", "Genève, gare Cornavin", [call(BELAIR, dep=20), call(CORNAVIN, arr=26)], BELAIR, CORNAVIN, 20, 26, "D", "H")]}
def entry(cat, num, to, s, m, plat, nxt):
    return {"category": cat, "number": num, "to": to, "operator": "TPG",
            "stop": {"station": s, "departure": fmt(at(m)), "departureTimestamp": int(at(m).timestamp()),
                     "prognosis": {"departure": fmt(at(m)), "platform": plat}, "platform": plat, "delay": 0},
            "passList": [{"station": s}] + [{"station": x, "arrival": fmt(at(mm)), "prognosis": {"arrival": fmt(at(mm))}} for x, mm in nxt]}
def boards(stop_id):
    if stop_id == PLAINPALAIS["id"]: return [entry("T", "12", "Genève, Bel-Air", PLAINPALAIS, 10, "C", [(BELAIR, 15)])]
    if stop_id == BELAIR["id"]: return [entry("B", "3", "Genève, gare Cornavin", BELAIR, 20, "D", [(CORNAVIN, 26)])]
    return []
def api(route):
    u = urlparse(route.request.url); q = parse_qs(u.query)
    if u.path.endswith("/connections"): body = {"connections": [plan()]}
    elif u.path.endswith("/locations"): body = {"stations": [CORNAVIN]}
    else: body = {"station": {"id": q["id"][0]}, "stationboard": boards(q["id"][0])}
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body), headers={"Access-Control-Allow-Origin": "*"})

# The walking route: "off" (refused), "hold" (kept unanswered until released) or "on"; its path goes ~500 m north
# of both platforms and back, out of the straight line's box
ROUTE = {"mode": "off"}; HELD = []
def route_body(url):
    lon_a, lat_a, lon_b, lat_b = map(float, re.findall(r"(-?\d+\.\d+)", urlsplit(url).path.rsplit("/", 1)[-1])[:4])
    north = max(lat_a, lat_b) + 0.0045
    coords = [[lon_a, lat_a], [lon_a, north], [lon_b, north], [lon_b, lat_b]]
    return json.dumps({"code": "Ok", "routes": [{"distance": 340, "geometry": {"type": "LineString", "coordinates": coords}}]})
def answer(route):
    route.fulfill(status=200, content_type="application/json", headers={"Access-Control-Allow-Origin": "*"}, body=route_body(route.request.url))
def routing(route):
    if ROUTE["mode"] == "off": return route.abort()
    if ROUTE["mode"] == "hold": return HELD.append(route)
    answer(route)

def zoom(pg):
    """The map's zoom, read from the newest tile requested (the page keeps the map out of reach)."""
    src = pg.evaluate("() => { const img = [...document.querySelectorAll('#map img.leaflet-tile')].pop(); return img ? img.src : ''; }")
    m = re.search(r"/(\d+)/\d+/\d+\.png", src)
    assert m, src
    return int(m.group(1))
def inside_map(pg, sel):
    """Every element matching sel lies inside the visible map."""
    return pg.evaluate("""sel => { const m = document.getElementById('map').getBoundingClientRect();
      const els = [...document.querySelectorAll(sel)];
      return els.length > 0 && els.every(e => { const r = e.getBoundingClientRect();
        return r.left >= m.left - 1 && r.right <= m.right + 1 && r.top >= m.top - 1 && r.bottom <= m.bottom + 1; }); }""", sel)
RIDER = "#map path[fill='#1c7ed6'][stroke='#fff']"   # the rider's dot
def rider_in_view(pg):
    """The rider's dot is drawn inside the visible map (Leaflet empties the path, "M0 0", when it is out of view)."""
    d = pg.get_attribute(RIDER, "d") or ""
    return d not in ("", "M0 0") and inside_map(pg, RIDER)

errors = []
with sync_playwright() as p:
    b = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH"))
    ctx = b.new_context(viewport={"width": 390, "height": 900}, locale="en-US", timezone_id="Europe/Zurich",
                        permissions=["geolocation"], geolocation={"latitude": 46.1983, "longitude": 6.1416})   # at Plainpalais
    ctx.route("https://transport.opendata.ch/**", api)
    ctx.route("https://routing.openstreetmap.de/**", routing)
    if LEAFLET_DIR: ctx.route("https://cdnjs.cloudflare.com/**", lambda r: r.fulfill(path=str(Path(LEAFLET_DIR) / r.request.url.rsplit("/", 1)[-1])))
    if TILE: ctx.route("https://tile.openstreetmap.org/**", lambda r: r.fulfill(path=TILE, content_type="image/png"))
    else: ctx.route("https://tile.openstreetmap.org/**", lambda r: r.abort())
    pg = ctx.new_page(); pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.clock.install(time=NOW.timestamp())
    pg.goto(PAGE)
    pg.evaluate("""() => {
      localStorage.setItem('tpp:journey:from', JSON.stringify({ kind: 'stop', id: '8587391', name: 'Genève, Plainpalais', coord: [46.1983, 6.1416] }));
      localStorage.setItem('tpp:journey:to', JSON.stringify({ kind: 'stop', id: '8587057', name: 'Genève, gare Cornavin', coord: [46.209652, 6.14233] }));
      localStorage.setItem('tpp:settings', JSON.stringify({ footMaxMin: 0 }));
      localStorage.setItem('tpp:tab', '"journey"'); }""")
    pg.reload()
    pg.click("#searchJourney"); pg.locator("#journeyList .jr").first.click()
    pg.click("#journeyList .set-alarms"); pg.wait_for_selector("#alarmList .trip")
    while pg.is_visible("#alarmBanner"): pg.click("#abOk")
    trip = pg.locator("#alarmList .trip").first

    # 1. Following, rider 700 m away: the rider's dot and the distance are shown, the frame stays on the walk
    trip.locator(".walk-map").click()
    pg.wait_for_selector("#mapSheet .wm.b")
    pg.wait_for_function("document.getElementById('mapInfo').textContent.includes('on foot at your pace')", timeout=5000)
    pg.wait_for_selector(RIDER, state="attached")
    pg.wait_for_timeout(300)
    z = zoom(pg)
    assert z >= 18, f"walk map zoomed out to {z}"
    assert inside_map(pg, "#mapSheet .wm.a") and inside_map(pg, "#mapSheet .wm.b"), "walk ends not both visible"
    assert not rider_in_view(pg), "the rider position should not pull the frame"
    pg.screenshot(path=str(OUT / "walk-map-frame-follow.png"))
    pg.click("#mapClose")
    print(f"following   → walk map stays on the walk (zoom {z}), rider's dot and live distance shown, rider off-frame")

    # 2. The rider moves the map before the route arrives: the late route does not reframe it
    ROUTE["mode"] = "hold"
    trip.locator(".walk-map").click()
    pg.wait_for_selector("#mapSheet .wm.b"); pg.wait_for_timeout(300)
    for _ in range(50):
        if HELD: break
        pg.wait_for_timeout(100)
    assert HELD, "no route asked"
    pg.locator("#map").dispatch_event("pointerdown")
    while HELD: answer(HELD.pop())
    pg.wait_for_selector("#map path.walk-route"); pg.wait_for_timeout(300)
    assert zoom(pg) == z, (zoom(pg), z)
    pg.click("#mapClose")
    print("touched     → route drawn, the view the rider chose is kept")

    # 3. The walking route leaves the straight line's box: the whole route is framed
    ROUTE["mode"] = "on"
    trip.locator(".walk-map").click()
    pg.wait_for_selector("#map path.walk-route")
    pg.wait_for_timeout(300)
    assert inside_map(pg, "#map path.walk-route"), "the route is not fully framed"
    assert inside_map(pg, "#mapSheet .wm.a") and inside_map(pg, "#mapSheet .wm.b")
    z2 = zoom(pg)
    assert 15 <= z2 < z, z2
    pg.screenshot(path=str(OUT / "walk-map-frame-route.png"))
    pg.click("#mapClose")
    print(f"route       → whole street route framed (zoom {z2}), both ends visible")

    # 4. A platform's own map still frames the rider and the platform together (unchanged)
    trip.locator(".plat").nth(2).click()
    pg.wait_for_selector("#mapSheet .qm.target")
    pg.wait_for_function("document.getElementById('mapInfo').textContent.includes('on foot at your pace')", timeout=5000)
    pg.wait_for_timeout(300)
    assert rider_in_view(pg) and inside_map(pg, "#mapSheet .qm.target"), "platform map should show rider and platform"
    assert zoom(pg) < 18, zoom(pg)
    pg.click("#mapClose")
    print("platform    → platform map still frames the rider and the platform together")

    assert not errors, errors
    b.close()
print("OK")
