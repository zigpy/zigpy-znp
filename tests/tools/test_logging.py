import io
import logging
import re
import socket
from types import SimpleNamespace

import pytest

from zigpy_znp.logger import _TRACE
from zigpy_znp.tools.common import (
    ClosableFileType,
    UnclosableFile,
    _configure_cli_logging,
    setup_parser,
)


@pytest.mark.parametrize(
    "verbosity,level", [(0, logging.INFO), (1, logging.DEBUG), (2, _TRACE)]
)
def test_logging_level_parser(verbosity, level, mocker):
    mock_levels = {}

    logging_getLevelName = logging.getLevelName

    def getLevelName(level):
        if level in mock_levels:
            return mock_levels[level]

        return logging_getLevelName(level)

    mocker.patch("logging.getLevelName", getLevelName)
    mocker.patch("logging.addLevelName", mock_levels.__setitem__)

    parser = setup_parser("Test parser")
    parser.parse_args(["/dev/null"] + ["-v"] * verbosity)

    assert logging.getLogger().level == level


def test_cli_logging_format_and_handler_reuse(mocker, capsys, monkeypatch):
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    logger = logging.Logger("zigpy_znp_test", level=logging.INFO)
    mocker.patch("zigpy_znp.tools.common.logging.getLogger", return_value=logger)

    _configure_cli_logging()
    handler = logger.handlers[0]
    handler.setLevel(logging.WARNING)
    _configure_cli_logging()
    logger.info("test message")

    assert logger.handlers == [handler]
    output = capsys.readouterr().err
    assert re.fullmatch(
        rf"\d{{4}}-\d{{2}}-\d{{2}} \d{{2}}:\d{{2}}:\d{{2}}\.\d{{3}} "
        rf"{re.escape(socket.gethostname())} zigpy_znp_test INFO test message\n",
        output,
    )


def test_cli_logging_colors_trace_level(mocker, monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    stream = io.StringIO()
    stream.isatty = lambda: True
    logger = logging.Logger("zigpy_znp_test", level=_TRACE)
    logger.addHandler(logging.StreamHandler(stream))
    mocker.patch("zigpy_znp.tools.common.logging.getLogger", return_value=logger)
    mocker.patch("zigpy_znp.tools.common.sys", SimpleNamespace(stderr=stream))

    _configure_cli_logging()
    record = logging.LogRecord("zigpy_znp_test", _TRACE, __file__, 1, "trace", (), None)
    record.levelname = "TRACE"
    logger.handle(record)

    assert "TRACE" in stream.getvalue()
    assert "\x1b[" in stream.getvalue()


def test_command_close_stdout(tmpdir):
    parser = setup_parser("Test parser")
    parser.add_argument(
        "--input",
        "-i",
        type=ClosableFileType("rb"),
        help="Input .bin file",
        default="-",
    )

    parser.add_argument(
        "--output",
        "-o",
        type=ClosableFileType("w"),
        help="Output .txt file",
        default="-",
    )

    parser.add_argument(
        "--other",
        "-t",
        type=ClosableFileType("w"),
        help="Other .txt file",
        required=True,
    )

    args = parser.parse_args(["/dev/null", "-t", str(tmpdir / "test.txt")])

    assert isinstance(args.input, UnclosableFile)
    assert isinstance(args.output, UnclosableFile)
    assert isinstance(args.other, io.TextIOWrapper)

    with args.input as _:
        pass

    with args.output as _:
        pass

    with args.other as _:
        pass

    # pytest patches sys.input on some platforms it seems
    if hasattr(args.input, "closed"):
        assert not args.input.closed

    assert not args.output.closed
    assert args.other.closed
