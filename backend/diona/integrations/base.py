"""Shared HTTP behaviour for provider adapters.

The three error types decide what the executor may do next:
TransientError - the provider definitely did not perform the action; safe to retry.
PermanentError - rejected; do not retry.
AmbiguousError - it may have happened; never retry automatically.
"""
import httpx


class TransientError(Exception):
    pass


class PermanentError(Exception):
    pass


class AmbiguousError(Exception):
    pass


TRANSPORT: httpx.BaseTransport | None = None  # tests substitute a mock transport


def client() -> httpx.Client:
    return httpx.Client(timeout=60, transport=TRANSPORT)


def call(method: str, url: str, *, write: bool = False, **kwargs) -> httpx.Response:
    try:
        with client() as c:
            response = c.request(method, url, **kwargs)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as e:
        raise TransientError(f"could not connect: {type(e).__name__}") from e
    except httpx.HTTPError as e:
        raise (AmbiguousError if write else TransientError)(f"connection lost: {type(e).__name__}") from e
    if response.status_code == 429:
        raise TransientError("rate limited by provider")
    if response.status_code >= 500:
        raise (AmbiguousError if write else TransientError)(f"provider error {response.status_code}")
    if response.status_code >= 400:
        raise PermanentError(f"provider rejected request ({response.status_code}): {response.text[:300]}")
    return response
