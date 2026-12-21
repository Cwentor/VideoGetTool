"""请求健康与限流组件：身份健康分级、token bucket 限速、端点熔断器。

全部状态保存在进程内，适配本地单用户 sidecar，不引入 Redis 等外部服务。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class _IdentityState:
    score: int = 100
    successes: int = 0
    failures: int = 0
    consecutive_failures: int = 0


class IdentityHealthTracker:
    """按 Cookie 身份维护可用度分级：healthy / degraded / cooling / unhealthy。"""

    def __init__(self, *, success_reward: int = 5, failure_penalty: int = 25) -> None:
        self._success_reward = success_reward
        self._failure_penalty = failure_penalty
        self._states: dict[str, _IdentityState] = {}

    @staticmethod
    def grade_for(score: int) -> str:
        if score >= 80:
            return "healthy"
        if score >= 50:
            return "degraded"
        if score >= 20:
            return "cooling"
        return "unhealthy"

    def _state(self, identity_key: str) -> _IdentityState:
        state = self._states.get(identity_key)
        if state is None:
            state = _IdentityState()
            self._states[identity_key] = state
        return state

    def record_success(self, identity_key: str) -> None:
        state = self._state(identity_key)
        state.successes += 1
        state.consecutive_failures = 0
        state.score = min(100, state.score + self._success_reward)

    def record_failure(self, identity_key: str, *, severe: bool = True) -> None:
        state = self._state(identity_key)
        state.failures += 1
        state.consecutive_failures += 1
        penalty = self._failure_penalty if severe else max(1, self._failure_penalty // 2)
        state.score = max(0, state.score - penalty)

    def score(self, identity_key: str) -> int:
        return self._state(identity_key).score

    def grade(self, identity_key: str) -> str:
        return self.grade_for(self._state(identity_key).score)

    def snapshot(self, identity_key: str) -> dict[str, int | str]:
        state = self._state(identity_key)
        return {
            "identity": identity_key,
            "score": state.score,
            "grade": self.grade_for(state.score),
            "successes": state.successes,
            "failures": state.failures,
            "consecutive_failures": state.consecutive_failures,
        }


class AsyncTokenBucket:
    """懒惰补充的异步令牌桶：容量 + 每秒补充速率。"""

    def __init__(
        self,
        capacity: float = 6.0,
        refill_per_second: float = 1.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], object] = asyncio.sleep,
    ) -> None:
        self._capacity = max(1.0, float(capacity))
        self._refill_rate = max(0.01, float(refill_per_second))
        self._tokens = self._capacity
        self._updated_at = clock()
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()

    def _refill(self) -> None:
        now = self._clock()
        elapsed = max(0.0, now - self._updated_at)
        if elapsed > 0:
            self._tokens = min(
                self._capacity,
                self._tokens + elapsed * self._refill_rate,
            )
            self._updated_at = now

    async def acquire(self) -> None:
        """获取 1 个令牌；不足时异步等待补充。"""
        while True:
            async with self._lock:
                self._refill()
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                deficit = 1.0 - self._tokens
                wait_seconds = deficit / self._refill_rate
            await self._sleep(wait_seconds)

    @property
    def tokens(self) -> float:
        self._refill()
        return self._tokens


@dataclass
class _BreakerState:
    consecutive_failures: int = 0
    open_until: float = 0.0
    opened_count: int = 0


class CircuitBreaker:
    """端点级连续失败熔断器（冷却后半开放行，成功即恢复）。"""

    def __init__(
        self,
        *,
        failure_threshold: int = 5,
        cooldown_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._threshold = max(1, int(failure_threshold))
        self._cooldown = max(0.0, float(cooldown_seconds))
        self._clock = clock
        self._states: dict[str, _BreakerState] = {}

    def _state(self, endpoint: str) -> _BreakerState:
        state = self._states.get(endpoint)
        if state is None:
            state = _BreakerState()
            self._states[endpoint] = state
        return state

    def is_open(self, endpoint: str) -> bool:
        state = self._state(endpoint)
        return state.open_until > self._clock()

    def retry_after(self, endpoint: str) -> float:
        state = self._state(endpoint)
        remaining = state.open_until - self._clock()
        return max(0.0, remaining)

    def record_success(self, endpoint: str) -> None:
        state = self._state(endpoint)
        state.consecutive_failures = 0
        state.open_until = 0.0

    def record_failure(self, endpoint: str) -> None:
        state = self._state(endpoint)
        state.consecutive_failures += 1
        if state.consecutive_failures >= self._threshold:
            state.open_until = self._clock() + self._cooldown
            state.opened_count += 1

    def snapshot(self, endpoint: str) -> dict[str, float | int | bool]:
        state = self._state(endpoint)
        return {
            "endpoint": endpoint,
            "consecutive_failures": state.consecutive_failures,
            "open": state.open_until > self._clock(),
            "opened_count": state.opened_count,
        }


class RequestPolicy:
    """HttpClient 使用的组合策略门面。"""

    def __init__(
        self,
        *,
        bucket_capacity: float = 6.0,
        bucket_refill_per_second: float = 1.0,
        breaker_failure_threshold: int = 5,
        breaker_cooldown_seconds: float = 30.0,
        bucket_factory: Callable[[], AsyncTokenBucket] | None = None,
    ) -> None:
        self.health = IdentityHealthTracker()
        self.breaker = CircuitBreaker(
            failure_threshold=breaker_failure_threshold,
            cooldown_seconds=breaker_cooldown_seconds,
        )
        self._bucket_factory = bucket_factory
        self._bucket_defaults = (bucket_capacity, bucket_refill_per_second)
        self._buckets: dict[tuple[str, str], AsyncTokenBucket] = {}

    def allow_endpoint(self, endpoint: str) -> bool:
        return not self.breaker.is_open(endpoint)

    async def acquire(self, identity_key: str, endpoint: str) -> None:
        key = (identity_key, endpoint)
        bucket = self._buckets.get(key)
        if bucket is None:
            if self._bucket_factory is not None:
                bucket = self._bucket_factory()
            else:
                bucket = AsyncTokenBucket(
                    capacity=self._bucket_defaults[0],
                    refill_per_second=self._bucket_defaults[1],
                )
            self._buckets[key] = bucket
        await bucket.acquire()

    def record_success(self, identity_key: str, endpoint: str) -> None:
        self.health.record_success(identity_key)
        self.breaker.record_success(endpoint)

    def record_failure(
        self,
        identity_key: str | None,
        endpoint: str,
        *,
        severe: bool = True,
    ) -> None:
        if identity_key:
            self.health.record_failure(identity_key, severe=severe)
        if severe:
            self.breaker.record_failure(endpoint)

    def identity_grade(self, identity_key: str) -> str:
        return self.health.grade(identity_key)


__all__ = [
    "AsyncTokenBucket",
    "CircuitBreaker",
    "IdentityHealthTracker",
    "RequestPolicy",
]
