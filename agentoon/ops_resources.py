import fcntl
import os
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

import psutil
from pydantic import BaseModel, ConfigDict, NonNegativeFloat, NonNegativeInt, PositiveFloat, PositiveInt

GIB = 1 << 30


class _Policy(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)

    memory_gib: NonNegativeFloat | None = None
    storage_gib: NonNegativeFloat | None = None
    cpu_cores: NonNegativeInt | None = None
    free_memory_gib: NonNegativeFloat = 0
    free_storage_gib: NonNegativeFloat = 0
    heavy_gib: NonNegativeFloat | None = None
    heavy_slots: NonNegativeInt | None = None

    def heavy(self, memory_gib: float) -> bool:
        if self.heavy_gib is None:
            return self.heavy_slots is not None
        return memory_gib >= self.heavy_gib


class _Amounts(BaseModel):
    model_config = ConfigDict(
        strict=True, allow_inf_nan=False, extra="forbid", hide_input_in_errors=True
    )

    memory_gib: NonNegativeFloat
    storage_gib: NonNegativeFloat
    cpu_cores: NonNegativeInt

    def blocked(self, requested: "_Amounts", policy: _Policy, heavy_count: int) -> list[str]:
        blocked = [name for name, value in self.model_dump().items() if getattr(requested, name) > value]
        slots = policy.heavy_slots if policy.heavy_slots is not None else 1
        if policy.heavy(requested.memory_gib) and heavy_count >= slots:
            blocked.append("heavy_slots")
        return blocked


class _Lease(_Amounts):
    cpu_cores: PositiveInt
    owner: str
    volume_id: int
    expires_at: PositiveFloat

    def receipt(self, reservation_id: str) -> dict[str, object]:
        return {"reservation_id": reservation_id, **self.model_dump(exclude={"owner"})}


class _Ledger(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    reservations: dict[str, _Lease]


class _Capacity:
    def __init__(self, scratch: Path, policy: _Policy, ledger: _Ledger) -> None:
        self.policy: _Policy = policy
        self.volume_id: int = scratch.stat().st_dev
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage(str(scratch))
        self.memory_gib: float = memory.total / GIB
        self.available_memory_gib: float = memory.available / GIB
        self.storage_gib: float = disk.total / GIB
        self.free_storage_gib: float = disk.free / GIB
        self.cpu_cores: int = psutil.cpu_count() or 1
        leases = ledger.reservations.values()
        self.heavy_count: int = sum(policy.heavy(lease.memory_gib) for lease in leases)
        self.reserved: _Amounts = _Amounts(
            memory_gib=self._total(lease.memory_gib for lease in leases),
            storage_gib=self._total(
                lease.storage_gib for lease in leases if lease.volume_id == self.volume_id
            ),
            cpu_cores=sum(lease.cpu_cores for lease in leases),
        )
        cores = self.cpu_cores if policy.cpu_cores is None else min(self.cpu_cores, policy.cpu_cores)
        self.reservable: _Amounts = _Amounts(
            memory_gib=self._remaining(
                self.available_memory_gib, policy.free_memory_gib,
                policy.memory_gib, self.reserved.memory_gib,
            ),
            storage_gib=self._remaining(
                self.free_storage_gib, policy.free_storage_gib,
                policy.storage_gib, self.reserved.storage_gib,
            ),
            cpu_cores=max(0, cores - self.reserved.cpu_cores),
        )

    @staticmethod
    def _total(amounts: Iterable[float]) -> float:
        return float(sum(Decimal(str(amount)) for amount in amounts))

    @staticmethod
    def _remaining(free: float, headroom: float, ceiling: float | None, reserved: float) -> float:
        limit = Decimal(str(free)) - Decimal(str(headroom))
        if ceiling is not None:
            limit = min(limit, Decimal(str(ceiling)))
        return max(0.0, float(limit - Decimal(str(reserved))))

    def admit(self, lease: _Lease) -> None:
        if blocked := self.reservable.blocked(lease, self.policy, self.heavy_count):
            raise BlockingIOError(f"Insufficient capacity for {', '.join(blocked)}")

    def status(self) -> dict[str, object]:
        swap = psutil.swap_memory()
        return {
            "memory_gib": self.memory_gib,
            "available_memory_gib": self.available_memory_gib,
            "swap_gib": swap.total / GIB,
            "used_swap_gib": swap.used / GIB,
            "cpu_cores": self.cpu_cores,
            "load_average": list(os.getloadavg()),
            "volume_id": self.volume_id,
            "storage_gib": self.storage_gib,
            "free_storage_gib": self.free_storage_gib,
            "reserved": self.reserved.model_dump(),
            "reservable": self.reservable.model_dump(),
            "heavy_count": self.heavy_count,
            "policy": self.policy.model_dump(exclude_none=True),
        }


class Resources:
    def __init__(self, state: Path, scratch: Path, owner: str, policy: dict[str, object]) -> None:
        if not isinstance(owner, str) or not owner.strip():
            raise ValueError("Expected a nonempty reservation owner")
        self.state: Path = state.resolve()
        self.scratch: Path = scratch.resolve()
        self.owner: str = owner
        unknown = policy.keys() - _Policy.model_fields.keys() - {"hosts"}
        if unknown:
            raise ValueError(f"Unknown Ops limits: {sorted(unknown)}")
        self.policy: _Policy = _Policy.model_validate(policy)
        self.path: Path = self.state / "reservations.json"

    def _read(self) -> _Ledger:
        try:
            descriptor = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return _Ledger(reservations={})
        with os.fdopen(descriptor, "rb") as source:
            ledger = _Ledger.model_validate_json(source.read())
        now = time.time()
        ledger.reservations = {key: lease for key, lease in ledger.reservations.items() if lease.expires_at > now}
        return ledger

    def _save(self, ledger: _Ledger) -> None:
        with NamedTemporaryFile(dir=self.state, prefix=".reservations-", delete=False) as temporary:
            try:
                temporary.write(ledger.model_dump_json().encode())
                temporary.flush()
                os.fsync(temporary.fileno())
                os.replace(temporary.name, self.path)
            finally:
                Path(temporary.name).unlink(missing_ok=True)

    @contextmanager
    def _locked(self) -> Iterator[_Ledger]:
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
        with os.fdopen(os.open(self.state / "reservations.lock", flags, 0o600), "r+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            ledger = self._read()
            yield ledger
            self._save(ledger)

    @staticmethod
    def _expiry(ttl_seconds: int) -> float:
        if type(ttl_seconds) is not int or not 0 < ttl_seconds <= 2**63 - 1:
            raise ValueError("Expected a positive integer TTL in seconds")
        return time.time() + ttl_seconds

    def _owned(self, ledger: _Ledger, reservation_id: str) -> _Lease:
        lease = ledger.reservations.get(reservation_id) if isinstance(reservation_id, str) else None
        if lease is None or lease.owner != self.owner:
            raise ValueError("Unknown or expired reservation")
        return lease

    def machine_status(self) -> dict[str, object]:
        ledger = self._read()
        return {
            **_Capacity(self.scratch, self.policy, ledger).status(),
            "reservation_count": len(ledger.reservations),
            "reservations": [
                lease.receipt(key) for key, lease in ledger.reservations.items() if lease.owner == self.owner
            ],
        }

    @staticmethod
    def blocked(status: dict[str, object], memory_gib: float, storage_gib: float, cpu_cores: int) -> list[str]:
        requested = _Amounts(memory_gib=memory_gib, storage_gib=storage_gib, cpu_cores=cpu_cores)
        if not cpu_cores or not (memory_gib or storage_gib):
            raise ValueError("Request at least one core and positive memory or storage")
        free = _Amounts.model_validate(status["reservable"])
        policy = _Policy.model_validate(status["policy"])
        return free.blocked(requested, policy, int(status["heavy_count"]))

    def reserve_resources(
        self, memory_gib: float, storage_gib: float = 0, cpu_cores: int = 1, ttl_seconds: int = 3600
    ) -> dict[str, object]:
        with self._locked() as ledger:
            capacity = _Capacity(self.scratch, self.policy, ledger)
            lease = _Lease(
                owner=self.owner,
                memory_gib=memory_gib,
                storage_gib=storage_gib,
                cpu_cores=cpu_cores,
                volume_id=capacity.volume_id,
                expires_at=self._expiry(ttl_seconds),
            )
            if not lease.memory_gib and not lease.storage_gib:
                raise ValueError("Expected positive memory or storage")
            capacity.admit(lease)
            reservation_id = uuid4().hex
            ledger.reservations[reservation_id] = lease
            return lease.receipt(reservation_id)

    def release_resources(self, reservation_id: str) -> dict[str, object]:
        with self._locked() as ledger:
            self._owned(ledger, reservation_id)
            del ledger.reservations[reservation_id]
            return {"reservation_id": reservation_id, "released": True}

    def renew(self, reservation_id: str, ttl_seconds: int) -> dict[str, object]:
        with self._locked() as ledger:
            lease = self._owned(ledger, reservation_id)
            lease.expires_at = self._expiry(ttl_seconds)
            return lease.receipt(reservation_id)
