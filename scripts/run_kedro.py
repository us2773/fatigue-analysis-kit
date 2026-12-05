"""Run one pipeline and publish its exact output version after successful completion."""

import argparse
import json
import os
from pathlib import Path

from kedro.framework.session import KedroSession
from kedro.framework.startup import bootstrap_project


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--env", required=True)
    parser.add_argument("--pipeline", choices=["select_movie", "analyze", "extract_all_features", "json_response"], required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--params-json", default="{}")
    parser.add_argument("--load-versions-json", default="{}")
    args = parser.parse_args()
    root = Path.cwd()
    bootstrap_project(root)
    with KedroSession.create(project_path=root, env=args.env,
                             runtime_params=json.loads(args.params_json)) as session:
        context = session.load_context()
        catalog = context.config_loader["catalog"]
        session.run(pipeline_name=args.pipeline, load_versions=json.loads(args.load_versions_json))
        output = {"select_movie": "movie_list", "analyze": "filtered_integrated_feature",
                  "extract_all_features": "integrated_feature", "json_response": "json_response"}[args.pipeline]
        config = catalog[output]
        if args.pipeline != "select_movie" and not config.get("versioned"):
            raise ValueError(f"API output {output} must be versioned")
        manifest = {"pipeline": args.pipeline, "dataset": output,
                    "filepath": config["filepath"],
                    "version": session.session_id if config.get("versioned") else None}
        if args.pipeline == "select_movie":
            manifest["openface"] = {key: context.params["openface"][key] for key in
                                    ("input_dir", "temporary_dir", "result_dir", "au_model")}
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.manifest.with_suffix(".tmp")
    temporary.write_text(json.dumps(manifest), encoding="utf-8")
    os.replace(temporary, args.manifest)


if __name__ == "__main__":
    main()
