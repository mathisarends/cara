class TurnAlreadyActiveError(RuntimeError):
    pass


class BackendStreamEndedError(ConnectionError):
    pass
