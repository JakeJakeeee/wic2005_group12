"""Protect the client's named tenant roles and exercise the C4 management boundary."""
from copy import deepcopy


def check_roles(intent):
    """YANG counts roles. C4 also binds each required name to its correct role."""
    tenants = intent["tenant"]
    roles = {t["name"]: t["role"] for t in tenants}
    required = {"startup": "tenant", "research": "tenant", "building-systems": "building"}
    if len(roles) != len(tenants) or any(roles.get(k) != v for k, v in required.items()):
        raise ValueError("Required tenant roles changed or missing")


def reject_role_swap(intent):
    from C4 import pipeline
    candidate = deepcopy(intent)
    by_name = {t["name"]: t for t in candidate["tenant"]}
    # Role counts and policy names stay the same. Never save the invalid candidate.
    by_name["startup"]["role"] = "building"
    by_name["building-systems"]["role"] = "tenant"
    try:
        pipeline.check_policies(candidate)
    except pipeline.Rejected as exc:
        if "Required tenant roles" not in str(exc):
            raise
        print("[PASS] C4 rejected the role swap before Set")
    else:
        raise AssertionError("Role swap accepted")


def demonstrate(client, render):
    """Bracket a certificate-free Get with authenticated requests to the same lab."""
    import grpc
    from pygnmi.spec.v080 import gnmi_pb2_grpc as rpc
    from C4 import pipeline
    from C4.gnmi_server import path

    intent, topology = pipeline.check()
    desired = render(intent, topology)
    pipeline.verify(client, desired)
    reject_role_swap(intent)
    pb = client.pb
    request = pb.GetRequest(path=[path(pb, "")], encoding=pb.JSON_IETF)
    # Trust the same server CA, omit only the client certificate and private key.
    creds = grpc.ssl_channel_credentials(root_certificates=client.ca)
    with grpc.secure_channel(client.address, creds) as channel:
        try:
            rpc.gNMIStub(channel).Get(request, timeout=5)
        except grpc.RpcError as exc:
            if exc.code() not in (grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.UNAUTHENTICATED):
                raise
            print("[C6] Certificate-free Get failed", exc.code().name)
        else:
            raise AssertionError("Certificate-free Get succeeded")
    if client.get() != desired:
        raise AssertionError("Authenticated readback differs after the negative test")
    print("[PASS] Authenticated Get succeeded before and after. Configuration unchanged.")


if __name__ == "__main__":
    from C2.validate import INTENT_FILE, load_yaml
    reject_role_swap(load_yaml(INTENT_FILE))
