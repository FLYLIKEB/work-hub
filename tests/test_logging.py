import logging
from pathlib import Path

from hub.logging import ROOT_LOGGER, setup_logging


def test_reconfigure_closes_hub_log_and_only_detaches_external_handler(tmp_path: Path) -> None:
    logger = logging.getLogger(ROOT_LOGGER)
    setup_logging(tmp_path / "logs")
    managed = next(handler for handler in logger.handlers if isinstance(handler, logging.FileHandler))
    external = logging.FileHandler(tmp_path / "external.log")
    try:
        logger.addHandler(external)
        setup_logging(None)
        assert managed.stream is None
        assert external not in logger.handlers
        assert external.stream is not None and not external.stream.closed
    finally:
        logger.removeHandler(external)
        external.close()
        managed.close()
