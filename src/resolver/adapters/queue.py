from __future__ import annotations

import json
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Protocol

from resolver.config import Settings, get_settings


@dataclass
class Message:
    body: dict[str, Any]
    raw: Any = field(default=None, repr=False)  # backend handle needed to settle the message


class MessageQueue(Protocol):
    def send(self, queue: str, body: dict[str, Any]) -> None: ...
    def receive(self, queue: str, max_messages: int = 10, wait_s: float = 5.0) -> list[Message]: ...
    def complete(self, queue: str, msg: Message) -> None: ...
    def dead_letter(self, queue: str, msg: Message, reason: str) -> None: ...


class InMemoryQueue:
    """Process-local queue for tests and single-process dev."""

    def __init__(self) -> None:
        self._q: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
        self.dead: dict[str, list[tuple[dict[str, Any], str]]] = defaultdict(list)

    def send(self, queue: str, body: dict[str, Any]) -> None:
        self._q[queue].append(json.loads(json.dumps(body, default=str)))

    def receive(self, queue: str, max_messages: int = 10, wait_s: float = 5.0) -> list[Message]:
        out = []
        while self._q[queue] and len(out) < max_messages:
            out.append(Message(self._q[queue].popleft()))
        return out

    def complete(self, queue: str, msg: Message) -> None:
        return None

    def dead_letter(self, queue: str, msg: Message, reason: str) -> None:
        self.dead[queue].append((msg.body, reason))

    def depth(self, queue: str) -> int:
        return len(self._q[queue])


class ServiceBusQueue:
    """Azure Service Bus (or the local emulator). Peek-lock receive; caller settles."""

    def __init__(self, connection_string: str = "", namespace: str = ""):
        from azure.servicebus import ServiceBusClient

        if connection_string:
            self.client = ServiceBusClient.from_connection_string(connection_string)
        elif namespace:
            from azure.identity import DefaultAzureCredential

            self.client = ServiceBusClient(namespace, credential=DefaultAzureCredential())
        else:
            raise ValueError("ServiceBusQueue needs a connection string or a namespace")
        self._receivers: dict[str, Any] = {}

    def send(self, queue: str, body: dict[str, Any]) -> None:
        from azure.servicebus import ServiceBusMessage

        with self.client.get_queue_sender(queue) as sender:
            sender.send_messages(
                ServiceBusMessage(json.dumps(body, default=str), content_type="application/json")
            )

    def _receiver(self, queue: str):
        if queue not in self._receivers:
            self._receivers[queue] = self.client.get_queue_receiver(queue)
        return self._receivers[queue]

    def receive(self, queue: str, max_messages: int = 10, wait_s: float = 5.0) -> list[Message]:
        msgs = self._receiver(queue).receive_messages(
            max_message_count=max_messages, max_wait_time=wait_s
        )
        return [Message(json.loads(str(m)), raw=m) for m in msgs]

    def complete(self, queue: str, msg: Message) -> None:
        self._receiver(queue).complete_message(msg.raw)

    def dead_letter(self, queue: str, msg: Message, reason: str) -> None:
        self._receiver(queue).dead_letter_message(msg.raw, reason=reason[:4096])


def get_queue(settings: Settings | None = None) -> MessageQueue:
    s = settings or get_settings()
    if s.queue_backend == "servicebus":
        return ServiceBusQueue(s.servicebus_connection_string, s.servicebus_namespace)
    return InMemoryQueue()
