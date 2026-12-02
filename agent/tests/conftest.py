import pytest

from macdeck.executor import Executor, Result


class FakeExecutor(Executor):
    """Registra le chiamate invece di eseguirle.

    `replies` mappa una sottostringa del comando al Result da restituire;
    la prima chiave contenuta nel comando vince. Senza corrispondenze
    risponde ok.
    """

    def __init__(self, replies: dict[str, Result] | None = None):
        self.calls: list[tuple[str, ...]] = []
        self.replies = replies or {}

    def run(self, argv: list[str], timeout: float = 5.0) -> Result:
        self.calls.append(tuple(argv))
        joined = " ".join(argv)
        for needle, reply in self.replies.items():
            if needle in joined:
                return reply
        return Result(True)

    @property
    def scripts(self) -> list[str]:
        """Gli AppleScript passati a osascript, in ordine."""
        return [c[2] for c in self.calls if c[0].endswith("osascript")]


@pytest.fixture
def fake_ex() -> FakeExecutor:
    return FakeExecutor()


@pytest.fixture(autouse=True)
def _niente_rete_ne_memoria(monkeypatch):
    """Nessun test deve uscire in rete, e le memorie di modulo della sonda
    claude (limiti dell'account, transcript, finestre) ripartono vuote."""
    from macdeck import sources

    def vietato(*a, **k):
        raise AssertionError("un test ha provato a uscire in rete")

    monkeypatch.setattr(sources, "http_get_json", vietato)
    # Alcuni test (doctor) usano l'Executor vero: non devono poter leggere
    # il Portachiavi di chi li lancia. Il finto risponde lo stesso, perche'
    # guarda gli argomenti e non il percorso.
    monkeypatch.setattr(sources, "SECURITY", "/nonexistent/security")
    sources.reset_account_usage()
    sources._transcript_cache.clear()
    sources._transcript_start.clear()
    sources._status_seen.clear()
    sources._windows.update(root=sources._MAI, map={})
    yield
