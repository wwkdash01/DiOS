"""Closed schemas shared by isolated and public control transports."""

from .common import ID, tool

VERSION = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
TARGET = {"agent_id": ID}
TOOLS = [
    tool("dios_list_agent_targets", "List explicitly delegated target Agent IDs.", {}),
    tool(
        "dios_get_agent_target",
        "Read approved configuration, version and observed service health.",
        TARGET,
    ),
    tool(
        "dios_configure_agent",
        "Apply only the displayed approved profile to an inactive target. Does not start it.",
        dict(**TARGET, expected_version=VERSION, profile_digest=VERSION),
        read=False,
    ),
    tool(
        "dios_cancel_task",
        "Request cancellation of a background Task at its observed version. Only state cancelled confirms cancellation.",
        {"run_id": ID, "expected_version": {"type": "integer", "minimum": 0}},
        read=False,
    ),
]
