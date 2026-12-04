"""Exercise the real deploy wrapper with a fake kubectl (no cluster access)."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class DeployWrapperTests(unittest.TestCase):
    def run_wrapper(self, component="api", sha="a" * 40):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            log = work / "commands"
            binary = work / "kubectl"
            binary.write_text('#!/bin/bash\nprintf "%s\\n" "$*" >> "$COMMAND_LOG"\n'
                              'if [[ "$*" == *"--local"* ]]; then printf "kind: Deployment\\n"; fi\n'
                              'if [[ "$*" == *"apply -f -"* ]]; then cat >/dev/null; fi\n')
            binary.chmod(0o755)
            environment = dict(os.environ, PATH=f"{work}:{os.environ['PATH']}",
                               COMMAND_LOG=str(log), KUBECONFIG=str(work / "unused"),
                               MANIFEST_DIR=str(ROOT / "deploy/k8s"))
            result = subprocess.run(["bash", str(ROOT / "deploy/deploy-inanh24h"), component, sha],
                                    env=environment, capture_output=True, text=True)
            return result, log.read_text() if log.exists() else ""

    def test_api_applies_only_api_configuration_with_immutable_image(self):
        result, commands = self.run_wrapper()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("get secret inanh24h-r2", commands)
        self.assertIn("02-configmap-api.yaml", commands)
        self.assertIn("10-api-deployment.yaml", commands)
        self.assertIn("api=docker.io/bdt652/inanh:api-" + "a" * 40, commands)
        self.assertIn("rollout status deployment/api", commands)
        self.assertNotIn("20-web", commands)
        self.assertNotIn("ingress", commands)
        self.assertNotIn("01-secrets", commands)

    def test_web_does_not_reset_api(self):
        result, commands = self.run_wrapper("web")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("03-configmap-web.yaml", commands)
        self.assertIn("20-web-deployment.yaml", commands)
        self.assertNotIn("10-api", commands)
        self.assertNotIn("get secret", commands)

    def test_rejects_invalid_component_and_sha_before_cluster_access(self):
        for component, sha in [("minio", "a" * 40), ("api", "main")]:
            result, commands = self.run_wrapper(component, sha)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(commands, "")
