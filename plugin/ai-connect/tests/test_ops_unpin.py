"""ai-connect unpin (ADR 0012, Rollback): put this machine's peer back on plain ws://. tmp directories only.

Must-allow: a pinned machine, and one holding half a pin, is written back to
ws:// with its token and name kept, once the port answers (or --offline).
Must-refuse: a closed port, no usable bridge_url, no port left to derive, an
unpinned machine, and an endpoint that changed during the check; each leaves
config.yaml byte for byte as it was.
"""

import pytest
import yaml

import test_server_harness  # noqa: F401  # pylint: disable=unused-import  # puts the repo root on sys.path first

import ai_connect_cli as cli  # noqa: E402
import join_codes as jc  # noqa: E402
from test_ops_tls import NAME, TOKEN, client_config, port_answering  # noqa: E402

PIN = "cd" * 32


def laptop_config(tmp_path, url, fingerprint=None):
    path = tmp_path / "laptop.yaml"
    jc.write_config(path, client_config(url, fingerprint))
    return path


def client_of(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))["client"]


def unpin(path, *extra):
    return cli.main(["--config", str(path), "unpin", *extra])


def assert_plain(path, port):
    client = client_of(path)
    assert client["bridge_url"] == f"ws://127.0.0.1:{port}"
    assert "bridge_fingerprint" not in client
    assert client["token"] == TOKEN and client["name"] == NAME


# --- must allow -----------------------------------------------------------------------


def test_unpin_goes_to_the_port_below_the_wss_one(tmp_path, capsys):
    with port_answering("silent") as port:
        path = laptop_config(tmp_path, f"wss://127.0.0.1:{port + 1}", PIN)
        assert unpin(path) == 0
    assert_plain(path, port)
    out = capsys.readouterr().out
    assert TOKEN not in out and "Restart" in out


def test_unpin_takes_a_port(tmp_path):
    path = laptop_config(tmp_path, "wss://127.0.0.1:10000", PIN)
    with port_answering("silent") as port:
        assert unpin(path, "--port", str(port)) == 0
    assert_plain(path, port)


def test_unpin_offline_writes_without_checking(tmp_path, capsys):
    path = laptop_config(tmp_path, "wss://127.0.0.1:10000", PIN)
    with port_answering("closed") as port:
        assert unpin(path, "--port", str(port), "--offline") == 0
    assert "not checked (--offline)" in capsys.readouterr().out
    assert_plain(path, port)


def test_unpin_dry_run_writes_nothing(tmp_path, capsys):
    path = laptop_config(tmp_path, "wss://127.0.0.1:10000", PIN)
    before = path.read_bytes()
    assert unpin(path, "--dry-run") == 0
    assert "would:" in capsys.readouterr().out
    assert path.read_bytes() == before
    assert not (tmp_path / jc.LOCK_FILE).exists()


@pytest.mark.parametrize("scheme,fingerprint,below", [("ws", PIN, 0), ("wss", None, 1)])
def test_unpin_repairs_half_a_pin(tmp_path, scheme, fingerprint, below):
    """A ws:// URL keeps its port; a wss:// one gets the port below, pinned or not."""
    with port_answering("silent") as port:
        path = laptop_config(tmp_path, f"{scheme}://127.0.0.1:{port + below}", fingerprint)
        assert unpin(path) == 0
    assert_plain(path, port)


# --- must refuse ----------------------------------------------------------------------


def test_unpin_writes_nothing_when_the_port_does_not_answer(tmp_path, capsys):
    path = laptop_config(tmp_path, "wss://127.0.0.1:10000", PIN)
    before = path.read_bytes()
    with port_answering("closed") as port:
        assert unpin(path, "--port", str(port)) == 1
    err = capsys.readouterr().err
    assert "not unpinned" in err and "--offline" in err
    assert path.read_bytes() == before


def test_unpin_on_an_unpinned_machine_says_already_and_writes_nothing(tmp_path, capsys):
    path = laptop_config(tmp_path, "ws://127.0.0.1:9999")
    before = path.read_bytes()
    assert unpin(path, "--offline") == 1
    assert "already" in capsys.readouterr().err
    assert path.read_bytes() == before


@pytest.mark.parametrize("url", ["", "wss://127.0.0.1", "https://127.0.0.1:10000", "wss://hunter2-secret"])
def test_unpin_needs_a_usable_bridge_url(tmp_path, capsys, url):
    path = laptop_config(tmp_path, url, PIN)
    before = path.read_bytes()
    assert unpin(path, "--offline") == 1
    printed = capsys.readouterr()
    assert "join a Bridge first" in printed.err and "hunter2" not in printed.out + printed.err
    assert path.read_bytes() == before


@pytest.mark.parametrize("url,extra", [("wss://127.0.0.1:1", []), ("wss://127.0.0.1:10000", ["--port", "0"]),
                                       ("wss://127.0.0.1:10000", ["--port", "65536"])])
def test_unpin_refuses_a_port_out_of_range(tmp_path, capsys, url, extra):
    path = laptop_config(tmp_path, url, PIN)
    before = path.read_bytes()
    assert unpin(path, "--offline", *extra) == 2
    assert "--port" in capsys.readouterr().err
    assert path.read_bytes() == before


@pytest.mark.parametrize("fingerprint", [PIN, None])
@pytest.mark.parametrize("extra", [[], ["--offline"], ["--dry-run"]])
def test_unpin_refuses_the_wss_port_as_the_ws_port(tmp_path, capsys, monkeypatch, fingerprint, extra):
    """The handshake, token and all, would go in clear to the TLS listener."""
    monkeypatch.setattr(cli, "_reachable", lambda _host, _port: cli.REACHABLE)
    path = laptop_config(tmp_path, "wss://127.0.0.1:10000", fingerprint)
    before = path.read_bytes()
    assert unpin(path, "--port", "10000", *extra) == 2
    assert "wss:// port" in capsys.readouterr().err
    assert path.read_bytes() == before


def test_unpin_refuses_an_endpoint_changed_during_the_check(tmp_path, capsys, monkeypatch):
    path = laptop_config(tmp_path, "wss://127.0.0.1:10000", PIN)

    def repinned(_host, _port):
        jc.write_config(path, client_config("wss://127.0.0.2:10000", "ab" * 32))
        return cli.REACHABLE

    monkeypatch.setattr(cli, "_reachable", repinned)
    assert unpin(path) == 1
    assert "changed" in capsys.readouterr().err
    assert client_of(path)["bridge_url"] == "wss://127.0.0.2:10000"
    assert client_of(path)["bridge_fingerprint"] == "ab" * 32


# --- a Bridge machine with server.tls.required: no ws:// listener, so its own peer stays on wss:// ----


def bridge_machine(tmp_path, server, url="wss://127.0.0.1:10000", fingerprint=PIN):
    """The Bridge machine's config.yaml: server: beside its own peer's client:. None: no server: block."""
    path = tmp_path / "bridge.yaml"
    config = client_config(url, fingerprint)
    config.pop("server", None)
    if server is not None:
        config["server"] = {"host": "127.0.0.1", "port": 9999, **server}
    jc.write_config(path, config)
    return path


REQUIRED = {"tls": {"required": True}}


def assert_refused(path, before, capsys):
    printed = capsys.readouterr()
    assert "ai-connect bridge tls allow-plain" in printed.err and "server.tls.required" in printed.err
    assert "would:" not in printed.out and TOKEN not in printed.out + printed.err
    assert path.read_bytes() == before


@pytest.mark.parametrize("extra", [[], ["--offline"], ["--dry-run"], ["--offline", "--dry-run"]])
def test_unpin_is_refused_on_a_bridge_that_requires_tls(tmp_path, capsys, monkeypatch, extra):
    """The port answering is no way round it: `tls require` ran and the Bridge has not restarted."""
    monkeypatch.setattr(cli, "_reachable", lambda _host, _port: cli.REACHABLE)
    path = bridge_machine(tmp_path, REQUIRED)
    before = path.read_bytes()
    assert unpin(path, *extra) == 1
    assert_refused(path, before, capsys)


@pytest.mark.parametrize("url,fingerprint", [("ws://127.0.0.1:9999", PIN), ("wss://127.0.0.1:10000", None)])
def test_unpin_refuses_half_a_pin_on_a_bridge_that_requires_tls(tmp_path, capsys, url, fingerprint):
    path = bridge_machine(tmp_path, REQUIRED, url, fingerprint)
    before = path.read_bytes()
    assert unpin(path, "--offline") == 1
    assert_refused(path, before, capsys)


def test_unpin_is_refused_when_tls_becomes_required_during_the_check(tmp_path, capsys, monkeypatch):
    path = bridge_machine(tmp_path, {})
    after = []

    def required_meanwhile(_host, _port):
        bridge_machine(tmp_path, REQUIRED)
        after.append(path.read_bytes())
        return cli.REACHABLE

    monkeypatch.setattr(cli, "_reachable", required_meanwhile)
    assert unpin(path) == 1
    assert_refused(path, after[0], capsys)


@pytest.mark.parametrize("server", [None, {}, {"tls": {}}, {"tls": {"required": False}}],
                         ids=["no-server", "no-tls", "no-key", "required-false"])
def test_unpin_is_allowed_where_ws_is_served(tmp_path, server):
    path = bridge_machine(tmp_path, server)
    assert unpin(path, "--offline") == 0
    assert_plain(path, 9999)


def test_unpin_is_allowed_after_allow_plain(tmp_path):
    path = bridge_machine(tmp_path, REQUIRED)
    assert cli.main(["--config", str(path), "bridge", "tls", "allow-plain"]) == 0
    assert unpin(path, "--offline") == 0
    assert_plain(path, 9999)


# --- join --unpin is the same move -----------------------------------------------------


def join_token(path, tmp_path, *extra):
    token_file = tmp_path / "peer.token"
    token_file.write_text(TOKEN, encoding="utf-8")
    return cli.main(["--config", str(path), "join", "--token-file", str(token_file), "--bridge", "127.0.0.1:9999",
                     "--name", NAME, "--force", "--unpin", *extra])


@pytest.mark.parametrize("extra", [[], ["--offline"], ["--dry-run"]])
def test_join_unpin_is_refused_on_a_bridge_that_requires_tls(tmp_path, capsys, monkeypatch, extra):
    monkeypatch.setattr(cli, "_reachable", lambda _host, _port: cli.REACHABLE)
    path = bridge_machine(tmp_path, REQUIRED)
    before = path.read_bytes()
    assert join_token(path, tmp_path, *extra) == 1
    assert_refused(path, before, capsys)


def test_join_unpin_is_refused_when_tls_becomes_required_during_the_check(tmp_path, capsys, monkeypatch):
    path = bridge_machine(tmp_path, {})
    after = []

    def required_meanwhile(_host, _port):
        bridge_machine(tmp_path, REQUIRED)
        after.append(path.read_bytes())
        return cli.REACHABLE

    monkeypatch.setattr(cli, "_reachable", required_meanwhile)
    assert join_token(path, tmp_path) == 1
    assert_refused(path, after[0], capsys)


@pytest.mark.parametrize("extra", [[], ["--dry-run"]])
def test_join_code_unpin_is_refused_before_the_code_is_read(tmp_path, capsys, monkeypatch, extra):
    """A join code is single use: none is redeemed for a write that would be refused."""
    monkeypatch.setattr(cli, "_read_code", lambda _args: pytest.fail("the code was read"))
    path = bridge_machine(tmp_path, REQUIRED)
    before = path.read_bytes()
    assert cli.main(["--config", str(path), "join", "aic-some-code", "--force", "--unpin", *extra]) == 1
    assert_refused(path, before, capsys)


@pytest.mark.parametrize("server", [None, {"tls": {"required": False}}], ids=["no-server", "required-false"])
def test_join_unpin_is_allowed_where_ws_is_served(tmp_path, server):
    path = bridge_machine(tmp_path, server)
    assert join_token(path, tmp_path, "--offline") == 0
    assert_plain(path, 9999)
