"""Live market data from free public sources, honestly labeled.

Zero budget means free, keyless public endpoints only. Every result
carries its source and fetch time; when the network or source fails,
EVE says so instead of inventing a price.
"""

from __future__ import annotations

import json
import math
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone

_MAX_RESPONSE_BYTES = 1_000_000  # a price feed is small; cap RAM use


def _get_json(url: str, timeout: float = 8.0) -> dict:
    request = urllib.request.Request(
        url, headers={"User-Agent": "EVE-Core1/0.14 (zero-budget)"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read(_MAX_RESPONSE_BYTES + 1)
    if len(body) > _MAX_RESPONSE_BYTES:
        raise ValueError("response too large")
    data = json.loads(body.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("unexpected response shape")
    return data


def exchange_rate(base: str = "USD", target: str = "EGP") -> dict:
    """Free open.er-api.com rates (no key)."""
    # Validate/quote user input: unquoted interpolation let a crafted
    # "currency" rewrite the request path/query.
    if not re.fullmatch(r"[A-Za-z]{3}", str(base)) or \
            not re.fullmatch(r"[A-Za-z]{3}", str(target)):
        return {"error": "كود العملة لازم يبقى 3 حروف، زي USD وEGP.",
                "pair": f"{base}/{target}"}
    base, target = str(base).upper(), str(target).upper()
    try:
        data = _get_json(
            "https://open.er-api.com/v6/latest/"
            + urllib.parse.quote(base, safe=""))
        return {
            "pair": f"{base}/{target}",
            "rate": data["rates"][target],
            "date": data.get("time_last_update_utc"),
            "source": "open.er-api.com",
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as error:  # network/source failure: say so
        return {"error": f"مش قادر أجيب السعر الحي دلوقتي: {error}",
                "pair": f"{base}/{target}"}


def crypto_price(coin: str = "bitcoin") -> dict:
    """Free CoinGecko simple price (no key, rate-limited)."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", str(coin)):
        return {"error": "اسم العملة الرقمية غلط.", "coin": coin}
    try:
        data = _get_json(
            "https://api.coingecko.com/api/v3/simple/price?ids="
            + urllib.parse.quote(str(coin), safe="")
            + "&vs_currencies=usd")
        return {
            "coin": coin, "usd": data[coin]["usd"],
            "source": "coingecko.com",
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as error:
        return {"error": f"مش قادر أجيب السعر الحي دلوقتي: {error}",
                "coin": coin}


def weather(latitude: float = 30.0444, longitude: float = 31.2357) -> dict:
    """Free Open-Meteo weather (no key). Default: Cairo."""
    if not (math.isfinite(latitude) and math.isfinite(longitude)
            and -90 <= latitude <= 90 and -180 <= longitude <= 180):
        return {"error": "إحداثيات غلط: خط العرض -90..90 والطول -180..180."}
    try:
        data = _get_json(
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={latitude}&longitude={longitude}"
            "&current=temperature_2m,wind_speed_10m")
        current = data["current"]
        return {"temperature_c": current["temperature_2m"],
                "wind_kmh": current["wind_speed_10m"],
                "source": "open-meteo.com",
                "fetched_at": datetime.now(timezone.utc).isoformat()}
    except Exception as error:
        return {"error": f"مش قادر أجيب الطقس دلوقتي: {error}"}
