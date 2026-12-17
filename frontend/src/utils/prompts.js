export const DEFAULT_PROMPT_ON_EMPTY =
  "Periksa seluruh publikasi ini berdasarkan standardisasi publikasi BPS dan paparkan setiap temuan dengan halaman, bukti, masalah, serta saran perbaikannya.";

// "periksa ulang" dan "yang terlewat" memicu pemeriksaan ulang PDF di backend.
export const RESCREEN_PROMPT =
  "Periksa ulang seluruh publikasi ini dan tambahkan temuan yang terlewat.";

// Dikirim otomatis bila server berhenti di tengah dokumen karena batas waktu.
export const CONTINUE_PROMPT = "Lanjutkan pemeriksaan";
// Batas putaran otomatis per unggahan agar tidak berulang tanpa akhir.
export const MAX_AUTO_CONTINUE = 20;

export const FOLLOW_UP_SUGGESTIONS = [
  "Jelaskan temuan urgent dan dasar pedomannya",
  "Buat ringkasan temuan untuk atasan",
  "Cari temuan yang terlewat",
];
