"""Tests for the pasta network plumbing (pure argv assembly).

  * ``wrap_argv``: the fixed pasta preamble (incl. ``-4``), then every forwarding
    direction stated: one ``-T`` per distinct forwarded port -- in first-seen
    order, with ``None`` entries and duplicates dropped -- or ``-T none`` when no
    port remains; ``-t`` likewise for published ports; ``-U none`` and ``-u none``.

(The IDE SSE port reader ``sse_port_from_env`` is claude-specific and lives in the
claude agent now; it is covered by ``test_claude``.)
"""

import pytest

from agentbox import net

GW = "10.0.2.2"
_PREAMBLE = [
    "pasta", "-4", "--config-net", "-f", "-q", "--no-map-gw", "--dns-forward", GW,
]
_UDP_OUT = ["-U", "none"]
_INBOUND = ["-t", "none", "-u", "none"]


def _operands(argv, flag):
    """The operand after each *flag* in *argv*."""
    return [argv[i + 1] for i, tok in enumerate(argv) if tok == flag]


# --- wrap_argv ----------------------------------------------------------------

def test_wrap_argv_no_ports_closes_tcp():
    # pasta's -T default is `auto` (every host-loopback port), so no ports must
    # be spelled out as -T none.
    argv = net.wrap_argv(["bwrap", "true"], gateway=GW)
    assert argv == _PREAMBLE + ["-T", "none", *_UDP_OUT, *_INBOUND, "--", "bwrap", "true"]


def test_wrap_argv_only_none_ports_closes_tcp():
    # An unset SSE port alone must not fall back to `auto`.
    argv = net.wrap_argv(["X"], gateway=GW, ports=[None, None])
    assert _operands(argv, "-T") == ["none"]


def test_wrap_argv_named_ports_never_emit_T_none():
    argv = net.wrap_argv(["X"], gateway=GW, ports=[4321, 5050])
    assert "none" not in _operands(argv, "-T")
    assert argv.count("-U") == 1


def test_wrap_argv_single_port():
    argv = net.wrap_argv(["bwrap", "true"], gateway=GW, ports=[4321])
    assert argv == _PREAMBLE + ["-T", "4321", *_UDP_OUT, *_INBOUND, "--", "bwrap", "true"]


def test_wrap_argv_one_T_per_distinct_port_in_order():
    argv = net.wrap_argv(["X"], gateway=GW, ports=[4321, 5050, 6060])
    assert argv == _PREAMBLE + [
        "-T", "4321", "-T", "5050", "-T", "6060", *_UDP_OUT, *_INBOUND, "--", "X",
    ]


def test_wrap_argv_dedupes_and_drops_none():
    # Duplicates collapse to a single -T; None entries (e.g. an unset SSE port
    # mixed with discovered MCP ports) are skipped; first-seen order is kept.
    argv = net.wrap_argv(["X"], gateway=GW, ports=[None, 4321, 5050, 4321, None])
    assert _operands(argv, "-T") == ["4321", "5050"]
    assert argv[-2:] == ["--", "X"]


def test_wrap_argv_no_publish_closes_inbound_tcp():
    # pasta's -t default is `auto`: every port a sandbox server listens on would be
    # bound on all host interfaces, so no published port must be -t none.
    assert _operands(net.wrap_argv(["X"], gateway=GW, ports=[4321]), "-t") == ["none"]


def test_wrap_argv_publish_binds_host_loopback_only():
    argv = net.wrap_argv(["X"], gateway=GW, publish=[8000, 9000, 8000])
    assert _operands(argv, "-t") == ["127.0.0.1/8000", "127.0.0.1/9000"]
    assert argv[-2:] == ["--", "X"]
    # Publishing does not open the other direction.
    assert _operands(argv, "-T") == ["none"]


@pytest.mark.parametrize("publish", [(), (8000,)])
def test_wrap_argv_closes_udp_both_ways(publish):
    # pasta's -u default is `auto`: every UDP port a sandbox process binds would be
    # bound on all host interfaces; publishing a TCP port must not open its UDP twin.
    argv = net.wrap_argv(["X"], gateway=GW, ports=[4321], publish=publish)
    assert _operands(argv, "-U") == ["none"]
    assert _operands(argv, "-u") == ["none"]
