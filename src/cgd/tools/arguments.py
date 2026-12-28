from pydantic import BaseModel, ConfigDict


class Arguments(BaseModel):
    """Input of a tool. Docstring and fields are what the model gets to see."""

    model_config = ConfigDict(extra="forbid")
