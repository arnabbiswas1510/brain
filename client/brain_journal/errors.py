class JournalError(Exception):
    """An error whose code, but never upstream body, may be displayed."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class ConfigError(JournalError):
    pass


class ProtocolError(JournalError):
    pass


class RemoteError(JournalError):
    pass


class PrivacyError(JournalError):
    pass


class ValidationError(JournalError):
    pass
