class FBRError(Exception):
    """Structured FBR integration error safe to show after mapping."""

    def __init__(self, message, *, code="", technical=""):
        super().__init__(message)
        self.message = message
        self.code = code
        self.technical = technical


class FBRConfigurationError(FBRError):
    pass


class FBRAuthenticationError(FBRError):
    pass


class FBRNetworkError(FBRError):
    pass


class FBRResponseError(FBRError):
    pass


class LocalValidationError(FBRError):
    def __init__(self, errors, *, code="", message=None):
        super().__init__(message or "Invoice failed local validation.", code=code)
        self.errors = list(errors)
