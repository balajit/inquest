"""Unit tests for resiliency."""

from __future__ import annotations

import asyncio

import pytest

from inquest.foundation.resiliency import (
    RETRYABLE_KINDS,
    AuthFailedError,
    Breaker,
    FailureKind,
    Miss,
    MissReason,
    NotConfiguredError,
    ResiliencyConfig,
    ResiliencyError,
    bulkheaded,
    classify,
    get_breaker,
    get_limiter,
    is_miss,
    rate_limited,
    retry_after_s,
    retry_typed,
    retryable,
)


def _fast_config(**overrides: object) -> ResiliencyConfig:
    base: dict[str, object] = {
        "max_attempts": 3,
        "base_delay_s": 0.0,
        "max_delay_s": 0.0,
        "jitter_s": 0.0,
    }
    base.update(overrides)
    return ResiliencyConfig(**base)  # type: ignore[arg-type]


def test_taxonomy_retryable_set() -> None:
    """Only transient kinds retry; auth and config never do."""
    assert RETRYABLE_KINDS == frozenset(
        {FailureKind.TIMEOUT, FailureKind.RATE_LIMITED, FailureKind.UNAVAILABLE}
    )
    assert retryable(ResiliencyError(FailureKind.TIMEOUT))
    assert retryable(TimeoutError())
    assert retryable(ConnectionError())
    assert not retryable(AuthFailedError("bad creds"))
    assert not retryable(NotConfiguredError("no store"))
    assert not retryable(ValueError("plain bug"))


def test_classify_maps_known_errors() -> None:
    """Stdlib errors map; unknown errors return None instead of guessing."""
    assert classify(TimeoutError()) == FailureKind.TIMEOUT
    assert classify(ConnectionError()) == FailureKind.UNAVAILABLE
    assert classify(PermissionError()) == FailureKind.AUTH_FAILED
    assert classify(AuthFailedError()) == FailureKind.AUTH_FAILED
    assert classify(ValueError()) is None


def test_retry_after_honored_and_capped() -> None:
    """Valid hints cap at policy; garbage yields None."""
    config = _fast_config(retry_after_cap_s=30.0)
    assert (
        retry_after_s(ResiliencyError(FailureKind.RATE_LIMITED).with_retry_after(5.0), 30.0) == 5.0
    )
    assert (
        retry_after_s(ResiliencyError(FailureKind.RATE_LIMITED).with_retry_after(99.0), 30.0)
        == 30.0
    )
    assert retry_after_s(ValueError(), config.retry_after_cap_s) is None
    assert retry_after_s(ResiliencyError(FailureKind.TIMEOUT), config.retry_after_cap_s) is None


def test_retry_succeeds_after_transient() -> None:
    """Two timeouts then success returns the value with three calls."""
    calls = {"n": 0}

    @retry_typed(_fast_config())
    def _flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise ResiliencyError(FailureKind.UNAVAILABLE, "down")
        return "ok"

    assert _flaky() == "ok"
    assert calls["n"] == 3


def test_retry_passes_through_auth_failure() -> None:
    """Auth failures block the leg on the first attempt."""
    calls = {"n": 0}

    @retry_typed(_fast_config())
    def _denied() -> str:
        calls["n"] += 1
        raise AuthFailedError("bad creds")

    with pytest.raises(AuthFailedError):
        _denied()
    assert calls["n"] == 1


def test_retry_async_supported() -> None:
    """Async callables retry through the same policy."""

    calls = {"n": 0}

    @retry_typed(_fast_config())
    async def _flaky_async() -> str:
        calls["n"] += 1
        if calls["n"] < 2:
            raise TimeoutError("slow")
        return "async-ok"

    async def _main() -> str:
        return await _flaky_async()

    assert asyncio.run(_main()) == "async-ok"
    assert calls["n"] == 2


def test_breaker_opens_and_maps_typed_error() -> None:
    """Repeated failures open the circuit; callers see typed unavailable."""
    breaker = Breaker("wave2-test-open", ResiliencyConfig(breaker_fail_max=2, breaker_reset_s=60.0))

    def _down() -> str:
        raise ResiliencyError(FailureKind.UNAVAILABLE, "down")

    with pytest.raises(ResiliencyError):
        breaker.call(_down)
    with pytest.raises(ResiliencyError):
        breaker.call(_down)
    with pytest.raises(ResiliencyError) as exc_info:
        breaker.call(_down)
    assert exc_info.value.kind == FailureKind.UNAVAILABLE
    assert "breaker open" in str(exc_info.value)


def test_breaker_ignores_auth_failures() -> None:
    """Auth faults pass through without counting toward the threshold."""
    breaker = Breaker("wave2-test-auth", ResiliencyConfig(breaker_fail_max=1, breaker_reset_s=60.0))

    def _denied() -> str:
        raise AuthFailedError("bad creds")

    with pytest.raises(AuthFailedError):
        breaker.call(_denied)
    with pytest.raises(AuthFailedError):
        breaker.call(_denied)


def test_breaker_registry_returns_shared_instance() -> None:
    """Same name means the same breaker object."""
    first = get_breaker("wave2-shared")
    second = get_breaker("wave2-shared")
    assert first is second
    assert first.name == "wave2-shared"


def test_rate_limiter_throttles_but_completes() -> None:
    """Limiter serializes fast calls without dropping any."""

    @rate_limited("wave2-test-limiter")
    async def _work(value: int) -> int:
        return value

    async def _main() -> list[int]:
        return [await _work(i) for i in range(5)]

    assert asyncio.run(_main()) == [0, 1, 2, 3, 4]
    assert get_limiter("wave2-test-limiter") is get_limiter("wave2-test-limiter")


def test_rate_limiter_survives_sequential_loops() -> None:
    """Sequential event loops reuse the named limiter without breaking."""

    @rate_limited("wave4-loop-reuse")
    async def _work(value: int) -> int:
        return value

    async def _main() -> list[int]:
        return [await _work(i) for i in range(3)]

    assert asyncio.run(_main()) == [0, 1, 2]
    assert asyncio.run(_main()) == [0, 1, 2]


def test_bulkhead_caps_concurrency() -> None:
    """No more than the limit runs at once."""
    limit = 2
    in_flight = {"current": 0, "peak": 0}

    @bulkheaded("wave2-test-bulkhead", ResiliencyConfig(bulkhead_limit=limit))
    async def _guarded() -> None:
        in_flight["current"] += 1
        in_flight["peak"] = max(in_flight["peak"], in_flight["current"])
        await asyncio.sleep(0.01)
        in_flight["current"] -= 1

    async def _main() -> None:
        await asyncio.gather(*(_guarded() for _ in range(6)))

    asyncio.run(_main())
    assert in_flight["peak"] <= limit
    assert in_flight["peak"] >= 1


def test_miss_is_absence_not_failure() -> None:
    """Miss values answer is_miss; data and errors do not."""
    assert is_miss(Miss(MissReason.EMPTY))
    assert is_miss(Miss(MissReason.DENIED, "grant withheld"))
    assert not is_miss({"rows": []})
    assert not is_miss(None)
    assert not is_miss(ResiliencyError(FailureKind.TIMEOUT))
