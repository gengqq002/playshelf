#!/usr/bin/env python3
"""Run inside an isolated image with EMPTY temporary state/download volumes."""
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from server import Config, create_app


def main():
    config = Config.from_env()
    assert not config.ps5_addr, 'Release environment must not contain a PS5 address'
    for path in (config.data_dir, config.download_root):
        assert not list(Path(path).iterdir()), 'Cold-start check requires empty temporary volumes'
    app = create_app(config)
    try:
        assert app.settings()['ps5_addr'] == ''
        assert not app.db.items('jobs') and not app.db.items('catalog')
        assert not (Path(config.data_dir)/'fnos-auth').exists()
        assert len(app.token) >= 32
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'downloads').mkdir()
            second = create_app(Config(data_dir=root/'state', download_root=root/'downloads'))
            try:
                assert second.token != app.token, 'Fresh instances must have unique login keys'
                assert second.storage_id != app.storage_id
            finally:
                second.close()
                second.db.conn.close()
        print('Cold start passed: no configured console, no accounts, no jobs/catalog; unique instance keys')
    finally:
        app.close()
        app.db.conn.close()


if __name__ == '__main__':
    main()
