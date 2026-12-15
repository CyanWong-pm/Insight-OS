from pathlib import Path

from insight_os.research.lib import config


def test_config_template_contains_international_and_china_keys(tmp_path):
    path = config.ensure_config_template(tmp_path / ".env")
    text = path.read_text(encoding="utf-8")

    assert "GITHUB_TOKEN=" in text
    assert "OPENROUTER_API_KEY=" in text
    assert "XIAOHONGSHU_API_BASE=" in text
    assert "TIKHUB_API_KEY=" in text


def test_load_env_file_reads_quoted_values(tmp_path):
    path = Path(tmp_path) / ".env"
    path.write_text('GITHUB_TOKEN="abc"\nEMPTY=\nXIAOHONGSHU_API_BASE=token\n', encoding="utf-8")

    values = config.load_env_file(path)

    assert values["GITHUB_TOKEN"] == "abc"
    assert values["XIAOHONGSHU_API_BASE"] == "token"
    assert "EMPTY" not in values
