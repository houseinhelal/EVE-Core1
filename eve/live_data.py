"""Live market data from free public sources, honestly labeled.

Zero budget means free, keyless public endpoints only. Every result
carries its source and fetch time; when the network or source fails,
EVE says so instead of inventing a price.
"""

from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timezone


def _get_json(url: str, timeout: float = 8.0) -> dict:
    request = urllib.request.Request(
        url, headers={"User-Agent": "EVE-Core1/0.14 (zero-budget)"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def exchange_rate(base: str = "USD", target: str = "EGP") -> dict:
    """Free open.er-api.com rates (no key)."""
    try:
        data = _get_json(f"https://open.er-api.com/v6/latest/{base}")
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
    try:
        data = _get_json(
            "https://api.coingecko.com/api/v3/simple/price"
            f"?ids={coin}&vs_currencies=usd")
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
