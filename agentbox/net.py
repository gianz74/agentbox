"""pasta network lifecycle.

``pasta`` is the parent of the sandbox: it creates the isolated network namespace
(an unprivileged userspace tap), provides outbound NAT and DNS forwarding, and
then spawns the ``bwrap`` sandbox inside that namespace. Running pasta as the
parent -- rather than starting the sandbox first and attaching pasta to its
namespace by pid -- avoids a namespace setup race entirely.

Network posture:

* ``--no-map-gw`` is mandatory. Without it pasta maps the gateway address back to
  the host, so the sandbox could reach every host-localhost service via
  ``http://<gateway>:<port>`` -- the exact isolation the wrapper exists to prevent.
  It closes the *gateway* path only; loopback port forwarding is a separate pasta
  mechanism (``-T``/``-U``/``-t``/``-u``), handled below.
* ``--dns-forward <gateway>`` makes pasta answer DNS on the gateway address and
  forward to the host's real resolver, which is what the synthesized
  ``/etc/resolv.conf`` points at. This works even when the host uses a loopback
  stub resolver (otherwise unreachable from inside the namespace).
* ``-4`` always: the sandbox network is IPv4-only. pasta's ``-T`` cannot bind a
  single family (it rejects a listen address), so without ``-4`` it listens on
  both ``127.0.0.1`` and ``::1`` for every forwarded port and splices each family
  to the host's same-family loopback. A host service bound to IPv4 only then
  has its ``::1`` connect *accepted* inside and reset once the host refuses --
  and clients that race both loopbacks for ``localhost`` (Bun, curl) take the
  accepted ``::1`` and never fall back. With ``-4`` that connect is refused, as
  on the host, and ``127.0.0.1`` wins. The cost: no IPv6 for the sandbox at all,
  so a ``[::1]`` URL fails inside however the host service binds -- which is why
  :data:`LOOPBACK_HOSTS` omits it.

Port forwarding: pasta's default for every forwarding flag is ``auto``, so each
direction is stated, and an empty one is spelled ``none``:

* ``-T`` (out, TCP): the namespace loopback to the host's loopback, one port per
  port the agent's launch hook names. ``auto`` would forward **every**
  host-loopback port.
* ``-U`` (out, UDP): never. Agents need no UDP to the host loopback (MCP and
  gateways are TCP).
* ``-t`` (in, TCP): a context's ``publish`` ports, bound on the host loopback only
  (``-t 127.0.0.1/<port>``). ``auto`` would bind each port a sandbox server listens
  on, on **every** host interface, so the LAN could reach it. pasta delivers such
  a connection to the namespace's own address, not its loopback: the server
  inside must listen on ``0.0.0.0``.
* ``-u`` (in, UDP): never. ``auto`` would bind every UDP port a sandbox process
  binds on every host interface.

Closing both UDP directions also stops pasta mirroring UDP for each forwarded TCP
port.

``--die-with-parent`` on the sandbox plus pasta's foreground mode (``-f``) make
pasta exit when the (ephemeral) sandbox does.
"""

from __future__ import annotations

import shutil
import subprocess

PASTA = "pasta"
_PASTA_PACKAGE = "passt"

#: Host names that reach a forwarded port from inside the sandbox. No ``::1``:
#: under ``-4`` nothing listens there, so forwarding a ``[::1]`` URL's port is moot.
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1"})


class NetworkError(Exception):
    """A user-facing networking error (missing ``pasta``, no route, etc.)."""


def ensure_pasta() -> None:
    """Raise :class:`NetworkError` naming the apt package if ``pasta`` is absent."""
    if shutil.which(PASTA) is None:
        raise NetworkError(
            f"{PASTA} not found on PATH -- install the {_PASTA_PACKAGE!s} package "
            f"(e.g. `sudo apt install {_PASTA_PACKAGE}`)"
        )


def gateway() -> str:
    """The default-route gateway address, discovered per launch.

    This is pasta's NAT/DNS-forward address and differs across machines, so it is
    never hardcoded. Raises :class:`NetworkError` if no outbound route exists.
    """
    try:
        out = subprocess.run(
            ["ip", "route", "get", "1.1.1.1"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        raise NetworkError(f"could not query the default route via `ip route`: {e}") from e

    tokens = out.split()
    if "via" in tokens:
        return tokens[tokens.index("via") + 1]
    raise NetworkError(
        "no default gateway found (need an outbound route for the sandbox network)"
    )


def wrap_argv(
    inner_argv: list[str], *, gateway: str, ports=(), publish=()
) -> list[str]:
    """Wrap *inner_argv* (the sandbox command) so ``pasta`` is its parent.

    Builds ``pasta -4 --config-net -f -q --no-map-gw --dns-forward <gateway>
    -T ... -U none -t ... -u none -- <inner_argv...>``: pasta sets up the isolated
    netns, then runs the sandbox inside it. Each forwarding direction goes through
    :func:`_forwards`. *ports* are the host-loopback TCP ports forwarded out (those
    the agent's launch hook names; ``None`` entries dropped); *publish* are the TCP
    ports forwarded in, bound on the host's loopback only (``127.0.0.1/<port>``).
    UDP is closed both ways.
    """
    argv = [
        PASTA,
        "-4",
        "--config-net",
        "-f",
        "-q",
        "--no-map-gw",
        "--dns-forward",
        gateway,
    ]
    # Every direction is stated: pasta's default for each of them is ``auto``.
    for flag, operands in (
        ("-T", (str(p) for p in ports if p is not None)),  # out to host loopback, TCP
        ("-U", ()),  # out, UDP: never
        ("-t", (f"127.0.0.1/{p}" for p in publish)),  # in from host loopback, TCP
        ("-u", ()),  # in, UDP: never
    ):
        argv += _forwards(flag, operands)
    argv += ["--", *inner_argv]
    return argv


def _forwards(flag: str, operands) -> list[str]:
    """``flag operand`` per distinct operand, in first-seen order; ``flag none`` if none.

    pasta's default for every forwarding flag is ``auto``, so an empty list must be
    spelled out as ``none``.
    """
    distinct = dict.fromkeys(operands)
    if not distinct:
        return [flag, "none"]
    return [tok for op in distinct for tok in (flag, op)]
