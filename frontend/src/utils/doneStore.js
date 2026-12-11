// Penanda "sudah diperbaiki" per temuan. Disimpan di browser (localStorage)
// karena backend belum menyimpan status perbaikan; tanda tidak ikut pindah
// ke perangkat atau browser lain.

const STORAGE_KEY = "naskira-fixed-findings";

export function loadFixedFindings() {
  try {
    const parsed = JSON.parse(window.localStorage.getItem(STORAGE_KEY) || "{}");
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

export function saveFixedFindings(value) {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(value));
  } catch {
    // Mode privat atau kuota penuh: tanda tetap berlaku selama halaman terbuka.
  }
}

export function findingKey(finding, index) {
  return String(finding?.id || `${finding?.pdfPage || 0}-${index}`);
}
