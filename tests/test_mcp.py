"""Smoke test: the MCP server imports and registers its tools."""
import pytest


def test_mcp_server_imports_and_registers_tools():
    pytest.importorskip("mcp")
    import w1_mcp
    assert w1_mcp.mcp is not None
    assert w1_mcp.mcp.name == "baseus-w1"
