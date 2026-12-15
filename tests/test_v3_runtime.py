from insight_os.app import runtime


def test_public_page_capture_is_project_scoped_explicit_configuration(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "_env_file", lambda _: {})
    assert runtime.get_runtime_config(tmp_path).get("capture_public_pages") is False
    runtime.write_runtime_config(tmp_path, {"capture_public_pages": True})
    assert runtime.get_runtime_config(tmp_path)["capture_public_pages"] is True
    assert runtime.get_public_settings(tmp_path)["capture_public_pages"] is True
