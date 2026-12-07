"""Load balancer rules that a change request must respect (LB-xxx)."""

from __future__ import annotations

from dataclasses import dataclass

from netops.domain.change_request.target import ChangeAction
from netops.domain.load_balancer.backend import LbBackend
from netops.domain.shared.policy import Violation


@dataclass(frozen=True, slots=True)
class LbPolicy:
    def check(self, backend: LbBackend, action: ChangeAction) -> list[Violation]:
        if action is ChangeAction.DELETE:
            return []
        address = backend.address
        if (
            address.is_loopback
            or address.is_link_local
            or address.is_unspecified
            or address.is_multicast
        ):
            return [Violation("LB-002", f"{address} is a reserved address, not a backend")]
        if not address.is_private:
            return [
                Violation(
                    "LB-001",
                    f"backend {address} must be a private address inside the network",
                )
            ]
        return []
