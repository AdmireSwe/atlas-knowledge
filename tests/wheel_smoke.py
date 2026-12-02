"""Start the installed wheel and exercise its public endpoint over HTTP."""

import json
import socket
import subprocess
import sys
from urllib.request import urlopen


def main() -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        # Hand off an already-listening socket so concurrent checks cannot race for a port.
        args = [sys.executable, "-I", "-m", "uvicorn", "atlas_knowledge.api:app"]
        server = subprocess.Popen(
            [*args, "--fd", str(listener.fileno())], pass_fds=(listener.fileno(),)
        )
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/v1/health", timeout=10) as response:
                assert response.status == 200 and json.load(response) == {"status": "ok"}
            print("Installed wheel served the versioned health endpoint.")
        finally:
            server.terminate()
            server.wait(timeout=10)


if __name__ == "__main__":
    main()
