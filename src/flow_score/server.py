"""Local MCP stdio transport for the Flow Score operation registry."""

from importlib import import_module
from importlib.util import find_spec
import sys
from typing import Any

from mcp.server.fastmcp import FastMCP

from .basalt import release_basalt
from .e2b import release_e2b
from .core import OPERATIONS, execute


def _tool(command, operation):
    def invoke(request):
        return execute(command, request)

    invoke.__annotations__ = {"request": operation.request, "return": dict[str, Any]}
    return invoke


def create_server() -> FastMCP:
    server = FastMCP(
        "Flow Score", log_level="WARNING",
        instructions=(
            "Local rap writing, analysis and preview tools. Pass a request object with the same "
            "fields as the Flow Score CLI JSON. Use gen3_new for new songs or gen3_import for "
            "existing JSON. Continue with project_path and the chosen eligible revision_sha256. "
            "Use gen3_history to recover candidates and gen3_inspect for local views. "
            "Legacy Score and Gen 2 calls remain available. "
            "Candidates distinguish hard constraints, preferences, and unavailable evidence. "
            "Audio paths resolve on this host."
        ),
    )
    for command, operation in OPERATIONS.items():
        server.add_tool(_tool(command, operation), name=f"flow_score_{command.replace('-', '_')}",
                        description=operation.description, structured_output=True)
    return server


def main() -> None:
    if sys.platform == "win32":
        # Load native dependencies before the stdio reader threads. A cold
        # scipy.linalg BLAS import during an analyze request hangs on Windows.
        for module in ("numpy", "scipy.signal", "soundfile", "freestyle_prosody.pipeline"):
            import_module(module)
        if find_spec("librosa") is not None:
            getattr(import_module("librosa"), "pyin")
    try:
        create_server().run(transport="stdio")
    finally:
        release_e2b()
        release_basalt()


if __name__ == "__main__":
    main()
