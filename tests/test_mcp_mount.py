from hub.app import create_app

def test_mcp_mount_enabled(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"), internal_token="tok", enable_mcp=True)
    assert any(getattr(r, "path", "") == "/mcp" for r in app.routes)
