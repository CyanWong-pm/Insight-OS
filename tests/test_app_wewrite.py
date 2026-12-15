from pathlib import Path

import pytest

from insight_os.app.wewrite_adapter import render_wewrite_variant


def test_real_optional_renderer_keeps_truthful_scope(tmp_path):
    project = Path(__file__).resolve().parents[1]
    if not (project / ".insight/integrations/wewrite-pilot/venv/bin/python").is_file():
        pytest.skip("Optional project-local WeWrite preview installation is unavailable")
    if not tmp_path.resolve().is_relative_to(project):
        pytest.skip("Run with project-local --basetemp for optional renderer")
    data = tmp_path / "app"
    data.mkdir()
    (data / "tmp").mkdir()
    source = data / "article.md"
    source.write_text("# 可追溯的产品判断\n\n官网称该工具提供工作流。\n\n资料范围：仅公开网页，未做产品功能测试。\n", encoding="utf-8")
    output = data / "wechat.html"
    assert render_wewrite_variant(data, source, output)
    html = output.read_text(encoding="utf-8")
    assert "仅公开网页" in html
    assert "作者进行了实测验证" not in html
    assert "style=" in html


def test_renderer_rejects_export_outside_app_data(tmp_path):
    project = Path(__file__).resolve().parents[1]
    if not (project / ".insight/integrations/wewrite-pilot/venv/bin/python").is_file():
        pytest.skip("Optional renderer unavailable")
    data = project / ".insight/app"
    with pytest.raises(ValueError):
        render_wewrite_variant(data, data / "source.md", project / "outside.html")
