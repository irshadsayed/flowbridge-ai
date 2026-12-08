"""Shared objects and FastAPI dependencies.

`Container` holds everything the app needs (settings, DB sessions, partner client,
LLM helper). It is created once in `create_app()` and stored on `app.state`, which
is what makes the app easy to test: tests build a container with fakes.
"""

from collections.abc import Iterator
from dataclasses import dataclass

from fastapi import Request
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.integrations.client import ExternalApiClient
from app.integrations.mock_services import MockPartnerService
from app.services.llm import MessageGenerator


@dataclass
class Container:
    settings: Settings
    engine: Engine
    session_factory: sessionmaker[Session]
    gateway: ExternalApiClient
    mock_partner: MockPartnerService
    messages: MessageGenerator


def get_container(request: Request) -> Container:
    return request.app.state.container


def get_db(request: Request) -> Iterator[Session]:
    with request.app.state.container.session_factory() as session:
        yield session
