import math
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import requests
from FlightRadarAPI import FlightRadar24API

# 環境変数から設定を読み込む
HOME_LAT = float(os.environ["HOME_LAT"])
HOME_LON = float(os.environ["HOME_LON"])

APPROACH_DIST_NM = float(os.environ.get("APPROACH_DIST_NM", "3.0"))
OVERHEAD_DIST_NM = float(os.environ.get("OVERHEAD_DIST_NM", "1.0"))
MAX_ALT_FT = int(os.environ.get("MAX_ALT_FT", "5000"))
MIN_ALT_FT = int(os.environ.get("MIN_ALT_FT", "1"))
POLL_SEC = int(os.environ.get("POLL_SEC", "30"))
COOLDOWN_SEC = int(os.environ.get("COOLDOWN_SEC", "600"))

PUSHOVER_USER = os.environ["PUSHOVER_USER"]
PUSHOVER_TOKEN = os.environ["PUSHOVER_TOKEN"]

# 3nm ≒ 0.05度 なので、取得範囲は余裕を持って ±0.08度（約4.8nm四方）にする
DELTA = 0.08
BOUNDS = f"{HOME_LAT + DELTA},{HOME_LAT - DELTA},{HOME_LON - DELTA},{HOME_LON + DELTA}"

# 機体ID -> {"stage": "approach" | "overhead", "updated_at": float}
notify_state = {}


def distance_nm(lat1, lon1, lat2, lon2):
    r_nm = 3440.065  # 地球半径（海里）
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    return 2 * r_nm * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def send_pushover(title, message, url=None, url_title=None):
    payload = {
        "token": PUSHOVER_TOKEN,
        "user": PUSHOVER_USER,
        "title": title,
        "message": message,
    }
    if url:
        payload["url"] = url
        payload["url_title"] = url_title or "Open in Flightradar24"

    res = requests.post(
        "https://api.pushover.net/1/messages.json", data=payload, timeout=10
    )
    res.raise_for_status()


def build_message(kind, dist, alt, f):
    route = (
        f"{getattr(f, 'origin_airport_iata', None) or '?'} → "
        f"{getattr(f, 'destination_airport_iata', None) or '?'}"
    )
    aircraft = getattr(f, "aircraft_code", None) or "Unknown"
    speed = getattr(f, "ground_speed", None) or 0
    heading = getattr(f, "heading", None)
    heading_str = f"{heading}°" if heading is not None else "?"

    return (
        f"[{kind}] DIST: {dist:.2f} nm / ALT: {alt:,} ft\n"
        f"TYPE: {aircraft} / SPD: {speed} kt / HDG: {heading_str}\n"
        f"RTE: {route}"
    )


def monitor_loop():
    fr_api = FlightRadar24API()
    print(
        f"監視開始: lat={HOME_LAT}, lon={HOME_LON}, "
        f"approach={APPROACH_DIST_NM}nm, overhead={OVERHEAD_DIST_NM}nm, <= {MAX_ALT_FT}ft"
    )

    while True:
        now = time.time()

        # クールダウンが切れた状態を掃除
        for fid, state in list(notify_state.items()):
            if now - state["updated_at"] > COOLDOWN_SEC:
                del notify_state[fid]

        try:
            flights = fr_api.get_flights(bounds=BOUNDS)
            for f in flights:
                alt = getattr(f, "altitude", None)
                if alt is None or alt < MIN_ALT_FT or alt > MAX_ALT_FT:
                    continue

                lat = getattr(f, "latitude", None)
                lon = getattr(f, "longitude", None)
                if lat is None or lon is None:
                    continue

                dist = distance_nm(HOME_LAT, HOME_LON, lat, lon)
                if dist > APPROACH_DIST_NM:
                    continue

                fid = getattr(f, "id", None)
                if not fid:
                    continue

                callsign = (
                    getattr(f, "callsign", None)
                    or getattr(f, "number", None)
                    or fid
                )
                prev = notify_state.get(fid)
                prev_stage = prev["stage"] if prev else None

                # 1nm以内：通過通知（未通知 or 接近通知済みなら昇格して通知）
                if dist <= OVERHEAD_DIST_NM and prev_stage != "overhead":
                    title = f"✈ Flyover ({OVERHEAD_DIST_NM:g}nm): {callsign}"
                    msg = build_message("OVERHEAD", dist, alt, f)
                    fr24_url = f"https://www.flightradar24.com/{callsign}"
                    print(msg)
                    send_pushover(title, msg, url=fr24_url)
                    notify_state[fid] = {"stage": "overhead", "updated_at": now}

                # 3nm以内：接近通知（まだ何も送っていない場合のみ）
                elif prev_stage is None:
                    title = f"✈ Approaching ({APPROACH_DIST_NM:g}nm): {callsign}"
                    msg = build_message("APPROACH", dist, alt, f)
                    fr24_url = f"https://www.flightradar24.com/{callsign}"
                    print(msg)
                    send_pushover(title, msg, url=fr24_url)
                    notify_state[fid] = {"stage": "approach", "updated_at": now}

        except Exception as e:
            print(f"Error: {e}")

        time.sleep(POLL_SEC)


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return


if __name__ == "__main__":
    t = threading.Thread(target=monitor_loop, daemon=True)
    t.start()

    port = int(os.environ.get("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    print(f"Health server listening on port {port}")
    server.serve_forever()
