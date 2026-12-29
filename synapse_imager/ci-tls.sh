#!/usr/bin/env bash
set -euo pipefail

# Trust setup runs before setup-python can download a toolchain.
for interpreter in python python3; do
    if "$interpreter" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
        exec "$interpreter" synapse_imager/payload/tls_policy.py "$@"
    fi
done
echo "TLS setup requires Python 3.9+ on the runner" >&2
exit 1
