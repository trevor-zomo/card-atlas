"""What every test is kept from: the card readers and anything else that is not on this computer.

The model servers that read the owner's cards can be reached from here (through ``localhost:8001``
and ``8002`` as well), and they are busy. So no test asks a real reader whether it is there, and a
test that forgets to stand in for the model gets a refusal instead of an answer from it.
"""

import shutil
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager

import pytest

READER_PORTS = (8001, 8002)
_urlopen = urllib.request.urlopen


@pytest.fixture(params=[name for name in ("bun", "node") if shutil.which(name)])
def js_runtime(request):
    """Run each web contract on every available runtime, including the independent Node CI check."""
    return request.param


def _local_only(request, *args, **kwargs):
    address = request.full_url if isinstance(request, urllib.request.Request) else str(request)
    parts = urllib.parse.urlsplit(address)
    if parts.scheme in ("http", "https") and (parts.hostname not in ("127.0.0.1", "localhost", "::1")
                                              or parts.port in READER_PORTS):
        raise urllib.error.URLError(f"the tests do not reach out to {parts.netloc}")
    return _urlopen(request, *args, **kwargs)


@pytest.fixture
def csv_mirror(monkeypatch):
    """Exercise opt-in spreadsheet editing and recovery against the live mirror."""
    monkeypatch.setenv("CARD_GRADING_CSV_MIRROR", "1")


@pytest.fixture
def scanner_home(tmp_path_factory):
    """The test process and its loopback SANE worker must use the same disposable lock."""
    return tmp_path_factory.mktemp("scanner-home")


@pytest.fixture
def sane_profile(monkeypatch):
    """The synthetic readers support setting and reading the essential SANE options."""
    import ctypes

    from card_grading import sane_client as sane

    names = ("source", "mode", "resolution")
    assigned, override = {}, {}

    def control(handle, index, action, value, info):
        name = names[index - 1]
        field = value._obj if name == "resolution" else value
        if action == sane.SANE_ACTION_SET_VALUE:
            assigned[name] = field.value
            if name in override.get("inexact", ()):
                info._obj.value |= sane.SANE_INFO_INEXACT
        elif action == sane.SANE_ACTION_GET_VALUE:
            field.value = override.get(name, assigned[name])
        else:
            raise AssertionError("Unexpected control request")
        return sane.SANE_STATUS_GOOD

    def options(lib, handle):
        lib.sane_control_option = control
        cap = sane.SANE_CAP_SOFT_DETECT | sane.SANE_CAP_SOFT_SELECT
        return {name: (i, sane._SaneOptionDescriptor(
            cap=cap, type=sane.SANE_TYPE_INT if name == "resolution" else sane.SANE_TYPE_STRING,
            size=ctypes.sizeof(ctypes.c_int) if name == "resolution" else 64,
        )) for i, name in enumerate(names, 1)}

    monkeypatch.setattr(sane, "_read_options", options)
    return override


@pytest.fixture(autouse=True)
def no_real_reader(monkeypatch, scanner_home):
    """The card reader is taken to answer, without being asked; a test that wants it gone says so itself."""
    # The app shutdown, trial emulator and direct SANE worker tests all start
    # other Python interpreters. They must share a private test account.
    monkeypatch.setenv("HOME", str(scanner_home))
    monkeypatch.delenv("CARDATLAS_SCANNER_FD", raising=False)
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
    # ... and a state names the set lists that it has just changed, however busy this computer is
    monkeypatch.setattr(app, "GUIDE_WAIT_SECONDS", 30)


@pytest.fixture
def serve_library(monkeypatch):
    """An isolated loopback app. Tests can replace individual scanner stubs after setup."""
    from card_grading import app, capture

    def no_device(*args, **kwargs):
        raise capture.CaptureError("No scanner in the test library. Supply a fake scanner for this test.")

    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(capture, "list_scanners", lambda *a, **kw: [])
    monkeypatch.setattr(capture, "find_scanner", lambda *a, **kw: None)
    monkeypatch.setattr(capture, "inspect_scanner", no_device)
    monkeypatch.setattr(capture, "scan_pages", no_device)

    @contextmanager
    def serving(library, **options):
        with app.make_server(library, port=0, **options) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.025}, daemon=True)
            thread.start()
            try:
                yield server.card_app, f"http://127.0.0.1:{server.server_port}"
            finally:
                server.shutdown()
                thread.join()

    return serving
