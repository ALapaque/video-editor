"""Maintien en éveil pendant un traitement : essayé avec des doublures de Windows et de macOS."""

import os
import subprocess
import threading

import pytest

from flouto import eveil


class FakeKernel32:
    def __init__(self, result=1):
        self.calls = []
        self.result = result

    def SetThreadExecutionState(self, flags):  # noqa: N802 - nom de l'API Windows
        self.calls.append((flags, threading.get_ident()))
        return self.result


class FakeProcess:
    def __init__(self, args, **kwargs):
        self.args, self.kwargs = args, kwargs
        self.terminated = self.killed = False
        self.slow = False

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        if self.slow:
            raise subprocess.TimeoutExpired(self.args, timeout)
        return 0

    def kill(self):
        self.killed = True


def _on(monkeypatch, system):
    monkeypatch.setattr(eveil.platform, "system", lambda: system)


def test_windows_prevents_sleep_from_the_working_thread(monkeypatch):
    kernel = FakeKernel32()
    real = eveil._windows
    monkeypatch.setattr(eveil, "_windows", lambda: real(kernel))
    _on(monkeypatch, "Windows")

    def work():
        with eveil.keep_awake():
            assert kernel.calls == [(eveil.ES_CONTINUOUS | eveil.ES_SYSTEM_REQUIRED, threading.get_ident())]

    worker = threading.Thread(target=work)
    worker.start()
    worker.join()
    assert [flags for flags, _ in kernel.calls] == [0x80000001, 0x80000000]
    assert kernel.calls[0][1] == kernel.calls[1][1] != threading.get_ident()  # même fil, celui du travail


def test_macos_runs_caffeinate_tied_to_the_engine(monkeypatch):
    started = []

    def popen(args, **kwargs):
        started.append(FakeProcess(args, **kwargs))
        return started[-1]

    real = eveil._macos
    monkeypatch.setattr(eveil, "_macos", lambda: real(popen))
    _on(monkeypatch, "Darwin")
    with eveil.keep_awake():
        (process,) = started
        assert process.args == ["caffeinate", "-i", "-w", str(os.getpid())]
        assert not process.terminated
    assert process.terminated and not process.killed


def test_macos_stubborn_caffeinate_is_killed(monkeypatch):
    process = None

    def popen(args, **kwargs):
        nonlocal process
        process = FakeProcess(args, **kwargs)
        process.slow = True
        return process

    real = eveil._macos
    monkeypatch.setattr(eveil, "_macos", lambda: real(popen))
    _on(monkeypatch, "Darwin")
    with eveil.keep_awake():
        pass
    assert process.killed


def test_other_systems_do_nothing(monkeypatch):
    _on(monkeypatch, "Linux")
    monkeypatch.setattr(eveil, "_windows", lambda: pytest.fail("pas sous Linux"))
    monkeypatch.setattr(eveil, "_macos", lambda: pytest.fail("pas sous Linux"))
    with eveil.keep_awake():
        pass


@pytest.mark.parametrize("system", ["Windows", "Darwin"])
def test_failure_never_raises(monkeypatch, system):
    _on(monkeypatch, system)
    real_windows, real_macos = eveil._windows, eveil._macos
    monkeypatch.setattr(eveil, "_windows", lambda: real_windows(FakeKernel32(result=0)))

    def missing(*args, **kwargs):
        raise FileNotFoundError("caffeinate")

    monkeypatch.setattr(eveil, "_macos", lambda: real_macos(missing))
    ran = False
    with eveil.keep_awake():
        ran = True
    assert ran


def test_release_failure_never_raises_and_errors_still_pass_through(monkeypatch):
    _on(monkeypatch, "Windows")

    def broken_release():
        raise OSError("refus")

    monkeypatch.setattr(eveil, "_windows", lambda: broken_release)
    with eveil.keep_awake():
        pass
    released = []
    monkeypatch.setattr(eveil, "_windows", lambda: lambda: released.append(True))
    with pytest.raises(ValueError), eveil.keep_awake():
        raise ValueError("erreur du traitement")
    assert released == [True]  # la veille est rétablie même si le traitement échoue
