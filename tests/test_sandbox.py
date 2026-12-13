from agentbox.sandbox import Bind, Identity, SandboxSpec, build_argv


def _argv(tmp_path, binds):
    ident = Identity(user="u", home="/home/u", uid=1000, gid=1000)
    return build_argv(SandboxSpec(identity=ident, argv=("true",), binds=binds),
                      etc_dir=tmp_path)


def test_dev_bind_keeps_device_access(tmp_path):
    argv = _argv(tmp_path, (Bind("/dev/kvm", "/dev/kvm", mode="dev", optional=True),))
    i = argv.index("--dev-bind-try")
    assert argv[i + 1:i + 3] == ["/dev/kvm", "/dev/kvm"]
