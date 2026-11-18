from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from homestay.channels.cli import CliChannel
from homestay.config import ROOT
from homestay.engine.data import DataStore, load
from homestay.flow.conversation import Bot
from homestay.llm.stub import StubClient
from homestay.metrics import Metrics
from homestay.models import Message

TODAY = date(2026, 11, 18)  # a Wednesday; sample data runs 2026-11-18 .. 2027-02-25


@pytest.fixture(scope="session")
def data():
    return load(ROOT / "data")


@pytest.fixture
def bot(tmp_path: Path):
    metrics = Metrics()
    client = StubClient(metrics)
    b = Bot(client, DataStore(ROOT / "data"), CliChannel(), metrics, today=lambda: TODAY)
    b.stub = client  # type: ignore[attr-defined]
    return b


def msg(text: str, guest: str = "g1", msg_id: str | None = None) -> Message:
    kw = {"msg_id": msg_id} if msg_id else {}
    return Message(channel="cli", guest_id=guest, text=text, **kw)
