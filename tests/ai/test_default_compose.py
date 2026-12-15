"""Check startup using temporary credentials without starting any containers."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class DefaultComposeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("docker"), "Docker Compose required")
    def test_graph_and_sentiment_start_with_default_compose(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = Path("pipelines/knowledge/snapshot/manifest.json")
            for path in (manifest, Path("scripts/dev/prepare_messaging.py"), Path("scripts/ai/local_stack.py")):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / path, root / path)
            prepare = [sys.executable, "scripts/ai/local_stack.py", "prepare"]
            subprocess.run(prepare, cwd=root, check=True, capture_output=True)
            env_file = root / ".env.microservices"
            env = {k: v for k, v in os.environ.items() if not k.startswith(("AI_", "REVIEW_", "COMPOSE_"))}

            def services():
                result = subprocess.run(
                    ["docker", "compose", "--env-file", str(env_file), "-f", "compose.yml", "config", "--format", "json"],
                    cwd=ROOT, env=env, check=True, capture_output=True,
                )
                return json.loads(result.stdout)["services"]

            stack = services()
            ai = stack["ai-service"]
            self.assertEqual(ai["depends_on"]["neo4j"]["condition"], "service_healthy")
            self.assertEqual(ai["environment"]["AI_GRAPH_URI"], "bolt://neo4j:7687")
            self.assertEqual(ai["environment"]["AI_GRAPH_RELEASE_ID"],
                             json.loads((root / manifest).read_bytes())["graph"]["release_id"])
            password = ai["environment"]["AI_GRAPH_PASSWORD"]
            self.assertTrue(password and stack["neo4j"]["environment"]["NEO4J_AUTH"] == "neo4j/" + password)
            worker = stack["review-worker"]
            self.assertEqual(worker["command"], ["python", "-m", "review_service.worker"])
            self.assertEqual(worker["environment"]["REVIEW_SENTIMENT_BACKEND"], "sklearn")
            self.assertEqual(worker["environment"]["REVIEW_SENTIMENT_FALLBACK_BACKEND"], "transformers")
            for name in ("review-service", "review-worker"):
                self.assertEqual(stack[name]["build"]["target"], "sentiment-demo")
                mounts = {v["target"] for v in stack[name]["volumes"] if v["read_only"]}
                self.assertEqual(len(mounts), 2)

            subprocess.run(prepare, cwd=root, check=True, capture_output=True)
            self.assertTrue(services()["ai-service"]["environment"]["AI_GRAPH_PASSWORD"] == password)
