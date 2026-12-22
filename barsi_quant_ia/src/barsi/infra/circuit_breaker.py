"""Circuit Breaker thread-safe para isolamento de falhas em chamadas de I/O de rede."""
import threading
import time
from enum import Enum
from barsi.infra.logging import logger


class CircuitState(str, Enum):
    CLOSED = "CLOSED"        # Operação normal
    OPEN = "OPEN"            # Falhas consecutivas, chamadas bloqueadas temporariamente
    HALF_OPEN = "HALF_OPEN"  # Tentativa controlada de recuperação (limite de sondagem concorrente)


class CircuitBreakerOpenException(Exception):
    pass


class CircuitBreaker:
    def __init__(
        self,
        name: str,
        failure_threshold: int = 3,
        recovery_time_sec: float = 60.0,
        half_open_max_calls: int = 1,
    ):
        self.name = name
        self.failure_threshold = failure_threshold
        self.recovery_time_sec = recovery_time_sec
        self.half_open_max_calls = max(1, int(half_open_max_calls))
        self.state = CircuitState.CLOSED
        self.failure_count = 0
        self.last_failure_time = 0.0
        self._half_open_in_flight = 0
        self._lock = threading.Lock()

    def can_execute(self) -> bool:
        with self._lock:
            if self.state == CircuitState.CLOSED:
                return True

            now = time.time()
            if self.state == CircuitState.OPEN:
                if now - self.last_failure_time >= self.recovery_time_sec:
                    self.state = CircuitState.HALF_OPEN
                    self._half_open_in_flight = 1
                    logger.info("circuit_breaker_half_open", name=self.name)
                    return True
                return False

            # HALF_OPEN: restringe chamadas concorrentes de sondagem
            if self._half_open_in_flight >= self.half_open_max_calls:
                return False
            self._half_open_in_flight += 1
            return True

    def record_success(self) -> None:
        with self._lock:
            if self.state != CircuitState.CLOSED:
                logger.info("circuit_breaker_recovered", name=self.name)
            self.state = CircuitState.CLOSED
            self.failure_count = 0
            self._half_open_in_flight = 0

    def record_failure(self) -> None:
        with self._lock:
            self.failure_count += 1
            self.last_failure_time = time.time()
            if self.state == CircuitState.HALF_OPEN:
                self._half_open_in_flight = 0
                self.state = CircuitState.OPEN
                logger.warning("circuit_breaker_reopened_from_half_open", name=self.name, failures=self.failure_count)
            elif self.failure_count >= self.failure_threshold:
                self.state = CircuitState.OPEN
                logger.warning("circuit_breaker_opened", name=self.name, failures=self.failure_count)

