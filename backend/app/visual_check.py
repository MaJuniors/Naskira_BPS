"""Pemeriksaan visual halaman bergrafis (bendera, ikon, gambar) dengan model vision.

Model teks tidak bisa melihat gambar, padahal reviewer sering menandai bendera
negara yang salah, gambar buram, atau teks yang terpotong pada infografis.
Modul ini memilih sedikit halaman yang paling banyak memuat gambar kecil,
merendernya, lalu meminta model vision memeriksanya dalam SATU permintaan
(batas Groq: 3 gambar per permintaan; tiap gambar ~2K token, sehingga tetap di
bawah batas token per menit tier gratis).

Setiap temuan wajib menyebut label teks di dekat masalah (mis. nama negara)
yang benar-benar ada pada teks halaman tersebut; temuan tanpa label yang cocok
dibuang supaya model tidak mengarang.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

import fitz

VISUAL_SCHEMA = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "pdf_page": {"type": "integer"},
                    "label": {"type": "string"},
                    "issue": {"type": "string"},
                    "suggestion": {"type": "string"},
                },
                "required": ["pdf_page", "label", "issue", "suggestion"],
            },
        }
    },
    "required": ["findings"],
}

VISUAL_PROMPT = """Anda reviewer standardisasi publikasi BPS. Periksa HANYA aspek visual pada gambar halaman yang dilampirkan.

Laporkan hanya masalah yang jelas terlihat:
1. Bendera negara yang tidak sesuai dengan nama negara di sebelahnya: urutan/jumlah/warna garis salah, atau memakai varian berlambang padahal bendera nasional resmi polos (mis. Jerman = hitam-merah-emas polos tanpa elang; Thailand = merah-putih-biru-putih-merah dengan garis biru di tengah). Juga bendera yang buram/pecah atau warnanya pudar/bergeser dari warna resmi (mis. biru tampak ungu, merah tampak merah muda) dibanding bendera lain di halaman yang sama.
2. Gambar, ikon, atau logo yang buram, pecah (pixelated), terpotong, atau menutupi teks.
3. Teks yang terpotong, saling bertumpuk, atau keluar dari kotaknya.

Aturan:
- Kolom "label" WAJIB berisi teks yang tertulis persis di halaman tepat di dekat masalah (mis. nama negara "Thailand"). Jangan menulis label yang tidak ada di halaman.
- Jangan melaporkan isi angka, ejaan, gaya huruf, atau warna yang konsisten.
- Jika tidak ada masalah visual yang jelas, kembalikan daftar kosong. Lebih baik tidak melapor daripada menebak.
- Tulis issue dan suggestion dalam satu kalimat bahasa Indonesia.

Halaman yang dilampirkan berurutan: {pages}.
Teks pada halaman tersebut (untuk memilih label):
{texts}

Kembalikan JSON: {{"findings": [{{"pdf_page": n, "label": "...", "issue": "...", "suggestion": "..."}}]}}"""


def _canonical(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value or "").casefold()
    return re.sub(r"[^a-z0-9]+", "", normalized)


def select_visual_pages(path: Path, page_numbers: list[int], max_pages: int = 3) -> list[int]:
    """Halaman dengan gambar kecil terbanyak (bendera, ikon, logo)."""
    scored: list[tuple[int, int]] = []
    try:
        document = fitz.open(path)
    except Exception:
        return []
    try:
        for number in page_numbers:
            if not 1 <= number <= len(document):
                continue
            page = document[number - 1]
            area = page.rect.width * page.rect.height or 1.0
            try:
                info = page.get_image_info()
            except Exception:
                continue
            small = sum(
                1 for item in info if 0.0003 < fitz.Rect(item["bbox"]).get_area() / area < 0.08
            )
            if small >= 2:
                scored.append((small, number))
    finally:
        document.close()
    scored.sort(key=lambda item: (-item[0], item[1]))
    return sorted(number for _score, number in scored[: max(0, min(3, max_pages))])


def render_pages(path: Path, page_numbers: list[int], scale: float = 2.0) -> list[str]:
    """Render tanpa anotasi/komentar reviewer agar model melihat halaman aslinya."""
    import base64

    images: list[str] = []
    with fitz.open(path) as document:
        for number in page_numbers:
            if not 1 <= number <= len(document):
                continue
            pixmap = document[number - 1].get_pixmap(
                matrix=fitz.Matrix(scale, scale), alpha=False, annots=False
            )
            images.append(base64.b64encode(pixmap.tobytes("jpeg", jpg_quality=80)).decode("ascii"))
    return images


def build_visual_message(page_numbers: list[int], page_texts: dict[int, str], images: list[str]) -> dict:
    texts = "\n".join(
        "[PDF {}] {}".format(number, " ".join(page_texts.get(number, "").split())[:900])
        for number in page_numbers
    )
    return {
        "role": "user",
        "content": VISUAL_PROMPT.format(pages=", ".join(map(str, page_numbers)), texts=texts),
        "images": images,
    }


def grounded_visual_findings(raw: dict | None, page_texts: dict[int, str]) -> list[dict]:
    """Ubah keluaran model menjadi temuan; buang yang labelnya tidak ada di halaman."""
    findings: list[dict] = []
    seen: set[tuple[int, str]] = set()
    for item in (raw or {}).get("findings", []) or []:
        if not isinstance(item, dict):
            continue
        try:
            page = int(item.get("pdf_page"))
        except (TypeError, ValueError):
            continue
        label = str(item.get("label") or "").strip().strip("'\"")
        issue = str(item.get("issue") or "").strip()
        suggestion = str(item.get("suggestion") or "").strip()
        page_text = page_texts.get(page)
        key = _canonical(label)
        if page_text is None or len(key) < 3 or not issue or not suggestion:
            continue
        if key not in _canonical(page_text):
            continue
        if (page, key) in seen:
            continue
        seen.add((page, key))
        findings.append(
            {
                "pdf_page": page,
                "section": "Grafis/Infografis",
                "severity": "minor",
                "evidence": f"Gambar di dekat tulisan '{label}'.",
                "issue": issue[:300],
                "suggestion": suggestion[:300],
                "guide_ref": "Pemeriksaan visual halaman (pola koreksi reviewer: bendera/gambar)",
                "needs_verification": False,
                "evidence_source": "visual",
                "evidence_region": label[:80],
                "confidence": "medium",
                "_verified_rule": True,
                "_rule": "visual_check",
                "_bbox": None,
            }
        )
    return findings[:12]
