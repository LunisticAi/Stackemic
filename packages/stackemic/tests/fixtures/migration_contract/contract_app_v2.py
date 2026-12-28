"""The application of the contract suite after a model change: one more nullable column."""

import os
from pathlib import Path

from stackemic import BaseModel, JobsConfig, SchemaManagementConfig, Stack, Stackemic, job
from stackemic.databases import SQLite
from stackemic.schema import Column, Integer, String

PROJECT_ROOT = Path(os.environ["CONTRACT_PROJECT_ROOT"])
DATABASE = Path(os.environ["CONTRACT_DATABASE"])
MODE = os.environ.get("CONTRACT_SCHEMA_MODE", "verify")


async def _deliver(self, title: str) -> None:
    del self, title


class Note(Stack(BaseModel)):
    __tablename__ = "contract_notes"

    id: int = Column(Integer, primary_key=True, autoincrement=True)
    title: str = Column(String(120), nullable=False)
    priority: int | None = Column(Integer, nullable=True)

    deliver = job(_deliver)


app = Stackemic(
    "contract-app",
    stacks=[Note],
    database=SQLite(str(DATABASE)),
    jobs=JobsConfig(),
    mode="prod" if MODE == "verify" else "dev",
    schema_management=SchemaManagementConfig(mode=MODE),
    project_root=PROJECT_ROOT,
)
