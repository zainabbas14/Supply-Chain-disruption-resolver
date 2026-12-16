"""Queue consumer: notices -> triage -> escalations.

Locally against the Service Bus emulator (compose --profile bus); in M4 a Container App with
KEDA scale-to-zero on queue length, so idle cost is $0.
Poison messages (bad schema) are dead-lettered, not retried forever.
"""

from __future__ import annotations

import logging
import signal

from pydantic import ValidationError

from resolver.adapters.queue import MessageQueue, get_queue
from resolver.agent.router import TriageService
from resolver.config import get_settings
from resolver.schemas import TriageRequest

log = logging.getLogger("resolver.worker")


def process_batch(svc: TriageService, q: MessageQueue, notice_q: str, escalation_q: str,
                  max_messages: int = 10, wait_s: float = 5.0) -> dict[str, int]:
    stats = {"processed": 0, "escalated": 0, "dead_lettered": 0, "failed": 0}
    for msg in q.receive(notice_q, max_messages=max_messages, wait_s=wait_s):
        try:
            req = TriageRequest.model_validate(msg.body)
        except ValidationError as e:
            q.dead_letter(notice_q, msg, f"schema: {e.error_count()} errors")
            stats["dead_lettered"] += 1
            continue
        try:
            res = svc.triage(req)
        except Exception:  # noqa: BLE001 - leave unsettled -> redelivered, then DLQ by broker
            log.exception("triage failed for %s", req.notice.notice_id)
            stats["failed"] += 1
            continue
        if res.route == "agent":
            q.send(escalation_q, res.model_dump(mode="json"))
            stats["escalated"] += 1
        q.complete(notice_q, msg)
        stats["processed"] += 1
    return stats


def main() -> None:
    from resolver.serving.factory import build_service

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    s = get_settings()
    svc, q = build_service(s), get_queue(s)
    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.info("worker up: %s -> %s", s.notice_queue, s.escalation_queue)
    while running:
        stats = process_batch(svc, q, s.notice_queue, s.escalation_queue)
        if stats["processed"] or stats["dead_lettered"]:
            log.info("%s", stats)


if __name__ == "__main__":
    main()
