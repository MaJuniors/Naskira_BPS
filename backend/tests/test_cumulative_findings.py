from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from backend.app.database import Database


def finding(*, issue: str, evidence: str, page: int = 2) -> dict:
    return {
        "pdf_page": page,
        "book_page": "ii",
        "section": "Katalog",
        "severity": "minor",
        "evidence": evidence,
        "issue": issue,
        "suggestion": "Ubah format sesuai bentuk yang benar.",
        "guide_ref": "Pedoman resmi",
        "needs_verification": False,
    }


class CumulativeFindingTests(unittest.TestCase):
    def test_rescreen_adds_new_findings_and_keeps_existing_ids(self):
        with tempfile.TemporaryDirectory() as temporary:
            database = Database(Path(temporary) / "test.sqlite3")
            database.initialize()
            chat = database.create_chat("Publikasi")
            first = database.merge_findings(
                chat["id"],
                [finding(issue="Nomor katalog salah format.", evidence="9302020.11")],
            )
            original_id = first[0]["id"]

            repeated = database.merge_findings(
                chat["id"],
                [
                    finding(
                        issue="Format nomor katalog pada halaman ini keliru.",
                        evidence="Nomor katalog 9302020.11",
                    )
                ],
            )
            self.assertEqual(len(repeated), 1)
            self.assertEqual(repeated[0]["id"], original_id)

            expanded = database.merge_findings(
                chat["id"],
                [finding(issue="Terdapat spasi ganda pada judul.", evidence="Judul  Publikasi")],
            )
            self.assertEqual(len(expanded), 2)
            self.assertEqual(expanded[0]["id"], original_id)


if __name__ == "__main__":
    unittest.main()


class FindingOrderTests(unittest.TestCase):
    def test_findings_are_numbered_by_page_not_by_discovery_order(self):
        with tempfile.TemporaryDirectory() as temporary:
            database = Database(Path(temporary) / "test.sqlite3")
            database.initialize()
            chat = database.create_chat("Publikasi")
            # Rule checks finish first (pages 4 and 58), AI findings follow
            # later for earlier pages.
            database.merge_findings(
                chat["id"],
                [
                    finding(issue="ISSN memakai titik dua.", evidence="ISSN: 3063", page=4),
                    finding(issue="Istilah asing belum miring.", evidence="Nino", page=58),
                ],
            )
            saved = database.merge_findings(
                chat["id"],
                [
                    finding(issue="Metadata ganda.", evidence="Katalog 1", page=4),
                    finding(issue="Typo kata pengantar.", evidence="kebijkan", page=7),
                ],
            )
            pages = [item["pdfPage"] for item in saved]
            self.assertEqual(pages, sorted(pages))
            self.assertEqual(saved[0]["issue"], "ISSN memakai titik dua.")
