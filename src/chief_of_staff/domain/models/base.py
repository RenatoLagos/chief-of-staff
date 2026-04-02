from uuid import UUID

from uuid_extensions import uuid7

EntityId = UUID


def new_id() -> EntityId:
    return uuid7()
