FROM firdaussahran/netlab-mininet:1.0

USER root
# Keep the course interpreter and its Mininet bindings. Some course builds omit pip.
RUN set -eu; \
    if ! python3 -m pip --version >/dev/null 2>&1; then \
        apt-get update; \
        DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3-pip; \
        rm -rf /var/lib/apt/lists/*; \
    fi

COPY requirements.txt /tmp/teras-requirements.txt
RUN python3 -m pip install --no-cache-dir --target=/opt/teras-python \
        -r /tmp/teras-requirements.txt
ENV PYTHONPATH="/opt/teras-python:${PYTHONPATH}"

# Fail the build here if the Python bindings used by C4 are incompatible.
RUN python3 -B -c "import grpc, yaml; from mininet.net import Mininet; from pygnmi.spec.v080 import gnmi_pb2, gnmi_pb2_grpc; print('gRPC', grpc.__version__, 'gNMI 0.8.0 ready')"

# Install system tools at build time. The running lab has an internal network.
COPY install-tools.sh /tmp/teras-install-tools.sh
RUN bash /tmp/teras-install-tools.sh
