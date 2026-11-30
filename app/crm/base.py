from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True, slots=True)
class CRMTaskInput:
    title: str
    description: str
    deadline: datetime
    correlation_id: str


class CRMTaskProvider(Protocol):
    name: str

    def create_task(self, task: CRMTaskInput) -> str: ...

    def complete_task(self, task_id: str, *, result: str) -> None: ...

    def close(self) -> None: ...
