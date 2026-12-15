#!/usr/bin/env python3
"""Create a separate Content Director brief from a read-only app draft revision."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Plan content and visual tasks without changing the source draft or producing images.")
    parser.add_argument("--project-root", type=Path, default=PROJECT_ROOT)
    parser.add_argument("--draft-id", required=True, help="Existing app draft ID")
    parser.add_argument("--revision", type=int, help="Pin this revision; default is current revision in one read-only transaction")
    parser.add_argument("--platform", default="wechat", help="Intended publication platform; does not publish")
    parser.add_argument("--reader", help="Reader for this brief; defaults to the app reader setting")
    parser.add_argument("--goal", default="帮助读者判断这个产品解决的问题、适用场景与证据边界", help="Reader understanding or decision goal")
    args = parser.parse_args(argv)
    if args.revision is not None and args.revision < 1:
        parser.error("--revision must be positive")
    for name in ("platform", "goal"):
        if not getattr(args, name).strip():
            parser.error(f"--{name} must be nonempty")
    if args.reader is not None and not args.reader.strip():
        parser.error("--reader must be nonempty")
    from insight_os.app.content_director import ContentPlanError, load_draft_snapshot, write_plan_bundle
    from insight_os.app.runtime import get_runtime_config, prepare_runtime
    from insight_os.research.lib.llm.providers import resolve_runtime

    root = args.project_root.resolve()
    try:
        snapshot = load_draft_snapshot(root, args.draft_id, args.revision)
        data = prepare_runtime(root)
        config = get_runtime_config(root)
        runtime, client = resolve_runtime(config)
        if client is None:
            raise ContentPlanError("No configured model client; configure the existing app model first")
        target = {"platform": args.platform.strip(), "reader": (args.reader if args.reader is not None else config["reader"]).strip(), "goal": args.goal.strip()}
        skill_path = root / "skills/content-director/SKILL.md"
        if not skill_path.is_file():
            raise ContentPlanError("Project Content Director SKILL.md is missing")
        output_root = (data / "content-plans").resolve()
        if not output_root.is_relative_to(data.resolve()):
            raise ContentPlanError("Content plan output directory must remain inside project app data")
        secrets = [value for key, value in config.items() if ("KEY" in key or "TOKEN" in key) and isinstance(value, str)]
        destination = write_plan_bundle(snapshot, target, client, runtime.model, skill_path.read_text(encoding="utf-8"),
                                        output_root, secrets=secrets, provider=runtime.provider)
        print(json.dumps({"status": "planned", "source_revision": snapshot["source_revision"],
                          "output_dir": str(destination.resolve()), "plan_json": str((destination / "plan.json").resolve()),
                          "plan_md": str((destination / "plan.md").resolve()), "generated_assets": 0}, ensure_ascii=False, indent=2))
        return 0
    except ContentPlanError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        # Do not print provider/config exception bodies or credential values.
        print(f"Content planning could not start ({type(exc).__name__}); check the draft, project paths and model settings.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
