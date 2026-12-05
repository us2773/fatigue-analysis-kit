"""Sequential Compose adapter; HTTP admission and locking remain in app.py."""

import json
import math
import os
import subprocess
from pathlib import Path, PurePosixPath
from uuid import UUID

import pyarrow.parquet as parquet

from .models import AnalysisResponse, AnalysisResult


class AnalysisExecutionError(Exception):
    def __init__(self, code: str, stage: str, *, preserve_input: bool = False):
        super().__init__(code)
        self.code = code
        self.stage = stage
        self.preserve_input = preserve_input


class ComposeAnalyzer:
    mode = "real"
    result_pipeline = "analyze"

    def __init__(self, project_dir: Path, data_dir: Path, env: str, *,
                 version: str | None = None, parameter_set_id: str | None = None,
                 timeout: float = 600, compose_project: str = "fatigue-analysis-kit",
                 host_project_dir: str | None = None, openface_user: str | None = None):
        self.project_dir = project_dir.resolve()
        self.data_dir = data_dir.resolve()
        if not env or Path(env).name != env or env in {".", ".."}:
            raise ValueError("FF_API_ENV must be an experiment environment name")
        if timeout <= 0 or not math.isfinite(timeout):
            raise ValueError("Analysis timeout must be positive and finite")
        if not (self.project_dir / "compose.yaml").is_file():
            raise ValueError("FF_API_PROJECT_DIR must contain compose.yaml")
        self.env = env
        self.version = version
        self.parameter_set_id = parameter_set_id
        self.timeout = timeout
        self.openface_user = openface_user
        self.compose = ["docker", "compose", "--project-name", compose_project,
                        "--project-directory", str(self.project_dir),
                        "-f", str(self.project_dir / "compose.yaml")]
        self.child_env = os.environ.copy()
        self.child_env["STACK_DATA_DIR"] = str(self.data_dir)
        if host_project_dir:
            # Bind paths belong to the daemon host, not the API container.
            base = host_project_dir.rstrip("/\\").replace("\\", "/")
            self.child_env.update({
                "STACK_DATA_DIR": base + "/data", "STACK_SCRIPTS_DIR": base + "/scripts",
                "STACK_SELECTION_DIR": base + "/fatigued-face-space/src/fatigued_face_space/common",
                "STACK_CONF_DIR": base + "/fatigued-face-space/conf",
                "STACK_LOGGING_CONFIG": base + "/container-logging.yml",
            })

    def _remove_container(self, name: str) -> bool:
        try:
            removed = subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=30)
            if removed.returncode == 0:
                return True
            listed = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"],
                                    capture_output=True, text=True, timeout=30)
            return listed.returncode == 0 and name not in listed.stdout.splitlines()
        except (OSError, subprocess.SubprocessError):
            return False

    def _run_service(self, analysis_id: str, stage: str, service: str, args: list[str]):
        name = f"ff-api-{analysis_id}-{stage}"
        command = self.compose + ["run", "--rm", "--no-deps", "-T", "--name", name]
        if service == "kedro":
            command += ["--entrypoint", "python"]
        elif self.openface_user:
            command += ["--user", self.openface_user]
        command += [service, *args]
        log = self.data_dir / "02_intermediate/api_runs" / f"{analysis_id}.{stage}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        try:
            with log.open("wb") as stream:
                subprocess.run(command, cwd=self.project_dir, env=self.child_env,
                               stdout=stream, stderr=subprocess.STDOUT,
                               check=True, timeout=self.timeout)
        except (OSError, subprocess.SubprocessError) as exc:
            stopped = self._remove_container(name)
            code = "ANALYSIS_TIMEOUT" if isinstance(exc, subprocess.TimeoutExpired) else "ANALYSIS_FAILED"
            if not stopped:
                code = "ANALYSIS_STOP_UNCONFIRMED"
            raise AnalysisExecutionError(code, stage, preserve_input=not stopped) from exc

    def _output_path(self, manifest: dict, stage: str) -> Path:
        expected = {"select_movie": "movie_list", "analyze": "filtered_integrated_feature",
                    "extract_all_features": "integrated_feature", "json_response": "json_response"}[stage]
        if manifest.get("pipeline") != stage or manifest.get("dataset") != expected:
            raise ValueError("Unexpected pipeline output manifest")
        raw = PurePosixPath(manifest["filepath"])
        if raw.is_absolute():
            raw = raw.relative_to("/app")
        if not raw.parts or raw.parts[0] != "data" or ".." in raw.parts:
            raise ValueError("API output must be under the shared data directory")
        path = self.data_dir.joinpath(*raw.parts[1:])
        version = manifest.get("version")
        if stage != "select_movie":
            if not isinstance(version, str) or not version or "/" in version or "\\" in version or version in {".", ".."}:
                raise ValueError("Missing or invalid saved version")
            path = path / version / path.name
        return path

    def _kedro(self, analysis_id: str, stage: str, *, params=None, versions=None) -> dict:
        relative = f"02_intermediate/api_runs/{analysis_id}.{stage}.json"
        manifest_file = self.data_dir / relative
        if manifest_file.exists():
            raise ValueError("Refusing to reuse an earlier pipeline manifest")
        self._run_service(analysis_id, stage, "kedro", [
            "/scripts/run_kedro.py", "--env", self.env, "--pipeline", stage,
            "--manifest", f"/app/data/{relative}",
            "--params-json", json.dumps(params or {}),
            "--load-versions-json", json.dumps(versions or {}),
        ])
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        self._output_path(manifest, stage)
        return manifest

    def _extract_aus(self, video: Path) -> str:
        """受信した動画をOpenFaceとKedroに渡し、今回の分析で生成した結果を読み出す。"""
        analysis_id = UUID(video.stem).hex
        stage = "select_movie"
        try:
            selected = self._kedro(analysis_id, stage, params={
                "openface": {"input_ext": f"/*{video.suffix}"},
            })
            # KedroとAPIが同じ動画を選択したことを、OpenFaceの起動前に照合する。
            movies = json.loads(self._output_path(selected, stage).read_text(encoding="utf-8"))
            if movies != [video.stem]:
                raise AnalysisExecutionError("VIDEO_MISMATCH", stage)
            config = selected["openface"]
            expected_paths = {
                "input_dir": "data/01_raw/movie",
                "temporary_dir": "data/02_intermediate/openface_temporary",
                "result_dir": "data/02_intermediate/openface_result",
            }
            if any(str(config.get(key)).rstrip("/") != value for key, value in expected_paths.items()):
                raise ValueError("API and OpenFace must use the shared standard data paths")
            if config.get("au_model") not in {"static", "dynamic"}:
                raise ValueError("Unsupported OpenFace AU model")

            stage = "au_extraction"
            self._run_service(analysis_id, stage, "openface", [video.stem, config["au_model"]])
            return analysis_id
        except AnalysisExecutionError:
            raise
        except Exception as exc:
            raise AnalysisExecutionError("INVALID_ANALYSIS_OUTPUT", stage) from exc

    def extract_all(self, video: Path) -> dict[str, float | None]:
        analysis_id = self._extract_aus(video)
        stage = "extract_all_features"
        try:
            manifest = self._kedro(analysis_id, stage)
            table = parquet.read_table(self._output_path(manifest, stage))
            pandas_metadata = table.schema.pandas_metadata or {}
            index_columns = pandas_metadata.get("index_columns", [])
            if (table.num_rows != 1 or len(index_columns) != 1
                    or len(set(table.column_names)) != len(table.column_names)):
                raise ValueError("Expected one indexed movie with unique feature IDs")
            row = table.to_pylist()[0]
            if row.pop(index_columns[0]) != analysis_id:
                raise AnalysisExecutionError("ANALYSIS_ID_MISMATCH", stage)
            if not row:
                raise ValueError("No extracted features")
            return {
                key: float(value) if type(value) in (int, float) and math.isfinite(value) else None
                for key, value in row.items()
            }
        except AnalysisExecutionError:
            raise
        except Exception as exc:
            raise AnalysisExecutionError("INVALID_ANALYSIS_OUTPUT", stage) from exc

    def analyze(self, video: Path, pipeline: str) -> AnalysisResult:
        analysis_id = self._extract_aus(video)
        try:
            stage = "analyze"
            features = self._kedro(analysis_id, stage)

            # 共有ディレクトリには過去の結果もあるため、直前に保存した特徴量の版を指定する。
            stage = "json_response"
            response_manifest = self._kedro(
                analysis_id,
                stage,
                params={
                    "json_response": {
                        "analysis_id": analysis_id,
                        "expected_movie_name": video.name,
                        "analysis_version": self.version,
                        "parameter_set_id": self.parameter_set_id,
                    }
                },
                versions={"filtered_integrated_feature": features["version"]},
            )
            response = AnalysisResponse.model_validate_json(
                self._output_path(response_manifest, stage).read_text(encoding="utf-8")
            )
            if response.analysis_id != analysis_id:
                raise AnalysisExecutionError("ANALYSIS_ID_MISMATCH", stage)
            if response.result is None or not response.result.features:
                raise ValueError("JSON response contains no feature diagnostics")
            if (response.metadata.pipeline != "analyze"
                    or response.metadata.analysis_version != self.version
                    or response.metadata.parameter_set_id != self.parameter_set_id):
                raise ValueError("JSON response metadata does not match the request")
            return response.result
        except AnalysisExecutionError:
            raise
        except Exception as exc:
            raise AnalysisExecutionError("INVALID_ANALYSIS_OUTPUT", stage) from exc
