class NodeOfflineError(RuntimeError):
    """Raised when a node is needed while it is not connected."""


class NodeCapabilityError(RuntimeError):
    """Raised when a connected node lacks the device Cara wants to use."""
