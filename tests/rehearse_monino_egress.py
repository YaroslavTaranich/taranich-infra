"""Offline only. Run as a standalone process on a Mac with both Git repositories."""
import json
import sys
import shutil
import secrets
import tempfile
from pathlib import Path
from types import SimpleNamespace

import review_monino_parallel as review
import monino_delivery as delivery
import monino_egress as eg

mc = delivery.mc


def endpoint(edge):
    nid, cid = secrets.token_hex(32), secrets.token_hex(32)
    name = eg.PROJECT + "-user-1"
    network = dict(Id=nid, Name=eg.NETWORK, Driver="bridge", Internal=False,
                   Labels={"taranich.purpose": eg.NETWORK}, Containers={cid: dict(Name=name)})
    user = dict(Id=cid, Name="/"+name, State=dict(Running=True),
                Config=dict(Labels={"com.docker.compose.project": eg.PROJECT,
                                    "com.docker.compose.service": "user"}, Env=[]),
                HostConfig=dict(PortBindings={}, PublishAllPorts=False), Mounts=[],
                NetworkSettings=dict(Ports={}, Networks={
                    eg.NETWORK: dict(NetworkID=nid),
                    "edge-monino": dict(NetworkID=edge, Aliases=["user", "monino-user"])}))
    return network, user


def rehearse(source):
    mc.package(source, mc.EGRESS_COMMIT)
    review.controller(mc.EGRESS_COMMIT, review.git(review.PRODUCT, "rev-parse", "HEAD").decode().strip(), mc.PINS[mc.EGRESS_COMMIT])
    mc.probe(source)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve() / "var/lib/taranich"
        root.mkdir(mode=0o700, parents=True)
        versions = root / "versions"
        versions.mkdir(mode=0o700)
        (root / "generations").mkdir(mode=0o700)
        delivery.export(versions / mc.PARALLEL_COMMIT)
        base = mc.monino_home(root) / eg.PROJECT
        base.mkdir(mode=0o700, parents=True)
        (base / "runtime.env").write_text("SYNTHETIC=1\n")
        (base / "runtime.env").chmod(0o600)
        (base / "lock").touch(mode=0o600)
        sys.path.insert(0, str(source))
        import bundle
        import release as r
        bundle.PARALLEL_BASE = base
        r.platform = lambda: "linux/amd64"
        r.run = lambda *a, **kw: sys.exit("Unexpected external command")
        key, ref = r.RESTORE_RELEASE, r.RESTORE_INFRA
        files = base / "releases" / key
        review.release(files)
        profiles = review.ROOT / "projects" / r.PROJECT
        overlay = base / "infra" / ref / "compose.infra.yaml"
        overlay.parent.mkdir(parents=True)
        shutil.copyfile(profiles / overlay.name, overlay)
        body = (profiles / eg.PROFILE).read_bytes()
        edge = secrets.token_hex(32)
        network, user = endpoint(edge)
        resources = {"edge-monino": edge, eg.PROJECT + "_app-network": secrets.token_hex(32),
                     eg.PROJECT + "_pgdata": "fixture", eg.PROJECT + "_static-data": "fixture"}
        def host():
            return r.Host(mode="infra", instance="parallel")
        target = SimpleNamespace(key=key, infra=ref, resources=lambda: resources, folder=files)
        host().commit(target, None, r.RESTORED_SCHEMA)
        original = host().state()
        inode = (base / "current").lstat().st_ino
        def refuse(inspect):
            try:
                with eg.stage_registered(root, source, body, inspect):
                    pass
            except ValueError:
                pass
            else:
                raise AssertionError("unsafe transition accepted")
            assert not (base / eg.PROFILE).exists() and not (base / "user-egress.id").exists()
            assert (base / "current").lstat().st_ino == inode

        # Recheck after publishing both files, while still holding the locks.
        observations = iter([(network, user), endpoint(edge)])
        refuse(lambda: next(observations))
        refuse(lambda: endpoint(secrets.token_hex(32)))
        (base / "runtime.env").write_text("SYNTHETIC=2\n")
        refuse(lambda: (network, user))
        (base / "runtime.env").write_text("SYNTHETIC=1\n")
        journal = root / "controller.jsonl"
        journal.touch(mode=0o600)
        def observe():
            return network, user
        def probe(path, candidate, nid):
            assert path.resolve() == versions / mc.EGRESS_COMMIT
            assert candidate == base and host().egress_id == nid and host().state() == original
        def fail_after_selection(path, candidate, nid):
            probe(path, candidate, nid)
            if path.is_symlink():
                raise RuntimeError("simulated post-selection failure")
        try:
            eg.activate_registered(root, body, observe, fail_after_selection)
        except RuntimeError as err:
            assert "simulated" in str(err)
        else:
            raise AssertionError("failed probe accepted")
        assert mc.selected(root) == (None, None)
        assert not (base / eg.PROFILE).exists() and not (base / "user-egress.id").exists()
        assert host().state() == original and (base / "current").lstat().st_ino == inode
        eg.activate_registered(root, body, observe, probe)
        assert mc.selected(root) == (mc.EGRESS_COMMIT, None)
        assert [json.loads(row)["phase"] for row in journal.read_text().splitlines()] == [
            "prepared", "failed", "prepared", "selected"]
        try:
            eg.activate_registered(root, body, observe, probe)
        except ValueError as err:
            assert "already selected" in str(err)
        else:
            raise AssertionError("unexpected second selection")
        print("First selection, post-probe failure cleanup, journal and repeat refusal OK")
        # Reset only the temporary fixture for the original staging tests.
        (root / "controller").unlink()
        for selected in (False, True):
            if selected:
                mc.activate(root, mc.PARALLEL_COMMIT, None)
            before = mc.selected(root)
            for _ in range(2):
                with eg.stage_registered(root, source, body, lambda: (network, user)) as (installed, path, nid):
                    mc.package(installed, mc.EGRESS_COMMIT)
                    active = host()
                    assert path == base and active.egress_id == nid and active.state() == original
                    r.check_egress(network, nid)
                    r.Release.connections(SimpleNamespace(host=active), "user", user, resources)
                    assert r.infra_ref(bundle.verify(files, key), key, overlay) == ref
                    other = host()
                    try:
                        other.lock()
                    except BlockingIOError:
                        pass
                    else:
                        raise AssertionError("lock bypass")
                    finally:
                        other.fd.close()
                assert mc.selected(root) == before and (base / "current").lstat().st_ino == inode
                assert host().state() == original and not (base / "pending.json").exists()
        print("Registered parallel, both controller states, idempotence, locks and topology OK")


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Assertions required")
    rehearse(Path(sys.argv[1]).resolve())
