"""Notification adapter. Writes to the log until e-mail or chat delivery is wired."""

from __future__ import annotations

import logging

from netops.domain.change_request.change_request import ChangeRequest

log = logging.getLogger("netops.notifications")


class LoggingNotifier:
    def notify(self, change_request: ChangeRequest, message: str) -> None:
        log.info(
            "notify %s: %s",
            change_request.requester,
            message,
            extra={"change_request_id": str(change_request.id), "status": change_request.status},
        )
