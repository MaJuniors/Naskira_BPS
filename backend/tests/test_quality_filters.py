from __future__ import annotations

import unittest

from backend.app.analysis_service import (
    AnalysisService,
    _crosscheck_finding_with_references,
    _filter_batch_findings,
    _high_confidence_text_rules,
    _guide_reference_is_grounded,
    _is_quick_chat,
    _is_noop_finding,
    _reference_chunk_matches_object,
    _requires_structured_follow_up,
    _select_relevant_findings,
    _suggestion_is_actionable,
)
from backend.app.pdf_service import (
    PdfBatch,
    PdfDocument,
    PdfPage,
    PdfTextBlock,
    build_batches,
)
from backend.app.schemas import finding_to_frontend, finding_to_internal


def finding(**overrides):
    base = {
        "pdf_page": 1,
        "book_page": "Tidak terdeteksi",
        "section": "Katalog",
        "severity": "minor",
        "evidence": "Sampul '9302020.11'; katalog '9302020.11'",
        "issue": (
            "Nomor katalog di sampul adalah '9302020.11', namun pada halaman "
            "katalog tertulis '9302020.11'."
        ),
        "suggestion": "Pastikan nomor katalog konsisten.",
        "guide_ref": "Perlu dicocokkan dengan pedoman",
        "needs_verification": False,
    }
    base.update(overrides)
    return base


class QualityFilterTests(unittest.TestCase):
    def setUp(self):
        self.batch = PdfBatch(
            start_page=1,
            end_page=2,
            pages=[
                PdfPage(1, "Nomor katalog 9302020.11"),
                PdfPage(2, "Nomor katalog 9302020.12"),
            ],
            text=(
                "HALAMAN PDF 1 Nomor katalog 9302020.11\n"
                "HALAMAN PDF 2 Nomor katalog 9302020.12"
            ),
        )

    def test_identical_comparison_is_rejected(self):
        self.assertTrue(_is_noop_finding(finding()))

    def test_different_comparison_is_retained(self):
        candidate = finding(
            evidence="Sampul '9302020.11'; katalog '9302020.12'",
            issue=(
                "Nomor katalog di sampul adalah '9302020.11', namun pada "
                "halaman katalog tertulis '9302020.12'."
            ),
            suggestion=(
                "Ubah nomor katalog pada halaman katalog dari '9302020.12' "
                "menjadi '9302020.11'."
            ),
        )
        self.assertFalse(_is_noop_finding(candidate))
        accepted, rejected = _filter_batch_findings(
            [candidate], self.batch, used_images=False
        )
        self.assertEqual(rejected, 0)
        self.assertEqual(len(accepted), 1)

    def test_clear_minor_typo_is_retained(self):
        batch = PdfBatch(
            start_page=4,
            end_page=4,
            pages=[PdfPage(4, "Publikasi ini di susun untuk memenuhi kebutuhan data.")],
            text="HALAMAN PDF 4 Publikasi ini di susun untuk memenuhi kebutuhan data.",
        )
        candidate = finding(
            pdf_page=4,
            section="Kata Pengantar",
            severity="minor",
            evidence="Tertulis 'di susun' pada kalimat pembuka.",
            issue="Kata kerja berimbuhan 'disusun' ditulis terpisah.",
            suggestion="Gabungkan penulisannya menjadi 'disusun'.",
        )
        accepted, rejected = _filter_batch_findings(
            [candidate], batch, used_images=False
        )
        self.assertEqual(rejected, 0)
        self.assertEqual(len(accepted), 1)
        self.assertEqual(accepted[0]["severity"], "minor")

    def test_false_title_subtitle_capitalization_from_screenshot_is_rejected(self):
        title = "LUAS PANEN DAN PRODUKSI JAGUNG DI INDONESIA"
        subtitle = "HASIL KSA AMATAN FEBRUARI 2026"
        batch = PdfBatch(
            start_page=3,
            end_page=3,
            pages=[PdfPage(3, f"{title}\n{subtitle}")],
            text=f"HALAMAN PDF 3\n{title}\n{subtitle}",
        )
        candidate = finding(
            pdf_page=3,
            section="Judul Tabel",
            evidence=f"Judul: '{title}'; Subjudul: '{subtitle}'.",
            issue=(
                "Judul menggunakan huruf kapital, sedangkan subjudul "
                "menggunakan huruf kecil."
            ),
            suggestion=(
                f"Ubah subjudul ('{subtitle}') menjadi huruf kapital sesuai "
                "gaya penulisan judul utama."
            ),
        )
        accepted, rejected = _filter_batch_findings(
            [candidate], batch, used_images=False
        )
        self.assertEqual(accepted, [])
        self.assertEqual(rejected, 1)

    def test_format_quote_must_preserve_exact_case_and_dash(self):
        batch = PdfBatch(
            start_page=2,
            end_page=2,
            pages=[PdfPage(2, "HASIL PEMERIKSAAN 2021–2025")],
            text="HALAMAN PDF 2 HASIL PEMERIKSAAN 2021–2025",
        )
        fabricated = finding(
            pdf_page=2,
            evidence="Tertulis 'hasil pemeriksaan 2021-2025'.",
            issue="Judul memakai huruf kecil dan hyphen untuk rentang tahun.",
            suggestion="Ubah menjadi 'HASIL PEMERIKSAAN 2021–2025'.",
        )
        accepted, rejected = _filter_batch_findings(
            [fabricated], batch, used_images=False
        )
        self.assertEqual(accepted, [])
        self.assertEqual(rejected, 1)

    def test_chart_labels_are_not_invented_as_one_sentence(self):
        page = PdfPage(
            4,
            "Idul Fitri:\n31 Maret – 1 April",
            blocks=[
                PdfTextBlock(1, (100, 100, 170, 115), ["Idul Fitri:"]),
                PdfTextBlock(2, (100, 220, 230, 235), ["31 Maret – 1 April"]),
            ],
            page_type="infographic_or_chart",
            needs_vision=True,
        )
        batch = PdfBatch(4, 4, [page], page.text, visual_page_numbers=[4])
        fabricated = finding(
            pdf_page=4,
            section="Gambar 7.3",
            evidence="Tertulis 'Idul Fitri: 31 Maret – 1 April'.",
            issue="Teks tergabung menjadi satu kalimat dan urutan teks keliru.",
            suggestion="Pisahkan kembali label peristiwa dan keterangan tanggalnya.",
            evidence_source="text_and_visual",
        )

        accepted, rejected = _filter_batch_findings(
            [fabricated], batch, used_images={4}
        )

        self.assertEqual(accepted, [])
        self.assertEqual(rejected, 1)

    def test_scrambled_unquoted_chart_extraction_is_rejected(self):
        page = PdfPage(
            6,
            "0,26 poin dibanding Juni 2026\n1,75 poin dibanding Juli 2025",
            blocks=[
                PdfTextBlock(1, (330, 300, 510, 315), ["0,26 poin dibanding Juni 2026"]),
                PdfTextBlock(2, (330, 325, 510, 340), ["1,75 poin dibanding Juli 2025"]),
            ],
            page_type="infographic_or_chart",
            needs_vision=True,
        )
        batch = PdfBatch(6, 6, [page], page.text, visual_page_numbers=[6])
        fabricated = finding(
            pdf_page=6,
            section="TPK Hotel",
            evidence="0,26poin1,75poin dibandingdibanding JuniJuli 20252026",
            issue="Teks mengalami penggabungan kata sehingga tidak terbaca.",
            suggestion="Pisahkan teks menjadi dua kalimat yang terbaca.",
            evidence_source="text_and_visual",
        )

        accepted, rejected = _filter_batch_findings(
            [fabricated], batch, used_images={6}
        )

        self.assertEqual(accepted, [])
        self.assertEqual(rejected, 1)

    def test_claimed_double_space_requires_literal_double_space(self):
        single = PdfBatch(
            start_page=1,
            end_page=1,
            pages=[PdfPage(1, "luas panen jagung pipilan")],
            text="HALAMAN PDF 1 luas panen jagung pipilan",
        )
        candidate = finding(
            evidence="Tertulis 'luas panen jagung pipilan'.",
            issue="Terdapat spasi berlebih antara kata panen dan jagung.",
            suggestion="Hapus spasi berlebih dan gunakan satu spasi.",
        )
        accepted, rejected = _filter_batch_findings(
            [candidate], single, used_images=False
        )
        self.assertEqual(accepted, [])
        self.assertEqual(rejected, 1)

        double = PdfBatch(
            start_page=1,
            end_page=1,
            pages=[PdfPage(1, "luas panen  jagung pipilan")],
            text="HALAMAN PDF 1 luas panen  jagung pipilan",
        )
        candidate["evidence"] = "Tertulis 'luas panen  jagung pipilan'."
        accepted, rejected = _filter_batch_findings(
            [candidate], double, used_images=False
        )
        self.assertEqual(rejected, 0)
        self.assertEqual(len(accepted), 1)
        self.assertIn("panen  jagung", accepted[0]["evidence"])

    def test_exact_dash_rules_are_generated_without_another_ai_call(self):
        batch = PdfBatch(
            start_page=7,
            end_page=7,
            pages=[
                PdfPage(
                    7,
                    "Tahun 2024-2025 dan 2021 - 2025. "
                    "ISSN 1234–5678. Rata–Rata pekerja non KUD.",
                )
            ],
            text=(
                "HALAMAN PDF 7 Tahun 2024-2025 dan 2021 - 2025. "
                "ISSN 1234–5678. Rata–Rata pekerja non KUD."
            ),
        )
        generated = _high_confidence_text_rules(batch)
        corrections = "\n".join(item["suggestion"] for item in generated)
        # Rentang tahun di narasi ("2024-2025") sudah benar: tidak ditandai.
        self.assertNotIn("2024 dan 2025", corrections)
        self.assertIn("2021–2025", corrections)
        title = PdfBatch(
            start_page=9,
            end_page=9,
            pages=[PdfPage(9, "Tabel 2.1 Produksi Jagung, 2024-2025")],
            text="HALAMAN PDF 9 Tabel 2.1 Produksi Jagung, 2024-2025",
        )
        title_fix = "\n".join(i["suggestion"] for i in _high_confidence_text_rules(title))
        self.assertNotIn("2024 dan 2025", title_fix)
        self.assertIn("ISSN 1234-5678", corrections)
        self.assertIn("Rata-Rata", corrections)
        self.assertIn("non-KUD", corrections)

        correct = PdfBatch(
            start_page=8,
            end_page=8,
            pages=[PdfPage(8, "Tahun 2024 dan 2025 serta 2021–2025. ISSN 1234-5678.")],
            text="HALAMAN PDF 8 Tahun 2024 dan 2025 serta 2021–2025. ISSN 1234-5678.",
        )
        self.assertEqual(_high_confidence_text_rules(correct), [])

    def test_unquoted_evidence_not_in_source_is_allowed_for_visual_description(self):
        candidate = finding(
            evidence="Logo tampak terlalu dekat dengan tepi atas.",
            issue="Jarak aman logo terhadap tepi tidak memadai.",
            suggestion="Tambah jarak logo terhadap tepi atas.",
        )
        accepted, rejected = _filter_batch_findings(
            [candidate], self.batch, used_images=True
        )
        self.assertEqual(rejected, 0)
        self.assertEqual(len(accepted), 1)

    def test_wrong_page_and_missing_quote_are_rejected(self):
        outside = finding(pdf_page=9)
        fabricated = finding(
            evidence="Tertulis '9999999.99' pada halaman katalog.",
            issue="Nomor katalog tidak sesuai.",
            suggestion="Gunakan nomor katalog yang terverifikasi.",
        )
        accepted, rejected = _filter_batch_findings(
            [outside, fabricated], self.batch, used_images=False
        )
        self.assertEqual(accepted, [])
        self.assertEqual(rejected, 2)

    def test_quote_must_exist_on_claimed_page(self):
        wrong_page = finding(
            pdf_page=1,
            evidence="Pada halaman ini tertulis '9302020.12'.",
            issue="Nomor katalog perlu diperbaiki.",
            suggestion="Gunakan nomor katalog yang telah disahkan.",
        )
        accepted, rejected = _filter_batch_findings(
            [wrong_page], self.batch, used_images=False
        )
        self.assertEqual(accepted, [])
        self.assertEqual(rejected, 1)

    def test_unquoted_text_claim_requires_page_overlap(self):
        fabricated = finding(
            evidence="Nama instansi salah ketik menjadi Badan Statistik Nasional.",
            issue="Nama instansi tidak sesuai.",
            suggestion="Gunakan nama resmi Badan Pusat Statistik.",
        )
        accepted, rejected = _filter_batch_findings(
            [fabricated], self.batch, used_images=False
        )
        self.assertEqual(accepted, [])
        self.assertEqual(rejected, 1)

    def test_missing_reference_cannot_produce_invented_guide(self):
        candidate = finding(
            evidence="Nomor katalog '9302020.11' tercantum pada halaman.",
            issue="Format nomor katalog perlu diverifikasi.",
            suggestion="Cocokkan format dengan nomor katalog yang disahkan.",
            guide_ref="Pedoman fiktif halaman 99",
        )
        accepted, rejected = _filter_batch_findings(
            [candidate], self.batch, used_images=False, has_references=False
        )
        self.assertEqual(rejected, 0)
        self.assertEqual(accepted[0]["guide_ref"], "Perlu dicocokkan dengan pedoman")

    def test_redundant_markdown_label_is_cleaned(self):
        cleaned = finding_to_internal(
            finding(suggestion="**Saran perbaikan: **Gunakan 9302020.12.")
        )
        self.assertEqual(cleaned["suggestion"], "Gunakan 9302020.12.")

    def test_vague_suggestion_is_rejected(self):
        candidate = finding(
            evidence="Sampul '9302020.11'; katalog '9302020.12'",
            issue="Nomor katalog '9302020.11' berbeda dengan '9302020.12'.",
            suggestion="Pastikan konsisten.",
        )
        accepted, rejected = _filter_batch_findings(
            [candidate], self.batch, used_images=False
        )
        self.assertEqual(accepted, [])
        self.assertEqual(rejected, 1)
        self.assertFalse(_suggestion_is_actionable("Pastikan konsisten."))

    def test_invented_reference_is_replaced_with_verification_label(self):
        candidate = finding(
            evidence="Nomor katalog '9302020.11' tercantum pada halaman.",
            issue="Format nomor katalog perlu ditinjau berdasarkan pedoman.",
            suggestion="Cocokkan nomor katalog dengan metadata resmi publikasi.",
            guide_ref="Pedoman Fiktif halaman 99",
        )
        accepted, rejected = _filter_batch_findings(
            [candidate],
            self.batch,
            used_images=False,
            has_references=True,
            reference_names={"Pedoman Pembuatan Publikasi 2023.pdf"},
        )
        self.assertEqual(rejected, 0)
        self.assertEqual(accepted[0]["guide_ref"], "Perlu dicocokkan dengan pedoman")
        self.assertTrue(accepted[0]["needs_verification"])
        self.assertTrue(
            _guide_reference_is_grounded(
                "Pedoman Pembuatan Publikasi 2023 halaman 12",
                {"Pedoman Pembuatan Publikasi 2023_fix.pdf"},
            )
        )

    def test_reference_crosscheck_labels_normative_and_example_sources(self):
        candidate = finding(
            evidence="Nomor katalog 9302020.11 tercantum pada halaman.",
            issue="Format nomor katalog perlu diperiksa.",
            suggestion="Cocokkan nomor katalog dengan metadata resmi.",
        )
        normative = _crosscheck_finding_with_references(
            candidate,
            [
                {
                    "name": "Pedoman Publikasi.pdf",
                    "source_type": "pdf",
                    "knowledge_kind": "official",
                    "page_label": "PDF 4-7",
                    "content": "Format nomor katalog publikasi harus cocok dengan metadata resmi.",
                }
            ],
        )
        self.assertTrue(normative["guide_ref"].startswith("Pedoman resmi:"))

        example = _crosscheck_finding_with_references(
            candidate,
            [
                {
                    "name": "Pemantauan Juli.xlsx",
                    "source_type": "xlsx",
                    "knowledge_kind": "reviewer",
                    "page_label": "Sheet 1, baris 2-10",
                    "content": "Nomor katalog publikasi dicocokkan dengan metadata resmi.",
                }
            ],
        )
        self.assertTrue(example["guide_ref"].startswith("Contoh pemantauan terkait:"))
        self.assertTrue(example["needs_verification"])

    def test_reference_crosscheck_keeps_unsupported_finding_without_extra_label(self):
        # Keyword RAG missing a chunk is not evidence against the finding, so
        # it no longer adds a "perlu verifikasi" label by itself.
        checked = _crosscheck_finding_with_references(finding(), [])
        self.assertEqual(
            checked["guide_ref"],
            "Belum ditemukan dukungan eksplisit pada referensi aktif",
        )
        self.assertEqual(checked["needs_verification"], finding()["needs_verification"])

    def test_reference_for_different_title_object_does_not_support_claim(self):
        self.assertFalse(
            _reference_chunk_matches_object(
                "Subjudul menggunakan huruf kecil dan perlu kapitalisasi.",
                "Judul tabel menggunakan Capitalize Each Word.",
            )
        )

    def test_grounded_reference_is_available_to_frontend(self):
        frontend = finding_to_frontend(finding(guide_ref="Pedoman rahasia, halaman 9"))
        self.assertEqual(frontend["guideRef"], "Pedoman rahasia, halaman 9")

    def test_first_batch_is_small_and_later_pages_are_grouped(self):
        document = PdfDocument(
            path=None,
            pages=[PdfPage(number, "A" * 5000) for number in range(1, 41)],
        )
        batches = build_batches(
            document,
            pages_per_batch=8,
            max_chars_per_batch=12000,
            max_chars_per_page=1500,
            first_batch_pages=3,
        )
        self.assertEqual((batches[0].start_page, batches[0].end_page), (1, 3))
        self.assertLessEqual(len(batches), 7)

    def test_follow_up_router_uses_ai_stream_for_questions(self):
        self.assertFalse(_requires_structured_follow_up("Kenapa temuan nomor 3 dianggap salah?"))
        self.assertTrue(_requires_structured_follow_up("Hapus temuan nomor 3"))
        self.assertTrue(_is_quick_chat("halo"))
        self.assertFalse(_is_quick_chat("Jelaskan temuan nomor 3"))

    def test_follow_up_context_selects_only_mentioned_findings(self):
        findings = [
            {"section": "Sampul", "issue": "Salah satu", "suggestion": "Ubah"},
            {"section": "Katalog", "issue": "Salah dua", "suggestion": "Ubah"},
            {"section": "Tabel", "issue": "Salah tiga", "suggestion": "Ubah"},
        ]
        selected = _select_relevant_findings("Cek temuan nomor 2", findings)
        self.assertEqual(selected, [findings[1]])

    def test_cancel_registry_stops_active_operation(self):
        class Provider:
            def __init__(self):
                self.cancelled = None

            def cancel(self, request_id):
                self.cancelled = request_id
                return True

        service = AnalysisService(database=None, provider=Provider(), settings=None)
        event, request_id = service._begin_operation("chat-1")
        self.assertTrue(service.cancel("chat-1"))
        self.assertTrue(event.is_set())
        self.assertEqual(service.provider.cancelled, request_id)
        self.assertTrue(request_id.startswith("chat-1:"))
        service._finish_operation("chat-1", event)


if __name__ == "__main__":
    unittest.main()
