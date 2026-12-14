from __future__ import annotations

import json
import os
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app import config as config_module
from backend.app.config import Settings


class CloudConfigTests(unittest.TestCase):
    def test_defaults_use_groq_models_and_no_embedded_key(self):
        with patch.dict(os.environ, {}, clear=False):
            for name in (
                "GROQ_ANALYSIS_MODEL",
                "GROQ_CHAT_MODEL",
                "GROQ_VERIFIER_MODEL",
                "GROQ_API_KEY",
            ):
                os.environ.pop(name, None)
            current = Settings(
                groq_analysis_model=config_module._groq_model(
                    "GROQ_ANALYSIS_MODEL", config_module.DEFAULT_GROQ_ANALYSIS_MODEL
                ),
                groq_chat_model=config_module._groq_model("GROQ_CHAT_MODEL"),
                groq_verifier_model=config_module._groq_model(
                    "GROQ_VERIFIER_MODEL", config_module.DEFAULT_GROQ_ANALYSIS_MODEL
                ),
                groq_api_key=os.getenv("GROQ_API_KEY", ""),
            )
        self.assertEqual(current.groq_base_url, "https://api.groq.com/openai/v1")
        self.assertEqual(current.groq_analysis_model, "openai/gpt-oss-120b")
        self.assertEqual(current.groq_chat_model, "openai/gpt-oss-20b")
        self.assertEqual(current.groq_verifier_model, "openai/gpt-oss-120b")
        self.assertEqual(current.groq_api_key, "")

    def test_ollama_style_model_id_is_mapped_to_groq_id(self):
        with patch.dict(os.environ, {"GROQ_CHAT_MODEL": "gpt-oss:20b"}):
            self.assertEqual(config_module._groq_model("GROQ_CHAT_MODEL"), "openai/gpt-oss-20b")
        with patch.dict(os.environ, {"GROQ_CHAT_MODEL": "openai/gpt-oss-120b"}):
            self.assertEqual(
                config_module._groq_model("GROQ_CHAT_MODEL"), "openai/gpt-oss-120b"
            )

    def test_source_has_no_hardcoded_groq_key(self):
        app_dir = Path(__file__).resolve().parents[1] / "app"
        for source in app_dir.glob("*.py"):
            self.assertNotRegex(source.read_text(encoding="utf-8"), r"gsk_[A-Za-z0-9]{20,}")

    def test_vercel_has_no_catch_all_rewrite_to_app_py(self):
        # The FastAPI preset builds one function named "fastapi" and routes
        # every request to it itself. A rewrite to /app.py turns every API
        # path into "/app.py" before it reaches FastAPI, which answers 404.
        project_dir = Path(__file__).resolve().parents[2]
        config = json.loads((project_dir / "vercel.json").read_text(encoding="utf-8"))
        self.assertNotIn("rewrites", config)
        self.assertNotIn("routes", config)
        self.assertEqual(config["functions"]["app.py"]["maxDuration"], 300)

    def test_pdf_limit_is_50_mb_and_direct_body_limit_fits_vercel(self):
        current = Settings(max_file_mb=50, direct_upload_max_mb=4, blob_read_write_token="")
        self.assertEqual(current.max_file_bytes, 50 * 1024 * 1024)
        self.assertEqual(current.upload_mode, "direct")
        self.assertEqual(current.pdf_max_mb, 4)
        with_blob = Settings(
            max_file_mb=50, direct_upload_max_mb=4, blob_read_write_token="vercel_blob_rw_x_y"
        )
        self.assertEqual(with_blob.upload_mode, "blob")
        self.assertEqual(with_blob.pdf_max_mb, 50)
        self.assertEqual(with_blob.direct_upload_mb, 4)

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
