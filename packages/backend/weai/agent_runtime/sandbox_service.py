"""Small, isolated execution service CLI entrypoint for the restricted sandbox container."""

from __future__ import annotations

import os
import sys

if __name__ == '__main__':
    import uvicorn

    if sys.platform != 'linux' or os.geteuid() != 0 or not os.statvfs('/').f_flag & os.ST_RDONLY:
        raise SystemExit('Start the sandbox in its read-only Linux container')
    from .sandbox_process import child_filter
    from .sandbox_server.app import app

    child_filter()
    uvicorn.run(
        app,
        host=os.getenv('AGENT_RUNTIME_SANDBOX_HOST', '127.0.0.1'),
        port=int(os.getenv('AGENT_RUNTIME_SANDBOX_PORT', '8765')),
    )
