"""Curated rule digest from the Pedoman and reviewer monitoring results.

The full Pedoman (566 KB) and Lampiran 6 Juli (1.4 MB) are too large to send
to the model and too noisy for keyword retrieval. This digest condenses the
rules that reviewers actually enforce into a short checklist with the Pedoman
PDF page for each rule, so the first (discovery) pass knows what to look for
and the verifier can cite a real source.
"""

from __future__ import annotations

PEDOMAN_NAME = "Pedoman_Pembuatan_Publikasi_BPS_2023.txt"
LAMPIRAN_NAME = "Lampiran 6_juli.xlsx"

BPS_RULE_DIGEST = f"""DAFTAR PERIKSA BPS (ringkasan {PEDOMAN_NAME}; nomor = halaman PDF Pedoman)
A. Judul tabel/gambar
 - Capitalize Each Word, kecuali kata tugas (di, ke, dari, dan, yang, untuk, pada, dengan, menurut, terhadap, antara). (PDF 105 e)
 - Satuan dalam kurung huruf kecil, mis. (persen), (rupiah), (juta ton). (PDF 106 g)
 - Rentang waktu memakai en dash (–) tanpa spasi, termasuk rentang bulan (Jan–Feb, Jan–Des). (PDF 74, 105 f)
 - Koma sebelum keterangan waktu; tanpa titik di akhir judul. (PDF 105 d, 106 j)
 - Tabel lanjutan cukup "Lanjutan Tabel X.Y" tanpa mengulang judul, judul kolom tetap ditampilkan. (PDF 106 k, 108 e)
 - Judul buku/bab berhuruf kapital semua harus konsisten di seluruh kata. (PDF 73)
B. Isi tabel dan simbol
 - Nol/tidak ada ditulis "–" (en dash), bukan "-"; data tidak tersedia "..."; data dapat diabaikan "~0"; angka diperbaiki "r"; angka sementara "*". (PDF 109–110)
 - Simbol menempel pada angka tanpa spasi; angka negatif memakai minus tanpa spasi. (PDF 109 d, 110)
 - Simbol baku cukup dijelaskan di Penjelasan Umum; catatan yang sama di bawah setiap tabel/gambar dihapus. (PDF 109 b, 111 c)
 - Simbol ~0 hanya untuk sel tabel; di narasi/infografis tulis angkanya (mis. 0,00%).
 - Angka rata kanan; titik pemisah ribuan, koma desimal. (PDF 109 e, 110 h)
 - Tabel berwarna tidak perlu garis horizontal; garis hanya bila judul kolom punya subjudul. (PDF 104)
C. Tata letak tabel (pola koreksi reviewer)
 - Sel stub/label bergabung dan angka pada baris berlabel lebih dari satu baris harus rata atas (top align).
 - Ada jarak antara judul tabel dan badan tabel; jarak antarbaris judul seragam antar-tabel.
 - Judul kolom (spanner) tidak boleh sekadar mengulang judul tabel.
 - Catatan dan sumber terbaca (ukuran huruf tidak terlalu kecil) dan diawali "Catatan:" / "Sumber:". (PDF 111)
D. Narasi
 - Istilah asing/daerah dicetak miring (mis. year-on-year, headline, core, volatile, persistent, standing crop). (PDF 116)
 - Kata ulang memakai tanda hubung (-), bukan en dash (EYD).
 - Typo, ejaan baku KBBI/EYD, spasi ganda, dan tanda baca. (PDF 116)
 - Angka di narasi harus sama dengan tabel/gambar. (PDF 116)
 - Infografis: tanda panah turun sudah menyatakan penurunan, jadi angka tidak perlu diberi tanda minus.

JANGAN DILAPORKAN (sering salah sasaran):
 - Perbedaan gaya antara judul utama dan subjudul, atau antara bagian yang memang berbeda fungsinya.
 - Saran "pastikan konsisten" tanpa dua nilai berbeda yang terlihat.
 - Kebenaran angka statistik (kecuali narasi berbeda dengan tabel pada halaman yang sama).
 - Istilah yang sudah baku dalam bahasa Indonesia (data, indeks, inflasi, standar, total, tren).
 - Teks yang tampak tergabung/terpotong hanya karena hasil ekstraksi PDF.
 - Nama diri, nama lembaga, dan singkatan resmi.
 - Rentang tahun di narasi/infografis yang memakai tanda hubung/en dash (mis. 2024–2025): sudah benar; jangan sarankan "2024 dan 2025". (Judul tabel/gambar diperiksa otomatis.)
 - Kata yang TIDAK tertulis persis di teks halaman. Bukti harus kutipan apa adanya; jangan mengarang salah ketik (mis. "Badang") yang tidak ada di PDF.
 - Penanda tata letak seperti "BLOK 3" atau "BARIS 2": itu label internal, bukan isi dokumen.
"""
