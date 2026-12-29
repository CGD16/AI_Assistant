class StorageError(Exception):
    """Saved data could not be read or written. The message is safe to show to the user."""


class RequestError(Exception):
    """A request cannot be accepted. The message is safe to show to the user."""


class ToolError(Exception):
    """A tool could not do its work. The message is shown to the user and to the model."""


class Interrupted(ToolError):
    """The user used mouse or keyboard, so the assistant let go of them."""


class ModelError(Exception):
    """The model could not answer. The message is safe to show to the user."""


class ModelUnavailable(ModelError):
    """The model server cannot be reached."""


class ModelNotFound(ModelError):
    """The configured model is not installed."""


class ModelTimeout(ModelError):
    """The model server stopped responding."""


class SpeechError(Exception):
    """Speech could not be recognised. The message is safe to show to the user."""
