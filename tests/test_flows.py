"""The example and the test flows run in a real Wirefly: on a fake Open-Meteo, and on the real one:

OPEN_METEO=1 uv run pytest tests/test_flows.py    (2 calls)
"""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from wirefly.registry import default_registry
from wirefly.server import create_app
from wirefly.studio.worker import node_classes

import weather_nodes
from tests.test_nodes import fake  # noqa: F401

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def app(project: Path) -> TestClient:
    registry = default_registry()
    registry.register_all([c for c in node_classes(weather_nodes) if c.__dict__.get("type")], source="pack")
    return TestClient(create_app(project, registry=registry))


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("WIREFLY_AUTH", "off")
    shutil.copytree(EXAMPLES / "tests", tmp_path / "tests")  # the app saves the project: keep the repository's copy
    return tmp_path / "tests"


def passes(client: TestClient) -> None:
    report = client.post("/api/tests/run", json={}).raise_for_status().json()
    assert [r["state"] for r in report["results"]] == ["pass"] * 3, report["results"]


def test_the_test_flows(project, fake) -> None:  # noqa: F811
    with app(project) as client:
        flow = yaml.safe_load((project / "flows" / "weather-tests.yaml").read_text())
        assert set(client.app.state.runtime.nodes) == {n["id"] for n in flow["nodes"]}  # every node started
        assert fake.calls == []  # nothing runs by itself
        passes(client)
    assert len(fake.calls) == 2


def test_the_example(project, fake, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setenv("LATITUDE", "48.8566")
    monkeypatch.setenv("LONGITUDE", "2.3522")
    shutil.copy(EXAMPLES / "weather.yaml", project / "flows" / "weather-tests.yaml")
    with app(project) as client:
        nodes = client.app.state.runtime.nodes
        assert client.post("/api/nodes/wx-hourly/inject", json={}).is_success
        client.portal.call(asyncio.sleep, 0.5)
        text = nodes["wx-text"].ui.value
        assert text.startswith("**20.5 °C**, light rain · 1.0 mm of rain from 15:00")
        assert "| 20/06 | light rain | 20.5° | 20.5° | 20.5 mm |\n| 21/06 |" in text and "open-meteo.com" in text
        assert nodes["wx-now"].ui.value["temperature"] == 20.5
        assert nodes["wx-left"].ui.value.startswith("3.9 kWh still to come of 10.3")


@pytest.mark.skipif(not os.environ.get("OPEN_METEO"), reason="calls the real service: set OPEN_METEO=1")
def test_the_test_flows_on_the_real_service(project) -> None:
    with app(project) as client:
        passes(client)
