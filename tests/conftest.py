"""What every test is kept from: the card readers and anything else that is not on this computer.

The model servers that read the owner's cards can be reached from here (through ``localhost:8001``
and ``8002`` as well), and they are busy. So no test asks a real reader whether it is there, and a
test that forgets to stand in for the model gets a refusal instead of an answer from it.
"""

import urllib.error
import urllib.parse
import urllib.request

import pytest

READER_PORTS = (8001, 8002)
_urlopen = urllib.request.urlopen


def _local_only(request, *args, **kwargs):
    address = request.full_url if isinstance(request, urllib.request.Request) else str(request)
    parts = urllib.parse.urlsplit(address)
    if parts.scheme in ("http", "https") and (parts.hostname not in ("127.0.0.1", "localhost", "::1")
                                              or parts.port in READER_PORTS):
        raise urllib.error.URLError(f"the tests do not reach out to {parts.netloc}")
    return _urlopen(request, *args, **kwargs)


@pytest.fixture(autouse=True)
def no_real_reader(monkeypatch):
    """The card reader is taken to answer, without being asked; a test that wants it gone says so itself."""
    monkeypatch.setattr(urllib.request, "urlopen", _local_only)
    try:
        from card_grading import identify
    except ImportError:   # without the image libraries there is nothing that would ask
        return
    monkeypatch.setattr(identify, "check_reader",
                        lambda url, model=identify.DEFAULT_MODEL, timeout=0.0: (True, f"{url} answers"))
    monkeypatch.setattr(identify, "check_reader_answers",
                        lambda url, model=identify.DEFAULT_MODEL, timeout=0.0: (True, f"{url} answers"))
    # ... and nothing starts by itself behind a test's back: the cards that wait are worked through when cards
    # come in, not after a while (a test that wants that says so itself)
    try:
        from card_grading import app
    except ImportError:
        return
    monkeypatch.setattr(app, "PIPELINE_START_SECONDS", None)
    monkeypatch.setattr(app, "PIPELINE_RETRY_SECONDS", None)
