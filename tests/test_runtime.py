from langgraph.store.sqlite import SqliteStore

from briefhound.config import Settings
from briefhound.runtime import _connect, build_providers


def test_store_can_be_opened_by_two_processes_at_once(tmp_path):
    """Regression: SqliteStore.setup() left an implicit transaction open, so a second process
    (the CLI next to the web server) failed with 'database is locked'."""
    path = tmp_path / "store.sqlite"
    server = SqliteStore(_connect(path, autocommit=True))
    server.setup()
    server.put(("users", "a"), "profile", {"currency": "EUR"})

    cli = SqliteStore(_connect(path, autocommit=True))
    cli.setup()
    cli.put(("users", "b"), "profile", {"currency": "INR"})
    assert server.get(("users", "b"), "profile").value == {"currency": "INR"}


def test_providers_follow_configured_order():
    settings = Settings(
        _env_file=None,
        jobs_providers="jooble,adzuna",
        jooble_api_key="k",
        adzuna_app_id=None,
        adzuna_app_key=None,
    )
    providers = build_providers(settings)
    assert [p.name for p in providers] == ["jooble", "adzuna"]
    assert providers[0].available() and not providers[1].available()
