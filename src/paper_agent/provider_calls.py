"""Bounded SDK retries with one ledger entry per HTTP attempt."""
import time

import httpx
from openai import APIConnectionError, APIStatusError

from paper_agent.observability import observed_call


def provider_call(fn, *, retry_rate_limit=True, attempts=3, **observation):
    for attempt in range(attempts):
        try:
            return observed_call(fn, **observation)
        except (APIConnectionError, APIStatusError, httpx.TransportError, httpx.HTTPStatusError) as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else getattr(exc, 'status_code', None)
            body = getattr(exc, 'body', None)
            quota = any(word in str(body) for word in ('1113', 'insufficient_quota', '余额不足'))
            transient = isinstance(exc, (APIConnectionError, httpx.TransportError)) or status in (408, 409) or (status is not None and status >= 500)
            transient = transient or (status == 429 and retry_rate_limit and not quota)
            if not transient or attempt == attempts - 1:
                raise
            time.sleep(0.5 * (2 ** attempt))
