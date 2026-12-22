#!/usr/bin/env python3
"""Local web server and privacy-preserving proxy for public Ehkam ads."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent
UPSTREAM = "https://services.ehkaam.sa/api/app/adsAppServices/adsList"
CACHE_SECONDS = 60
MAX_PAGE_SIZE = 500
cache: dict[tuple[tuple[str, str], ...], tuple[float, dict]] = {}
cache_lock = threading.Lock()
SAFE_FIELDS = (
    "requestId",
    "area",
    "realEstateType",
    "requestType",
    "cityName",
    "regionName",
    "publishingDate",
    "adsEndDate",
    "remainingDays",
)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        super().end_headers()

    def do_GET(self):
        parsed = urlsplit(self.path)
        if parsed.path == "/api/ads":
            self.handle_ads(parse_qs(parsed.query))
            return
        if parsed.path == "/api/health":
            self.send_json(200, {"ok": True})
            return
        if parsed.path == "/":
            self.path = "/index.html"
        super().do_GET()

    def handle_ads(self, query):
        def one(name, default=""):
            return query.get(name, [default])[0].strip()

        params = {
            "skipCount": integer(one("skipCount", "0"), 0, 0, 10_000_000),
            "maxResultCount": integer(one("maxResultCount", "240"), 240, 1, MAX_PAGE_SIZE),
        }
        request_filter = one("filter")
        if request_filter:
            if not re.fullmatch(r"\d{1,20}", request_filter):
                self.send_json(400, {"error": "اكتب رقم الطلب بالأرقام فقط."})
                return
            params["filter"] = request_filter

        for name, upper in (("regionFilter", 13), ("realEstateTypeFilter", 3), ("adsAreaFilter", 5)):
            value = one(name)
            if value:
                if not re.fullmatch(r"\d+", value) or not 1 <= int(value) <= upper:
                    self.send_json(400, {"error": "قيمة أحد المرشحات غير صالحة."})
                    return
                params[name] = value

        key = tuple(sorted((key, str(value)) for key, value in params.items()))
        now = time.time()
        with cache_lock:
            cached = cache.get(key)
            if cached and now - cached[0] < CACHE_SECONDS:
                self.send_json(200, cached[1])
                return

        try:
            request = Request(
                f"{UPSTREAM}?{urlencode(params)}",
                headers={"Accept": "application/json", "User-Agent": "EhkamPublicAdsBrowser/1.0"},
            )
            with urlopen(request, timeout=20) as response:
                upstream = json.loads(response.read().decode("utf-8"))
            raw_items = upstream.get("items", [])
            if request_filter:
                raw_items = [item for item in raw_items if str(item.get("requestId", "")) == request_filter]
            payload = {
                "totalCount": len(raw_items) if request_filter else int(upstream.get("totalCount", 0)),
                "items": [{field: item.get(field) for field in SAFE_FIELDS} for item in raw_items],
            }
            with cache_lock:
                cache[key] = (now, payload)
                stale_keys = [cache_key for cache_key, (created, _) in cache.items() if now - created > CACHE_SECONDS * 4]
                for cache_key in stale_keys:
                    cache.pop(cache_key, None)
            self.send_json(200, payload)
        except (HTTPError, URLError, TimeoutError, ValueError, OSError) as error:
            print(f"Ehkam public data request failed: {error}")
            self.send_json(502, {"error": "تعذّر الوصول إلى بيانات إحكام العامة حالياً. حاول مرة أخرى بعد قليل."})

    def send_json(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def integer(value, default, lower, upper):
    try:
        return min(max(int(value), lower), upper)
    except (TypeError, ValueError):
        return default


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = integer(os.environ.get("PORT", "8000"), 8000, 1, 65535)
    print(f"مرصد إحكام يعمل على http://{host}:{port}")
    print("اضغط Ctrl+C لإيقافه.")
    ThreadingHTTPServer((host, port), Handler).serve_forever()
