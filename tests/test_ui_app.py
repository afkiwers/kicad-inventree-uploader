"""Tests for the plugin entry module's helpers (log redaction, command line)."""

from __future__ import annotations

import logging

from inventree_bom.ui.app import RedactFilter, parse_args


def record(msg, *args):
    """A LogRecord as the logging module would build it."""
    return logging.LogRecord("inventree_bom", logging.INFO, __file__, 1, msg, args, None)


def test_redact_filter_hides_tokens_and_headers():
    f = RedactFilter()
    secret = "inv-1234567890abcdef1234567890abcdef"
    for msg in (
        f"headers {{'Authorization': 'Token {secret}'}}",
        f"Authorization: Token {secret}",
        f"sent token {secret} to the server",
    ):
        rec = record(msg)
        assert f.filter(rec)
        assert secret not in rec.getMessage()
    rec = record("plain %s", "message")
    f.filter(rec)
    assert rec.getMessage() == "plain message"


def test_parse_args_ignores_unknown_arguments():
    args = parse_args(["--parts-json", "p.json", "--board-name", "b", "--unknown-from-kicad"])
    assert args.parts_json == "p.json" and args.board_name == "b"
    assert parse_args([]).parts_json is None
