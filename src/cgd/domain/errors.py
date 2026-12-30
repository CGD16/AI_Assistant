class StorageError(Exception):
    """Saved data could not be read or written. The message is safe to show to the user."""


class RequestError(Exception):
    """A request cannot be accepted. The message is safe to show to the user."""


class ToolError(Exception):
    """A tool could not do its work. The message is shown to the user and to the model.

    `code` names technical reasons, which are no decision of the user: FOCUS_UNKNOWN,
    OVERRIDE_DETECTED, PORTAL_DENIED, DISPATCH_FAILED (GNOME did not take the input),
    INVALID_ARGUMENTS, NO_STATE_CHANGE, REPEAT_BLOCKED, RETRY_LIMIT, SEARCH_NO_MATCH,
    SEARCH_AMBIGUOUS, SEARCH_LIMIT, FOCUS_FAILED, WINDOW_MINIMIZED (it is open, but stays in the
    background), WAYLAND_RESTRICTED (GNOME offers no way to bring it to the front) and others.
    `cause` is only for the list of actions.
    """

    def __init__(self, message: str = "", code: str = "", cause: str = ""):
        super().__init__(message)
        self.code = code
        self.cause = cause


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
