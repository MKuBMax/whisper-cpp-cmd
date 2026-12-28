"""Watchdog interruption reaches the persistent MLX worker boundary."""

from core.model import ModelEngine


def test_interrupt_calls_backend_interrupt():
    engine = ModelEngine()
    calls = []

    class FakeBackend:
        def interrupt(self):
            calls.append("stop")

    engine._backend = FakeBackend()
    engine.interrupt_backend()
    assert calls == ["stop"]


def test_interrupt_safe_without_backend():
    ModelEngine().interrupt_backend()


def test_interrupt_safe_without_interrupt_hook():
    engine = ModelEngine()
    engine._backend = object()
    engine.interrupt_backend()


def test_mlx_backend_release_is_idempotent_without_worker():
    from core.model import MLXAudioBackend

    backend = MLXAudioBackend()
    backend.release_resources()
    backend.unload()
    assert not backend.is_loaded
