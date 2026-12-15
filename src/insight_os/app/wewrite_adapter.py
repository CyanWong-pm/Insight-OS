"""Optional, offline-only bridge to a separately installed WeWrite renderer."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess


def render_wewrite_variant(data_dir: Path, source: Path, destination: Path) -> bool:
    """Add a styled variant without changing the canonical revision export.

    The isolated preview installation is optional; unavailable or failed style
    conversion never changes the Markdown or canonical article.html. No WeChat
    credential, publishing command, network fetch or global installation is used.
    """
    project = Path(__file__).resolve().parents[3]
    integration = project / ".insight/integrations/wewrite-pilot"
    executable = integration / "venv/bin/python"
    theme = integration / "state/themes/insight-evidence.yaml"
    data_dir = data_dir.resolve()
    if not data_dir.is_relative_to(project) or not executable.is_file() or not theme.is_file():
        return False
    if not source.resolve().is_relative_to(data_dir) or not destination.resolve().is_relative_to(data_dir):
        raise ValueError("排版输入和产物必须位于本项目应用目录内")
    env = os.environ.copy()
    # Reuse module bytecode across export directories. A fresh cache for every
    # revision recompiles the optional renderer and can exhaust its time limit.
    bytecode = (integration / "cache/pycache").resolve()
    if not bytecode.is_relative_to(project):
        return False
    env.update(WEWRITE_HOME=str(integration / "state"), TMPDIR=str(data_dir / "tmp"),
               PYTHONPYCACHEPREFIX=str(bytecode))
    # Explicitly disable upstream's default disclosure, which claims hands-on
    # validation. The canonical article carries its own truthful scope note.
    code = (
        "from pathlib import Path; import sys; "
        "from wewrite.toolkit.theme import load_theme; "
        "from wewrite.toolkit.converter import WeChatConverter,preview_html,make_paste_safe; "
        "theme=load_theme('insight-evidence'); theme._raw_data['aigc_footer']=False; "
        "result=WeChatConverter(theme=theme).convert_file(sys.argv[1]); "
        "Path(sys.argv[2]).write_text(preview_html(make_paste_safe(result.html),theme),encoding='utf-8')"
    )
    try:
        completed = subprocess.run([str(executable), "-c", code, str(source), str(destination)],
                                   cwd=project, env=env, timeout=45, capture_output=True, check=False)
        if completed.returncode == 0 and destination.is_file():
            return True
    except (OSError, subprocess.TimeoutExpired):
        pass
    destination.unlink(missing_ok=True)
    return False
