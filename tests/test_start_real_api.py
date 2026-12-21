import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")

DOCKER = r'''#!/usr/bin/env bash
printf '%s\n' "$*" >> "$DOCKER_LOG"
if [[ ${FF_ANALYSIS_MODE+x} ]]; then
  echo 'inherited analysis mode was not cleared' >&2
  exit 9
fi
if [[ " $* " == *" config --environment "* ]]; then
  cat .env
fi
'''


@unittest.skipUnless(os.name == "posix" and BASH, "Requires a Unix Bash environment")
class StartRealApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "scripts").mkdir()
        (self.root / "bin").mkdir()
        shutil.copyfile(ROOT / "scripts/start-real-api.sh", self.root / "scripts/start-real-api.sh")
        docker = self.root / "bin/docker"
        docker.write_text(DOCKER)
        docker.chmod(0o755)
        self.log = self.root / "docker.log"
        self.env = {**os.environ, "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}",
                    "DOCKER_LOG": str(self.log), "FF_ANALYSIS_MODE": "wrong"}

    def invoke(self, mode, *args, ff_env="experiment"):
        (self.root / ".env").write_text(f"FF_ANALYSIS_MODE={mode}\nFF_ENV={ff_env}\n")
        return subprocess.run([BASH, str(self.root / "scripts/start-real-api.sh"), *args],
                              cwd=self.root, env=self.env, text=True, capture_output=True)

    def calls(self):
        return self.log.read_text().splitlines()

    def prepare_real(self):
        (self.root / "fatigued-face-space/conf/experiment").mkdir(parents=True)
        (self.root / "fatigued-face-space/pyproject.toml").touch()

    def test_sample_starts_without_real_dependencies(self):
        result = self.invoke("sample")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls()
        self.assertTrue(calls[-1].endswith("up --build api"))
        self.assertFalse(any("compose.real.yaml" in call for call in calls))
        self.assertFalse(any("build kedro" in call or "pull openface" in call for call in calls))
        self.assertTrue((self.root / "data/01_raw/movie").is_dir())

    def test_no_build_and_config_follow_selected_mode(self):
        for mode in ("sample", "real"):
            with self.subTest(mode=mode, action="config"):
                self.log.unlink(missing_ok=True)
                result = self.invoke(mode, "--config")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual("compose.real.yaml" in self.calls()[-1], mode == "real")
                self.assertTrue(self.calls()[-1].endswith("config api"))
        self.log.unlink(missing_ok=True)
        result = self.invoke("sample", "--no-build")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.calls()[-1].endswith("up --no-build --pull never api"))

    def test_invalid_mode_and_missing_real_configuration_fail(self):
        result = self.invoke("invalid")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Set FF_ANALYSIS_MODE", result.stderr)
        result = self.invoke("real")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Initialize the analysis submodule", result.stderr)
        self.prepare_real()
        result = self.invoke("real", ff_env="../experiment")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Set FF_ENV", result.stderr)

    @unittest.skipUnless(Path('/var/run/docker.sock').is_socket(), "Requires a local Docker socket")
    def test_real_build_and_no_build_start_in_foreground(self):
        self.prepare_real()
        result = self.invoke("real")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls()
        self.assertTrue(any(call.endswith("build kedro") for call in calls))
        self.assertTrue(any(call.endswith("pull openface") for call in calls))
        self.assertIn("compose.real.yaml", calls[-1])
        self.assertTrue(calls[-1].endswith("up --build api"))
        self.log.unlink()
        result = self.invoke("real", "--no-build")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.calls()[-1].endswith("up --no-build --pull never api"))
        self.assertFalse(any("build kedro" in call or "pull openface" in call for call in self.calls()))


if __name__ == "__main__":
    unittest.main()
