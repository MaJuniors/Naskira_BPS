import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import fitz

from backend.app.analysis_service import _filter_batch_findings
from backend.app.style_rules import build_style_context, detect_style_findings


def _make_pdf(path: Path) -> None:
    document = fitz.open()
    page = document.new_page(width=480, height=680)
    bold = "hebo"  # Helvetica-Bold
    page.insert_text((40, 60), "Tabel 8.1", fontname=bold, fontsize=10)
    page.insert_text((100, 60), "Perkembangan Jumlah Penumpang Kadar Air 14 persen", fontname=bold, fontsize=10)
    page.insert_text((100, 72), "(ribu orang), 2025–2026", fontname=bold, fontsize=10)
    # Table rows: label, values, a bare hyphen cell and a spaced revision mark.
    page.insert_text((40, 120), "2026", fontsize=8)
    page.insert_text((120, 120), "9.009,7", fontsize=8)
    page.insert_text((200, 120), "-", fontsize=8)
    page.insert_text((260, 120), "3.293,5", fontsize=8)
    page.insert_text((40, 135), "Januari", fontsize=8)
    page.insert_text((120, 135), "4.924,8", fontsize=8)
    page.insert_text((152, 132), "r", fontsize=4.5)
    page.insert_text((200, 135), "-9,86", fontsize=8)
    page.insert_text((260, 135), "1.782,6", fontsize=8)
    page.insert_text((40, 160), "Catatan: *Angka sementara", fontsize=7)
    page.insert_text((40, 200), "Inflasi ini cenderung persistent, dan bersifat umum.", fontsize=10)
    page.insert_text((40, 230), "Inflasi turun ~0% pada bulan ini.", fontsize=10)
    page.insert_text((40, 260), "Jan-Feb", fontsize=8)
    page.insert_text((120, 260), "---", fontsize=8)
    page.insert_text((200, 260), "---", fontsize=8)
    page.insert_text((260, 260), "5.162,7", fontsize=8)
    page.insert_text((40, 290), "CIF = Fob + Insurance + Freight.", fontsize=10)
    page.insert_text((40, 310), "Nilai ekspor U$4,04 miliar pada periode 2024-2025.", fontsize=10)
    page.insert_text((30, 340), ".", fontsize=10)
    document.save(path)
    document.close()


class StyleRuleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "contoh.pdf"
        _make_pdf(self.path)
        context = build_style_context(self.path)
        self.findings = detect_style_findings(self.path, [1], context)
        self.rules = {item["_rule"] for item in self.findings}

    def tearDown(self):
        self.temp.cleanup()

    def test_table_hyphen_cell_must_be_en_dash(self):
        self.assertIn("table_dash", self.rules)

    def test_new_reviewer_patterns_from_export_import_chapters(self):
        by_rule = {item["_rule"]: item for item in self.findings}
        self.assertIn("month_range", by_rule)
        self.assertIn("Jan–Feb", by_rule["month_range"]["suggestion"])
        dash = next(i for i in self.findings if i["_rule"] == "table_dash")
        self.assertIn("sel/baris", dash["issue"])
        self.assertIn("'2026'", dash["evidence"])
        self.assertIn("FOB", by_rule["acronym_case"]["suggestion"])
        self.assertIn("US$4,04", by_rule["currency_typo"]["suggestion"])
        self.assertIn("stray_dot", by_rule)
        # Rentang tahun 2024-2025 bukan bulan: tidak ditandai sebagai month_range.
        self.assertFalse(any("2024" in i["evidence"] for i in self.findings if i["_rule"] == "month_range"))

    def test_revision_mark_separated_from_number(self):
        mark = [item for item in self.findings if item["_rule"] == "mark_spacing"]
        self.assertTrue(mark)
        self.assertIn("4.924,8r", mark[0]["suggestion"])

    def test_note_for_standard_symbol_is_flagged_for_removal(self):
        notes = [item for item in self.findings if item["_rule"] == "standard_symbol_note"]
        self.assertTrue(notes)
        # Tanpa halaman Penjelasan Umum di dokumen, temuan tetap perlu dicek.
        self.assertTrue(notes[0]["needs_verification"])

    def test_title_word_must_be_capitalized_but_units_in_parentheses_are_not(self):
        words = [item["evidence"] for item in self.findings if item["_rule"] == "title_case"]
        self.assertTrue(any("'persen'" in evidence for evidence in words))
        self.assertFalse(any("'ribu'" in evidence or "'orang'" in evidence for evidence in words))

    def test_foreign_term_not_italic(self):
        italic = [item for item in self.findings if item["_rule"] == "foreign_italic"]
        self.assertTrue(any("persistent" in item["evidence"] for item in italic))

    def test_tilde_zero_outside_table(self):
        self.assertIn("tilde_percent", self.rules)

    def test_rule_findings_survive_model_oriented_filters(self):
        page = SimpleNamespace(
            number=1,
            text="",
            exact_segments=[],
            needs_vision=True,
            book_page_candidate="12",
            blocks=[],
        )
        batch = SimpleNamespace(pages=[page], text="", start_page=1, end_page=1)
        accepted, rejected = _filter_batch_findings(
            self.findings, batch, used_images=set(), has_references=False
        )
        self.assertEqual(rejected, 0)
        self.assertEqual(len(accepted), len(self.findings))
        self.assertTrue(all("Pedoman" in item["guide_ref"] or "reviewer" in item["guide_ref"] for item in accepted))


class DoubledGlyphTests(unittest.TestCase):
    def test_faux_bold_text_is_collapsed_but_numbers_alone_are_not(self):
        from backend.app.pdf_service import collapse_doubled_glyphs

        self.assertEqual(collapse_doubled_glyphs("TToottaall 1100 13.427,6"), "Total 10 13.427,6")
        self.assertEqual(collapse_doubled_glyphs("Total 1100 2200"), "Total 1100 2200")


class SchemaSectionTests(unittest.TestCase):
    def test_layout_block_label_never_reaches_the_user(self):
        from backend.app.schemas import _clean_section

        self.assertEqual(_clean_section("BLOK 4"), "Teks halaman")
        self.assertEqual(_clean_section("[BLOK 2 | x=1] Tabel 2"), "Tabel 2")


if __name__ == "__main__":
    unittest.main()


class FunctionWordFilterTests(unittest.TestCase):
    def test_model_finding_capitalizing_function_word_is_rejected(self):
        from backend.app.analysis_service import _finding_contradicts_evidence

        wrong = {
            "evidence": "Tertulis 'Penduduk menurut Kelompok Umur'.",
            "issue": "Kata menurut pada judul tabel menggunakan huruf kecil.",
            "suggestion": "Ubah 'menurut' menjadi 'Menurut'.",
        }
        right = {
            "evidence": "Tertulis 'Kadar Air 14 persen'.",
            "issue": "Kata persen pada judul belum kapital.",
            "suggestion": "Ubah 'persen' menjadi 'Persen'.",
        }
        self.assertTrue(_finding_contradicts_evidence(wrong))
        self.assertFalse(_finding_contradicts_evidence(right))


class TotalRowAndNoteTests(unittest.TestCase):
    def test_total_row_with_different_colour_is_flagged(self):
        from backend.app.style_rules import StyleContext, _rule_total_row_style

        dark, mid = (0.96, 0.51, 0.2), (0.98, 0.64, 0.42)
        context = StyleContext(
            total_rows=[
                (1, "Total", (0, 0, 1, 1), dark, 0xFFFFFF),
                (1, "Total Impor", (0, 2, 1, 3), dark, 0xFFFFFF),
                (2, "Total Nonmigas", (0, 0, 1, 1), mid, 0x231F20),
                (2, "Total 10", (0, 2, 1, 3), mid, 0x231F20),
                (2, "Total 13", (0, 4, 1, 5), mid, 0x231F20),
            ]
        )
        self.assertEqual(_rule_total_row_style(1, context), [])
        flagged = _rule_total_row_style(2, context)
        self.assertEqual(len(flagged), 3)
        self.assertIn("putih", flagged[0]["suggestion"])


class LampiranRuleTests(unittest.TestCase):
    def test_lampiran_patterns(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "lampiran.pdf"
            document = fitz.open()
            page = document.new_page(width=480, height=680)
            page.insert_text((40, 60), "Tabel 2.1", fontname="hebo", fontsize=10)
            page.insert_text((100, 60), "Luas Panen Jagung (Ribu Hektare), 2024-2025", fontname="hebo", fontsize=10)
            page.insert_text((40, 200), "Sumber : Survei KSA", fontsize=7)
            page.insert_text((40, 220), "Catatan:", fontsize=7)
            page.insert_text((40, 260), "Inflasi naik 2.5% y on y.", fontsize=10)
            page.insert_text((40, 280), "Katalog BPS 1234567", fontsize=10)
            page.insert_text((40, 300), "ISSN: 2502-8227", fontsize=10)
            document.new_page(width=480, height=680).insert_text((230, 660), "iv", fontsize=9)
            document.save(path)
            document.close()
            context = build_style_context(path)
            rules = {item["_rule"] for item in detect_style_findings(path, [1, 2], context)}
        for expected in (
            "title_two_years", "title_unit_case", "colon_space", "empty_note",
            "decimal_point", "yony_hyphen", "katalog_format", "issn_colon", "blank_page_number",
        ):
            self.assertIn(expected, rules)
