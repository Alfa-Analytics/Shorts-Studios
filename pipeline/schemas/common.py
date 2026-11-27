from pydantic import BaseModel, ConfigDict


class Strict(BaseModel):
    """Base for all stage files: unknown fields are an error, not silently dropped."""

    model_config = ConfigDict(extra="forbid")
