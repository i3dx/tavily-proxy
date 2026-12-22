import asyncio
import json
import logging
import math
import os
import random
import threading
import time
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse

def _strip_quotes(value: str) -> str:
    cleaned = value.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {'"', "'"}:
        return cleaned[1:-1].strip()
    return cleaned


def _parse_str_list(env_name: str, *, required: bool = False) -> list[str]:
    raw = os.getenv(env_name, "").strip()
    if not raw:
        if required:
            raise RuntimeError(f'{env_name} is required, e.g. {env_name}=["item-1","item-2"]')
        return []

    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError(
            f'{env_name} must be a JSON string array, e.g. {env_name}=["item-1","item-2"]'
        ) from exc

    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        raise RuntimeError(
            f'{env_name} must be a JSON string array, e.g. {env_name}=["item-1","item-2"]'
        )

    cleaned: list[str] = []
    seen: set[str] = set()
    for item in parsed:
        val = item.strip()
        if val and val not in seen:
            seen.add(val)
            cleaned.append(val)

    if required and not cleaned:
        raise RuntimeError(f"{env_name} must contain at least one non-empty value")
    return cleaned


def _parse_non_negative_float(env_name: str, default: str) -> float:
    raw = os.getenv(env_name, default).strip()
    try:
        value = float(raw)
    except ValueError as exc:
        raise RuntimeError(f"{env_name} must be a non-negative number") from exc
    if not math.isfinite(value) or value < 0:
        raise RuntimeError(f"{env_name} must be finite and >= 0")
    return value


def _parse_log_level(env_name: str, default: str = "INFO") -> str:
    level = _strip_quotes(os.getenv(env_name, default)).upper() or default
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        return default
    return level


def _mask_key(key: str) -> str:
    if len(key) <= 6:
        return "*" * len(key)
    return f"**********{key[-6:]}"


BASE_URL = _strip_quotes(os.getenv("BASE_URL", "https://api.tavily.com")).rstrip("/")
ALLOWED_TOKENS = set(_parse_str_list("ALLOWED_TOKENS"))
REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT", "60.0"))
COOLDOWN_SECONDS = _parse_non_negative_float("COOLDOWN_SECONDS", "60.0")
GLOBAL_THROTTLE_INTERVAL = _parse_non_negative_float("GLOBAL_THROTTLE_INTERVAL", "0.5")
KEY_THROTTLE_INTERVAL = _parse_non_negative_float("KEY_THROTTLE_INTERVAL", "1.0")
LOG_LEVEL = _parse_log_level("LOG_LEVEL", "INFO")

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s - %(levelname)s - %(message)s",
    force=True,
)
logger = logging.getLogger("tavily-proxy")


def _load_keys() -> list[str]:
    keys = _parse_str_list("API_KEYS", required=True)
    random.shuffle(keys)
    return keys


class KeyPool:
    def __init__(
        self,
        keys: list[str],
        *,
        global_throttle_interval: float = GLOBAL_THROTTLE_INTERVAL,
        key_throttle_interval: float = KEY_THROTTLE_INTERVAL,
    ) -> None:
        if not keys:
            raise RuntimeError("No Tavily API keys provided. Set API_KEYS")
        self._keys = keys
        self._lock = threading.Lock()
        self._index = 0
        self._cooldown_until: dict[str, float] = {}
        self._global_throttle_interval = global_throttle_interval
        self._key_throttle_interval = key_throttle_interval
        self._global_throttle_lock = asyncio.Lock()
        self._global_last_send_time: float | None = None
        self._key_throttle_locks: dict[str, asyncio.Lock] = {k: asyncio.Lock() for k in keys}
        self._key_last_send_time: dict[str, float] = {}

    def count(self) -> int:
        return len(self._keys)

    def _is_cooling(self, key: str) -> bool:
        with self._lock:
            expire = self._cooldown_until.get(key)
            if expire is None:
                return False
            if time.monotonic() >= expire:
                self._cooldown_until.pop(key, None)
                return False
            return True

    def pick_order(self) -> tuple[list[str], list[str]]:
        now = time.monotonic()
        with self._lock:
            n = len(self._keys)
            start = self._index
            self._index = (self._index + 1) % n
            rotated = [self._keys[(start + i) % n] for i in range(n)]
            ready = [k for k in rotated if self._cooldown_until.get(k, 0.0) <= now]
            cooling = [k for k in rotated if self._cooldown_until.get(k, 0.0) > now]
        return ready, cooling

    async def enforce_throttle(self, key: str, *, skip_if_cooling: bool = True) -> bool:
        async with self._key_throttle_locks[key]:
            if skip_if_cooling and self._is_cooling(key):
                return False

            if self._key_throttle_interval > 0 and key in self._key_last_send_time:
                key_wait = (self._key_last_send_time[key] + self._key_throttle_interval) - time.monotonic()
                if key_wait > 0:
                    await asyncio.sleep(key_wait)
                    if skip_if_cooling and self._is_cooling(key):
                        return False

            async with self._global_throttle_lock:
                now = time.monotonic()
                send_at = now
                if self._global_last_send_time is not None and self._global_throttle_interval > 0:
                    send_at = max(send_at, self._global_last_send_time + self._global_throttle_interval)
                self._global_last_send_time = send_at
                global_wait = send_at - now

            if global_wait > 0:
                await asyncio.sleep(global_wait)
                if skip_if_cooling and self._is_cooling(key):
                    return False

            self._key_last_send_time[key] = time.monotonic()
            return True

    def mark_cooldown(self, key: str, seconds: float = COOLDOWN_SECONDS) -> None:
        with self._lock:
            self._cooldown_until[key] = time.monotonic() + seconds

    def status(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            return {
                "total_keys": len(self._keys),
                "next_index": self._index,
                "keys": [
                    {
                        "slot": idx,
                        "suffix": f"...{k[-4:]}" if len(k) >= 4 else "***",
                        "cooling_remaining_s": max(0.0, round(self._cooldown_until.get(k, 0.0) - now, 1)),
                    }
                    for idx, k in enumerate(self._keys)
                ],
            }


app = FastAPI(title="Tavily Multi-Key Round-Robin Proxy")
pool = KeyPool(_load_keys())
client = httpx.AsyncClient(timeout=REQUEST_TIMEOUT)

# Status codes that indicate a key quota / rate-limit / invalid key issue -> rotate & retry
RETRY_STATUS_CODES = {401, 402, 403, 429, 432, 433}


def _check_proxy_auth(authorization: str | None, body_bytes: bytes, content_type: str) -> None:
    if not ALLOWED_TOKENS:
        return
    if authorization and authorization.startswith("Bearer "):
        token = authorization[len("Bearer ") :].strip()
        if token in ALLOWED_TOKENS:
            return
    if body_bytes and "json" in content_type.lower():
        try:
            data = json.loads(body_bytes)
            if isinstance(data, dict) and data.get("api_key") in ALLOWED_TOKENS:
                return
        except ValueError:
            pass
    logger.warning("Rejected unauthorized proxy request")
    raise HTTPException(status_code=401, detail="Invalid proxy auth token")


@app.on_event("startup")
async def _startup() -> None:
    logger.info(
        "Tavily proxy initialized: keys=%d, upstream=%s, auth_enabled=%s, "
        "global_throttle=%.2fs, key_throttle=%.2fs, cooldown=%.1fs, timeout=%.1fs, log_level=%s",
        pool.count(),
        BASE_URL,
        bool(ALLOWED_TOKENS),
        GLOBAL_THROTTLE_INTERVAL,
        KEY_THROTTLE_INTERVAL,
        COOLDOWN_SECONDS,
        REQUEST_TIMEOUT,
        LOG_LEVEL,
    )


@app.on_event("shutdown")
async def _shutdown() -> None:
    logger.info("Shutting down Tavily proxy HTTP client")
    await client.aclose()


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "upstream": BASE_URL, **pool.status()}


def _prepare_body(body_bytes: bytes, content_type: str, key: str) -> bytes:
    if not body_bytes or "json" not in content_type.lower():
        return body_bytes
    try:
        data = json.loads(body_bytes)
    except ValueError:
        return body_bytes
    if isinstance(data, dict) and "api_key" in data:
        data["api_key"] = key
        return json.dumps(data).encode("utf-8")
    return body_bytes


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def proxy(
    path: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Response:
    body_bytes = await request.body()
    content_type = request.headers.get("content-type", "application/json")
    _check_proxy_auth(authorization, body_bytes, content_type)
    client_name = request.headers.get("x-client-name", "tavily-proxy")
    route_path = f"/{path.lstrip('/')}"
    target_url = f"{BASE_URL}{route_path}"
    params = dict(request.query_params)

    last_resp: httpx.Response | None = None
    last_exc: Exception | None = None

    ready, cooling = pool.pick_order()
    # Prefer healthy keys (skipping any that entered cooldown while waiting);
    # fall back to cooling ones if all keys are cooling.
    candidates = [(k, True) for k in ready] + [(k, False) for k in cooling]
    if not ready and cooling:
        logger.warning(
            "All %d keys are in cooldown for %s %s; falling back to cooling keys",
            len(cooling),
            request.method,
            route_path,
        )

    attempt = 0
    for key, skip_if_cooling in candidates:
        masked = _mask_key(key)
        if not await pool.enforce_throttle(key, skip_if_cooling=skip_if_cooling):
            logger.info(
                "Skipping key %s (entered cooldown while waiting, %s %s)",
                masked,
                request.method,
                route_path,
            )
            continue

        attempt += 1
        logger.info(
            "Using API key (attempt %d/%d, %s %s, client=%s): %s",
            attempt,
            len(candidates),
            request.method,
            route_path,
            client_name,
            masked,
        )
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": content_type,
            "X-Client-Name": client_name,
        }
        req_body = _prepare_body(body_bytes, content_type, key)
        started_at = time.monotonic()
        try:
            resp = await client.request(
                method=request.method,
                url=target_url,
                params=params,
                content=req_body,
                headers=headers,
            )
        except httpx.HTTPError as exc:
            elapsed_ms = (time.monotonic() - started_at) * 1000
            last_exc = exc
            logger.warning(
                "Upstream error with key %s (attempt %d, %s %s, %.0fms): %s",
                masked,
                attempt,
                request.method,
                route_path,
                elapsed_ms,
                exc,
            )
            continue

        elapsed_ms = (time.monotonic() - started_at) * 1000
        last_resp = resp
        if resp.status_code in RETRY_STATUS_CODES:
            # Put exhausted/rate-limited key on cooldown (longer for 432/433 quota errors)
            cd = COOLDOWN_SECONDS * 10 if resp.status_code in {401, 402, 432, 433} else COOLDOWN_SECONDS
            pool.mark_cooldown(key, seconds=cd)
            logger.warning(
                "Key %s returned HTTP %d (%s %s, %.0fms); cooling down for %.1fs and retrying",
                masked,
                resp.status_code,
                request.method,
                route_path,
                elapsed_ms,
                cd,
            )
            continue

        logger.info(
            "Request finished with key %s (%s %s, status=%d, %.0fms)",
            masked,
            request.method,
            route_path,
            resp.status_code,
            elapsed_ms,
        )
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type", "application/json"),
        )

    if last_resp is not None:
        logger.error(
            "All candidate keys exhausted for %s %s; returning last upstream status=%d",
            request.method,
            route_path,
            last_resp.status_code,
        )
        return Response(
            content=last_resp.content,
            status_code=last_resp.status_code,
            media_type=last_resp.headers.get("content-type", "application/json"),
        )
    logger.error(
        "All candidate keys failed for %s %s; returning 502: %s",
        request.method,
        route_path,
        last_exc,
    )
    return JSONResponse(status_code=502, content={"error": f"Upstream request failed: {last_exc}"})
