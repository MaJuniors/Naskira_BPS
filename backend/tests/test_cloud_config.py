from __future__ import annotations

import json
import tomllib
import unittest
from pathlib import Path

from backend.app.config import Settings


class CloudConfigTests(unittest.TestCase):
    def test_defaults_use_direct_ollama_cloud_and_no_embedded_key(self):
        current = Settings()
        self.assertEqual(current.ollama_base_url, "https://ollama.com")
        self.assertEqual(current.ollama_model, "gemma4:31b")
        self.assertEqual(current.ollama_analysis_model, "gemma4:31b")
        self.assertEqual(current.ollama_chat_model, "gpt-oss:20b")
        self.assertEqual(current.ollama_verifier_model, "gpt-oss:20b")
        self.assertEqual(current.ollama_api_key, "")

    def test_vercel_include_files_uses_supported_string_glob(self):
        project_dir = Path(__file__).resolve().parents[2]
        config = json.loads((project_dir / "vercel.json").read_text(encoding="utf-8"))
        include_files = config["functions"]["app.py"]["includeFiles"]
        self.assertIsInstance(include_files, str)
        self.assertIn("frontend/dist/**", include_files)
        self.assertIn("backend/knowledge/**", include_files)

    def test_vercel_keeps_python_dependency_auto_install_enabled(self):
        project_dir = Path(__file__).resolve().parents[2]
        config = json.loads((project_dir / "vercel.json").read_text(encoding="utf-8"))
        requirements = (project_dir / "requirements.txt").read_text(encoding="utf-8")
        pyproject = tomllib.loads(
            (project_dir / "pyproject.toml").read_text(encoding="utf-8")
        )

        self.assertNotIn("installCommand", config)
        self.assertNotIn("buildCommand", config)
        self.assertIn("fastapi==", requirements)
        self.assertIn("fastapi==0.116.1", pyproject["project"]["dependencies"])
        self.assertEqual(pyproject["tool"]["vercel"]["entrypoint"], "app:app")
        self.assertIn(
            "npm --prefix frontend ci",
            pyproject["tool"]["vercel"]["scripts"]["build"],
        )

    def test_vercel_python_version_is_pinned(self):
        project_dir = Path(__file__).resolve().parents[2]
        self.assertEqual((project_dir / ".python-version").read_text().strip(), "3.12")


if __name__ == "__main__":
    unittest.main()
