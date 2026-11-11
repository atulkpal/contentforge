"""Smoke tests: the modules import and expose the expected surface.

These do not touch the network, the live database, or the downloaded media.
"""
import importlib

import pytest

MODULES = [
    "database",
    "discovery",
    "downloader",
    "instagram",
    "instagram_bridge",
    "instagram_worker",
    "sheets_sync",
]


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name):
    assert importlib.import_module(name) is not None


def test_database_exposes_catalogue_api():
    import database

    for name in ("connect", "initialize", "add_asset", "get_assets", "update_asset_status", "get_stats"):
        assert callable(getattr(database, name)), name


def test_instagram_url_helpers():
    import instagram

    assert instagram.is_instagram_url("https://www.instagram.com/reel/ABC123/")
    assert instagram.is_instagram_url("https://instagram.com/p/ABC123/")
    assert not instagram.is_instagram_url("https://example.com/reel/ABC123/")
    assert instagram.is_profile_url("https://www.instagram.com/someone/")
    assert not instagram.is_profile_url("https://www.instagram.com/reel/ABC123/")


def test_downloader_sanitises_folder_names():
    from downloader import safe_folder

    assert safe_folder("Creator: Name?", "fallback") == "Creator_ Name_"
    assert safe_folder("", "fallback") == "fallback"
