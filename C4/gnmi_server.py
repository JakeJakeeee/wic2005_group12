"""Small gNMI target and client for the single C4 lab network."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time

from C4.network import unsupported_bonds
from C4.pipeline import differences, digest


class Target:
    """Serialize Get and Set and keep the previous live values until VERIFY passes."""

    def __init__(self, network, desired):
        self.network = network
        self.desired = desired
        self.lock = threading.RLock()
        self.blocked = False

    def verify(self, expected):
        actual = self.network.read()
        changed = differences(actual, expected)
        if changed:
            mismatch = {key: (actual[key], value) for key, value in changed.items()}
            raise RuntimeError(f"Configuration readback mismatch (actual, expected) {mismatch}")
        # Matching settings alone cannot tell us whether tenants can reach the right services.
        self.network.verify(actual)
        if differences(self.network.read(), expected):
            raise RuntimeError("Configuration changed during verification")

    def apply(self, updates, reviewed, active):
        # Keep other gNMI requests from seeing a half-finished deployment.
        with self.lock:
            if self.blocked:
                raise RuntimeError("Writes blocked after unverified recovery")
            target = self.desired()  # repeat current C1/C2 validation on the server
            # Rollback restores what was running just before Set, including any existing drift.
            previous = self.network.read()
            # Check every bond before the first write, even for direct Set requests.
            blocked = unsupported_bonds(previous) + unsupported_bonds(target)
            if blocked:
                raise ValueError(f"Unsupported bond mode on {', '.join(blocked)}. No changes made.")
            # Reject approval if either the live settings or the desired settings changed during review.
            if reviewed != digest([previous, target]):
                raise ValueError("Stale plan. Review again.")
            changes = differences(previous, target)
            if not changes or digest(updates) != digest(changes):
                raise ValueError("Expected the exact non-empty approved changes")
            attempted = []
            try:
                # Execute only server-generated values, never commands sent by the client.
                for path, value in changes.items():
                    if not active():
                        raise RuntimeError("Client cancelled")
                    # Record the path first because a command can fail halfway through a change.
                    attempted.append(path)
                    self.network.write(path, value)
                self.verify(target)
                if not active() or self.desired() != target:
                    raise RuntimeError("Request cancelled or intent changed during Set")
            except Exception as error:
                if not attempted:
                    raise
                errors = []
                # Undo the most recent change first, then work back to the first one.
                for path in reversed(attempted):
                    try:
                        self.network.write(path, previous[path])
                    except Exception as exc:
                        errors.append(f"{path} {exc}")
                try:
                    # Check the saved state here. The desired state may be the change that just failed.
                    self.verify(previous)
                except Exception as exc:
                    errors.append(str(exc))
                if errors:
                    self.blocked = True
                    raise RuntimeError(f"{error}. Rollback unverified, writes blocked. {errors}") from error
                # Report success only after checking the restored network.
                print(f"[ROLLBACK] {error}")
                for path in reversed(attempted):
                    saved = previous[path]
                    if path.endswith("/bond"):
                        detail = f"mode {saved['mode']}"
                    elif path.endswith("/priority"):
                        detail = ", ".join(saved) or "off"
                    else:
                        detail = "previous settings"
                    print(f"[ROLLBACK] Restored {path} to {detail}")
                print("[ROLLBACK] Previous settings restored and verified.")
                raise RuntimeError(f"{error}. Previous settings restored and verified.") from error


def certificates(directory):
    """One short-lived CA and separate client and server identities per run."""
    def openssl(*args):
        result = subprocess.run(["openssl", *args], cwd=directory, capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(result.stderr.strip())

    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=C4-lab", "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
            "-keyout", "ca.key", "-out", "ca.crt")
    for role in ("server", "client"):
        openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={role}",
                "-keyout", role+".key", "-out", role+".csr")
        extensions = f"extendedKeyUsage={role}Auth\n"
        if role == "server":
            extensions += "subjectAltName=IP:127.0.0.1\n"
        (directory / "cert.ext").write_text(extensions, encoding="ascii")
        openssl("x509", "-req", "-days", "1", "-in", role+".csr", "-CA", "ca.crt",
                "-CAkey", "ca.key", "-CAcreateserial", "-extfile", "cert.ext", "-out", role+".crt")


def path(pb, name):
    return pb.Path(elem=[pb.PathElem(name=part) for part in ("teras/config/" + name).rstrip("/").split("/")])


def updates(pb, values):
    return [pb.Update(path=path(pb, name), val=pb.TypedValue(json_ietf_val=json.dumps(value).encode()))
            for name, value in values.items()]


def decode(pb, items):
    values = {}
    for item in items:
        name = "/".join(e.name for e in item.path.elem[2:])
        if (not name or item.path != path(pb, name) or name in values or item.duplicates
                or item.HasField("value") or item.val.WhichOneof("value") != "json_ietf_val"):
            raise ValueError("Invalid path, duplicate or encoding")
        values[name] = json.loads(item.val.json_ietf_val)
    return values


class Service:
    def __init__(self, target, pb, grpc):
        self.target, self.pb, self.grpc = target, pb, grpc

    def Capabilities(self, request, context):
        return self.pb.CapabilityResponse(gNMI_version="0.8.0", supported_encodings=[self.pb.JSON_IETF])

    def Subscribe(self, request_iterator, context):
        context.abort(self.grpc.StatusCode.UNIMPLEMENTED, "C4 supports Get and Set")

    def Get(self, request, context):
        pb = self.pb
        if (request.prefix.ByteSize() or request.extension or request.use_models
                or request.encoding != pb.JSON_IETF or len(request.path) != 1
                or request.path[0] != path(pb, "")):
            context.abort(self.grpc.StatusCode.INVALID_ARGUMENT, "Unsupported Get")
        try:
            with self.target.lock:
                config = self.target.network.read()
                # PLAN only needs the settings. VERIFY also requests traffic tests.
                if dict(context.invocation_metadata()).get("c4-verify") == "yes":
                    expected = self.target.desired()
                    if differences(config, expected):
                        raise RuntimeError("VERIFY failed. Run plan for differences.")
                    self.target.verify(expected)
                note = pb.Notification(timestamp=time.time_ns(), update=updates(pb, config))
                return pb.GetResponse(notification=[note])
        except Exception as exc:
            context.abort(self.grpc.StatusCode.FAILED_PRECONDITION, str(exc))

    def Set(self, request, context):
        try:
            if request.prefix.ByteSize() or request.extension or request.delete or request.replace:
                raise ValueError("Only complete C4 update transactions are accepted")
            # Translate the gNMI request into the settings that the server will check against the plan.
            values = decode(self.pb, request.update)
            reviewed = dict(context.invocation_metadata()).get("c4-plan")
            self.target.apply(values, reviewed, context.is_active)
            results = [self.pb.UpdateResult(path=item.path, op=self.pb.UpdateResult.UPDATE)
                       for item in request.update]
            return self.pb.SetResponse(timestamp=time.time_ns(), response=results)
        except ValueError as exc:
            context.abort(self.grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        except Exception as exc:
            context.abort(self.grpc.StatusCode.ABORTED, str(exc))


class Client:
    def __init__(self, stub, pb, address=None, ca=None):
        self.stub, self.pb = stub, pb
        self.address, self.ca = address, ca  # public trust anchor for C6 negative control

    def get(self, health=False):
        pb = self.pb
        request = pb.GetRequest(path=[path(pb, "")], encoding=pb.JSON_IETF)
        metadata = (("c4-verify", "yes"),) if health else ()
        response = self.stub.Get(request, metadata=metadata, timeout=180)
        if len(response.notification) != 1:
            raise RuntimeError("Missing or incomplete Get response")
        return decode(pb, response.notification[0].update)

    # Send all approved changes together so the server can undo them as a group.
    def set(self, values, reviewed):
        request = self.pb.SetRequest(update=updates(self.pb, values))
        result = self.stub.Set(request, metadata=(("c4-plan", reviewed),), timeout=240)
        if (len(result.response) != len(values) or any(
                item.op != self.pb.UpdateResult.UPDATE or item.path != sent.path
                for item, sent in zip(result.response, request.update))):
            raise RuntimeError("Unconfirmed Set result. Read live configuration again.")


@contextmanager
def connect(target, port=9339):
    """Real TLS connection on loopback. No server socket exposed to other containers."""
    import grpc
    from pygnmi.spec.v080 import gnmi_pb2 as pb, gnmi_pb2_grpc as rpc

    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=2) as workers:
        directory = Path(tmp)
        certificates(directory)
        read = lambda name: (directory / name).read_bytes()
        server = grpc.server(workers, options=(("grpc.so_reuseport", 0),))
        rpc.add_gNMIServicer_to_server(Service(target, pb, grpc), server)
        # Both sides use certificates so the server and client can check each other's identity.
        creds = grpc.ssl_server_credentials([(read("server.key"), read("server.crt"))],
                                            read("ca.crt"), require_client_auth=True)
        bound = server.add_secure_port(f"127.0.0.1:{port}", creds)
        if not bound:
            raise RuntimeError("Cannot bind gNMI")
        server.start()
        try:
            identity = grpc.ssl_channel_credentials(read("ca.crt"), read("client.key"), read("client.crt"))
            with grpc.secure_channel(f"127.0.0.1:{bound}", identity) as channel:
                stub = rpc.gNMIStub(channel)
                stub.Capabilities(pb.CapabilityRequest(), timeout=10)
                yield Client(stub, pb, f"127.0.0.1:{bound}", read("ca.crt"))
        finally:
            server.stop(5).wait()
