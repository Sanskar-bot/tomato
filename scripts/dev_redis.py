"""Local-only Redis stand-in (fakeredis over TCP) for machines without Redis. Production uses real Redis."""
import sys
from fakeredis import TcpFakeServer

port = int(sys.argv[1]) if len(sys.argv) > 1 else 6390
server = TcpFakeServer(("127.0.0.1", port), server_type="redis")
print(f"fake redis on {port}", flush=True)
server.serve_forever()
