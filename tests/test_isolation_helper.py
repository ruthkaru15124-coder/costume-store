import os
import shutil
import time
import secrets
from sqlalchemy import create_engine

import config
from app import app
from models import db

PROD_DB_NORMALIZED = os.path.normpath(config.DEFAULT_SQLITE_DB).lower()

_app_original_state = {}


def assert_not_production_db(target_app=None):
    """
    Asserts that the active database is NOT the production database.
    Raises RuntimeError immediately if pointing to the production database file.
    """
    current_app = target_app or app
    uri = current_app.config.get('SQLALCHEMY_DATABASE_URI', '')
    if not uri.startswith('sqlite:///'):
        return  # In-memory or non-sqlite mock

    db_path = uri.replace('sqlite:///', '')
    if db_path == ':memory:' or not db_path:
        return

    norm_path = os.path.normpath(os.path.abspath(db_path)).lower()
    if norm_path == PROD_DB_NORMALIZED:
        raise RuntimeError(
            f"CRITICAL SAFETY VIOLATION: Automated test is connected to the PRODUCTION database: {db_path}. "
            "Execution aborted immediately to protect production data."
        )


def setup_isolated_test_db(target_app=None):
    """
    Creates an isolated copy of the catalogue SQLite database in the instance directory
    and binds the Flask app and db engine to it.
    Saves original application state for clean restoration on teardown.
    Returns the absolute path to the temporary database file.
    """
    current_app = target_app or app

    # Preserve original configuration and engine if not already tracked
    if current_app not in _app_original_state:
        orig_uri = current_app.config.get('SQLALCHEMY_DATABASE_URI')
        orig_eng = None
        if hasattr(db, '_app_engines') and current_app in db._app_engines:
            orig_eng = db._app_engines[current_app].get(None)
        _app_original_state[current_app] = (orig_uri, orig_eng)

    current_app.config['TESTING'] = True
    current_app.config['WTF_CSRF_ENABLED'] = False
    current_app.config['OTP_SECRET_KEY'] = 'test-otp-secret-key-for-test-isolation-12345'

    os.makedirs(config.INSTANCE_DIR, exist_ok=True)
    temp_filename = f"temp_test_costume_{secrets.token_hex(8)}.db"
    temp_path = os.path.abspath(os.path.join(config.INSTANCE_DIR, temp_filename))

    # Copy baseline catalogue to temporary database if exists
    if os.path.exists(config.DEFAULT_SQLITE_DB):
        shutil.copy2(config.DEFAULT_SQLITE_DB, temp_path)

    temp_path_fwd = temp_path.replace('\\', '/')
    test_uri = f"sqlite:///{temp_path_fwd}"
    current_app.config['SQLALCHEMY_DATABASE_URI'] = test_uri

    # Bind new SQLite engine to Flask-SQLAlchemy
    engine = create_engine(test_uri)
    with current_app.app_context():
        if hasattr(db, '_app_engines') and current_app in db._app_engines:
            db._app_engines[current_app][None] = engine
        elif hasattr(db, 'engine'):
            pass

        if not os.path.exists(config.DEFAULT_SQLITE_DB):
            db.create_all()

    assert_not_production_db(current_app)
    return temp_path


def teardown_isolated_test_db(temp_path, target_app=None):
    """
    Cleans up the temporary test database, disposes engine, and restores original configuration.
    Ensures sequential test modules cannot reuse stale database references.
    """
    current_app = target_app or app
    try:
        with current_app.app_context():
            db.session.remove()
            if hasattr(db, '_app_engines') and current_app in db._app_engines:
                eng = db._app_engines[current_app].get(None)
                if eng:
                    eng.dispose()

                # Restore original engine and URI to prevent stale references
                if current_app in _app_original_state:
                    orig_uri, orig_eng = _app_original_state[current_app]
                    if orig_eng is not None:
                        db._app_engines[current_app][None] = orig_eng
                    if orig_uri is not None:
                        current_app.config['SQLALCHEMY_DATABASE_URI'] = orig_uri
    except Exception:
        pass

    if temp_path and os.path.exists(temp_path):
        for _ in range(5):
            try:
                os.remove(temp_path)
                break
            except Exception:
                time.sleep(0.05)
