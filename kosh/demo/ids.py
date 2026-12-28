from uuid import UUID, uuid5

NAMESPACE = UUID("6b6f7368-0000-4000-8000-000000000000")


def demo_id(*parts: object) -> UUID:
    """The same thing always gets the same ID."""
    return uuid5(NAMESPACE, "/".join(str(part) for part in parts))
