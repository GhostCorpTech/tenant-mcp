"""Domain errors. Their texts reach the model, so they say what to do next."""

from __future__ import annotations


class CrmError(Exception):
    code = "error"


class NotFoundError(CrmError):
    """Missing and foreign records are deliberately indistinguishable."""

    code = "not_found"

    def __init__(self, entity: str, record_id: int) -> None:
        super().__init__(f"{entity} {record_id} not found")
        self.entity = entity
        self.record_id = record_id


class InvalidInputError(CrmError):
    code = "invalid_input"
