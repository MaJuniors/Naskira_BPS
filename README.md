# Naskira — Asisten Standardisasi Publikasi BPS v2.2

Aplikasi React + FastAPI untuk memeriksa standardisasi publikasi BPS melalui
Groq API (model `openai/gpt-oss-20b`). Versi ini tidak memerlukan model lokal.

> **Privasi:** cuplikan teks PDF dan referensi dikirim ke Groq untuk
> inferensi. Jangan gunakan dokumen belum dipublikasikan sebelum layanan cloud
> disetujui secara tertulis oleh BPS dan telah melalui penilaian keamanan data.

## Deploy paling sederhana: GitHub → Vercel

1. Ekstrak ZIP, lalu unggah seluruh folder proyek ke repository GitHub privat.
2. Di Vercel pilih **Add New → Project → Import Git Repository**.
3. Pilih preset **FastAPI** dan biarkan **Root Directory** tetap `/`.
   Pada **Build & Deployment Settings**, pastikan Build Command, Install Command,
   dan Output Directory memakai **Default** (jangan aktifkan Override). Build
   frontend sudah diatur melalui `pyproject.toml` setelah dependency Python
   selesai dipasang.
4. Buka **Settings → Environment Variables**, lalu isi:

   ```env
   GROQ_API_KEY=isi_key_akun_anda
   GROQ_ANALYSIS_MODEL=openai/gpt-oss-20b
   GROQ_CHAT_MODEL=openai/gpt-oss-20b
   GROQ_VERIFIER_MODEL=openai/gpt-oss-20b
   MAX_FILE_MB=50
   ```

   Model ID wajib memakai format Groq lengkap `openai/gpt-oss-20b`, bukan
   `gpt-oss:20b`. Jangan menambahkan `rewrites` ke `vercel.json`: preset
   FastAPI sudah merutekan semua request ke aplikasi. Rewrite ke `/app.py`
   membuat semua endpoint API menjawab **Not Found**.

5. Untuk upload PDF hingga 50 MB, buka **Storage → Create → Blob**, pilih akses
   **Private**, hubungkan ke project, dan centang **Add a read-write token env
   var** agar `BLOB_READ_WRITE_TOKEN` tersedia. Tanpa Blob, batas upload di
   Vercel tetap 4 MB.

6. Agar riwayat dan referensi unggahan tidak hilang, isi `DATABASE_URL` dengan
   connection string PostgreSQL. Tanpa variabel ini Vercel hanya memakai
   filesystem sementara.
7. Klik **Deploy**, buka URL Vercel, lalu klik indikator status AI.
8. Uji `halo`, unggah PDF kecil, batalkan satu proses, unggah referensi, dan
   unduh **Hasil XLSX**.

Jika deployment lama pernah memakai Build Command manual, hapus override itu
di **Settings → Build and Deployment**, lalu lakukan redeploy tanpa build cache.
Build log yang benar memuat proses pemasangan dependency Python sebelum build
Vite.

API key tidak pernah dibaca frontend dan tidak boleh dimasukkan ke GitHub.
Gunakan `.env.example` sebagai daftar konfigurasi, bukan tempat key.

### Mengaktifkan riwayat persisten di Vercel

1. Buka project Vercel → **Storage/Marketplace**.
2. Tambahkan provider PostgreSQL (misalnya Neon atau Supabase) dan hubungkan ke
   project.
3. Pastikan ada environment variable bernama `DATABASE_URL`. Jika integrasi
   memberi nama berbeda, buat `DATABASE_URL` dan salin connection URI provider
   ke nilainya.
4. Terapkan ke **Production and Preview**, simpan sebagai secret, lalu redeploy.
5. Setelah deploy, footer sidebar harus berubah dari **Riwayat sementara**
   menjadi **Riwayat tersimpan**.

Integrasi storage Vercel dapat menyuntikkan credential secara otomatis, tetapi
nama variabel setiap provider dapat berbeda. Jangan menampilkan connection URI
di screenshot atau menyimpannya di repository.

## Batas Vercel untuk versi testing

- Vercel Functions membatasi request body 4.5 MB. Karena itu PDF hingga 50 MB
  diunggah browser langsung ke Vercel Blob (private) dengan token sementara
  dari `/api/uploads/blob-token`; function hanya menerima nama blob, mengunduh
  ke `/tmp`, memvalidasi PDF, lalu langsung menghapus blob. Tanpa
  `BLOB_READ_WRITE_TOKEN`, upload langsung ke function dibatasi 4 MB. Upload
  **Referensi AI** tetap melalui function (maksimal 4 MB di Vercel).
- Durasi maksimum Hobby Function adalah 300 detik. Pemeriksaan panjang dapat
  berhenti pada checkpoint dan menyimpan hasil parsial.
- Filesystem Function hanya dapat ditulis di `/tmp` dan tidak persisten.
- Tanpa `DATABASE_URL`, SQLite `/tmp` hanya cocok untuk demo sesaat;
  chat dan referensi dapat hilang saat cold start atau berpindah instance.
- PDF pilot disimpan sebagai blob database agar bisa diperiksa ulang pada
  deployment stateless. Produksi sebaiknya memindahkan PDF ke object storage
  internal/terkelola dan menerapkan aturan retensi.
- Untuk produksi pegawai BPS, gunakan Postgres terkelola/internal, object
  storage yang disetujui, autentikasi/SSO, antrean kerja, audit log, dan aturan
  retensi. Vercel testing ini belum menggantikan desain produksi internal.

Referensi resmi platform:

- Groq API: <https://console.groq.com/docs/api-reference>
- Vercel Blob client upload: <https://vercel.com/docs/vercel-blob/client-upload>
- Vercel FastAPI: <https://vercel.com/docs/frameworks/backend/fastapi>
- Vercel Function limits: <https://vercel.com/docs/functions/limitations>

## Pembagian peran dua model

| Peran | Default | Alasan |
|---|---|---|
| Pencarian kandidat dan visual | `gemma4:31b` | Multimodal; membaca teks dan gambar halaman kompleks |
| Cross-check teks | `gpt-oss:20b` | Penalaran teks untuk menyaring kandidat |
| Chat/follow-up | `gpt-oss:20b` | Respons streaming dengan konteks ringkas |

Klaim visual tetap diverifikasi oleh Gemma karena GPT-OSS 20B bersifat teks.
Direct Ollama Cloud API menggunakan identifier tanpa akhiran CLI `-cloud`.
`OLLAMA_MODEL` masih diterima sebagai fallback untuk deployment lama, tetapi
konfigurasi baru sebaiknya memakai tiga variabel model di atas.

Ollama Cloud belum mendukung field Structured Outputs/JSON Schema. Karena itu,
aplikasi meminta satu objek JSON melalui kontrak prompt, lalu memvalidasi hasil
dengan schema Pydantic di backend sebelum temuan dapat disimpan atau ditampilkan.

## Cara kerja analisis

Setiap kelompok halaman melewati alur berikut:

1. ekstraksi teks dan pemetaan halaman buku/PDF;
2. AI mencari kandidat major maupun minor secara luas;
3. RAG mengambil potongan paling relevan dari pedoman resmi, contoh reviewer,
   dan referensi pendukung;
4. model verifier melakukan cross-check kandidat terhadap dokumen dan RAG;
5. filter lokal memvalidasi halaman, kutipan, angka identik, kapitalisasi,
   spasi, batas blok/baris, serta hyphen/en dash sebelum hasil disimpan.

Kandidat yang terbukti ada tetapi belum memiliki dasar normatif kuat tetap
ditampilkan sebagai **Perlu verifikasi** agar recall tidak menjadi nihil.
Klaim layout hanya diperbolehkan bila gambar halaman benar-benar dikirim.

Halaman grafik, tabel padat, hasil scan, atau halaman dengan urutan ekstraksi
rendah dipilih secara dinamis untuk pemeriksaan gambar. Teks dari blok atau
baris visual berbeda tidak boleh digabung menjadi satu kalimat.

Perintah seperti `periksa ulang`, `adakah lagi?`, `cek halaman PDF 6`, atau
`saya menemukan ... di halaman 4` menjalankan screening baru terhadap PDF yang
sama. Temuan baru ditambahkan tanpa menghapus temuan lama, kecuali pengguna
secara eksplisit meminta penghapusan atau koreksi.

File referensi baru langsung dipecah dan dimasukkan ke indeks RAG tanpa restart.
Jenis referensi dapat dipilih saat unggah:

- **Pedoman resmi BPS** — sumber normatif utama;
- **Hasil pemantauan reviewer** — contoh penerapan, bukan aturan otomatis;
- **Referensi pendukung** — konteks tambahan.

Paket menyertakan dua sumber bawaan:

- `Pedoman_Pembuatan_Publikasi_BPS_2023.txt`, hasil ekstraksi berlabel halaman
  dari PDF pedoman yang diberikan, sebagai **pedoman resmi**;
- `Lampiran 6_juli.xlsx` sebagai **contoh reviewer**.

PDF pedoman asli berukuran sekitar 35 MB, sehingga tidak dapat diunggah melalui
Vercel yang membatasi request sekitar 4,5 MB. Versi teks page-aware di atas
tetap memungkinkan RAG menunjuk halaman PDF sumber dan jauh lebih cepat
diindeks. Pada server BPS/local dengan batas upload yang memadai, PDF/XLSX/TXT/MD
lain dapat diunggah melalui tombol **Referensi AI**.

Hasil ekspor mengikuti pola pemantauan: satu publikasi satu baris dan seluruh
koreksi per halaman berada di satu sel **Catatan** yang di-wrap.

## Mengapa riwayat dapat hilang

Vercel Function bersifat stateless. Tanpa `DATABASE_URL`, SQLite berada di
`/tmp`, sehingga data dapat hilang ketika function cold start atau request
masuk ke instance lain. Sidebar kini menampilkan **Riwayat sementara** pada
kondisi tersebut. Setelah PostgreSQL aktif, indikator berubah menjadi
**Riwayat tersimpan**.

PostgreSQL membuat data persisten, tetapi versi ini belum mempunyai login dan
kepemilikan chat per pegawai. Karena itu mode tersebut hanya aman untuk testing
terbatas. Riwayat privat seperti GPT/Gemini memerlukan SSO, identitas pemilik,
dan pemeriksaan izin pada setiap operasi API.

## Deployment ke server BPS

GitHub publik tidak diperlukan. BPS dapat menerima source ZIP atau container
image, tetapi repository Git privat internal direkomendasikan untuk audit,
review, rollback, dan CI/CD. `Dockerfile` sudah disiapkan untuk pilot pada
container/VM/OpenShift. Kebutuhan PostgreSQL, HTTPS, secret, SSO, jaringan,
retensi, dan batas keamanan produksi dijelaskan di [DEPLOY_BPS.md](DEPLOY_BPS.md).

## Menjalankan secara lokal tanpa Ollama

Persyaratan: Python 3.11/3.12 dan Node.js 20+.

Windows PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# Isi GROQ_API_KEY di .env
npm --prefix frontend ci
npm --prefix frontend run build
uvicorn app:app --reload --port 8000
```

macOS/Linux menggunakan `source .venv/bin/activate` dan
`cp .env.example .env` untuk dua langkah yang setara.

Buka <http://127.0.0.1:8000>. Secara lokal PDF hingga 50 MB diunggah langsung ke
backend; Vercel Blob hanya diperlukan di Vercel.

Untuk pengembangan frontend dengan hot reload:

```bash
npm --prefix frontend run dev
```

Vite meneruskan `/api` ke FastAPI port 8000.

## Konfigurasi penting

Lihat `.env.example`. Pengaturan yang paling sering diubah:

- `GROQ_API_KEY`, `GROQ_ANALYSIS_MODEL`, `GROQ_CHAT_MODEL`, dan
  `GROQ_VERIFIER_MODEL` (variabel `OLLAMA_*` lama tidak dipakai lagi);
- `MAX_FILE_MB` (maksimal 50) dan `BLOB_READ_WRITE_TOKEN` untuk upload besar;
- `DATABASE_URL` untuk penyimpanan persisten di Vercel;
- `MAX_ANALYSIS_PAGES` untuk membatasi demo;
- `VISUAL_ANALYSIS` dan `VISUAL_MAX_PAGES`;
- `PAGES_PER_BATCH`, `MAX_CHARS_PER_BATCH`, dan batas token.

## Struktur source

```text
app.py                          entry point FastAPI/Vercel
Dockerfile                     image untuk VM/OpenShift/Kubernetes
DEPLOY_BPS.md                  checklist handover dan produksi internal
pyproject.toml                  dependency dan build hook resmi Vercel
vercel.json                     konfigurasi deployment
frontend/                       React + Vite
backend/app/main.py             route API dan static frontend
backend/app/analysis_service.py pipeline kandidat, RAG, cross-check, cancel
backend/app/ollama_provider.py  direct Ollama Cloud API + streaming
backend/app/database.py         SQLite lokal/preview
backend/app/postgres_database.py Postgres persisten opsional
backend/app/knowledge_service.py parser dan indeks referensi
backend/app/pdf_service.py      ekstraksi dan pemetaan halaman
backend/app/export_service.py   XLSX satu publikasi per baris
backend/tests/                  unit dan integration tests
frontend/public/                logo Naskira dan favicon
```

## Verifikasi sebelum presentasi

```bash
python -m unittest discover -s backend/tests -v
npm --prefix frontend run build
```

Status `/api/health` harus menunjukkan `ai.status = ready`. Hasil AI tetap
merupakan kandidat; reviewer manusia memutuskan koreksi final.
