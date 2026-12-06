from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from app.wait_schema import EXPECTED_REVISION


def test_workers_wait_for_alembic_head():
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "app/migrations"))
    assert ScriptDirectory.from_config(cfg).get_heads() == [EXPECTED_REVISION]
