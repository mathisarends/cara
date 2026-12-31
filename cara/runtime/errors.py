from collections.abc import Generator
from contextlib import contextmanager


class IntegrationError(RuntimeError):
    pass


@contextmanager
def integration_boundary() -> Generator[None]:
    try:
        yield
    except Exception as error:
        raise IntegrationError(type(error).__name__) from error
