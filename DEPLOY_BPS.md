# Penyerahan dan deployment ke server BPS

GitHub publik **tidak wajib**. Yang dibutuhkan server adalah source code atau
container image, konfigurasi rahasia, database, dan jalur jaringan. Untuk
produksi, repository Git privat milik BPS (GitLab, GitHub Enterprise, Azure
DevOps, atau layanan internal lain) lebih aman dan mudah diaudit daripada
memindahkan ZIP secara manual.

## Alur yang direkomendasikan

1. Tim TI membuat repository **privat** dan memasukkan source dari ZIP ini.
2. Pipeline CI menjalankan test backend dan build frontend.
3. Pipeline membangun `Dockerfile`, lalu mendorong image ke registry internal.
4. OpenShift/Kubernetes/VM menjalankan image tersebut tanpa `.env` di dalamnya.
5. Secret platform mengisi environment variables pada runtime.
6. Aplikasi dihubungkan ke PostgreSQL, HTTPS, SSO, logging, dan backup BPS.

Jika tim belum memakai Git, ZIP ini tetap dapat diserahkan dan image dapat
dibangun langsung dengan `docker build`. Kekurangannya adalah jejak versi,
review perubahan, rollback, dan otomatisasi deployment menjadi lebih sulit.

## Komponen minimum pilot internal

| Komponen | Kebutuhan |
|---|---|
| Runtime | Container/VM dengan Python 3.12; `Dockerfile` sudah membangun React dan FastAPI |
| Database | PostgreSQL dan `DATABASE_URL`; jangan memakai SQLite untuk banyak replica/pengguna |
| Domain | HTTPS melalui reverse proxy/Ingress milik BPS |
| Secrets | `GROQ_API_KEY` dan connection string disimpan di Secret Manager/OpenShift Secret |
| Jaringan | Akses keluar ke `https://api.groq.com` jika layanan Groq disetujui |
| Kapasitas upload | Atur `MAX_FILE_MB` dan batas body pada Ingress/reverse proxy secara konsisten |
| Penyimpanan | Database menyimpan chat, hasil, indeks, dan blob PDF pilot agar screening ulang tetap berfungsi |
| Operasional | Backup database, log terpusat, monitoring, pemindaian PDF, dan kebijakan retensi |

Untuk pilot satu pengguna/satu replica, SQLite dapat ditempatkan pada persistent
volume melalui `BPS_DATA_DIR=/data`. Untuk pemakaian pegawai, PostgreSQL tetap
direkomendasikan.

## Environment variables minimum

```env
GROQ_API_KEY=diisi-melalui-secret-platform
GROQ_ANALYSIS_MODEL=openai/gpt-oss-120b
GROQ_CHAT_MODEL=openai/gpt-oss-20b
GROQ_VERIFIER_MODEL=openai/gpt-oss-120b
DATABASE_URL=postgresql://user:password@host:5432/database
MAX_FILE_MB=50
MAX_ANALYSIS_MINUTES=20
REQUEST_BUDGET_SECONDS=0
CORS_ORIGINS=
```

`REQUEST_BUDGET_SECONDS=0` berarti satu permintaan boleh berjalan sampai
analisis selesai. Isi angka (detik) bila reverse proxy/ingress memutus koneksi
lebih cepat, misalnya 30 detik di bawah timeout proxy. PDF besar yang terhenti
karena batas ini menyimpan temuan parsial, lalu dapat dilanjutkan dengan pesan
"lanjutkan pemeriksaan".

Jika frontend dan backend berada pada domain yang sama, `CORS_ORIGINS` boleh
kosong. Jangan menaruh secret pada source, Git, frontend, atau container image.

## Build dan jalankan container

```bash
docker build -t naskira-bps:2.2.0 .
docker run --rm -p 8000:8000 --env-file .env naskira-bps:2.2.0
```

Buka `http://localhost:8000`. Endpoint liveness yang tidak memanggil AI adalah
`/api/live`; status Groq dan database dapat diperiksa di `/api/health`.

## Hal yang belum boleh dianggap production-ready

Versi ini belum memiliki login/SSO dan kepemilikan chat per pegawai. Jika satu
database dipakai bersama, riwayat saat ini dapat terlihat oleh semua pengguna
yang dapat mengakses aplikasi. Sebelum produksi, tim pengembang harus menambah:

- autentikasi SSO/OIDC/LDAP;
- kolom identitas pemilik dan otorisasi pada setiap chat/referensi;
- role admin untuk mengelola pedoman resmi;
- audit akses, unggah, hapus, dan unduh;
- object storage bila PDF asli memang harus disimpan;
- antrean worker bila banyak analisis berjalan bersamaan.

Terakhir, versi ini mengirim cuplikan teks halaman terpilih ke Groq API
(layanan cloud). Menempatkan web di server BPS tidak membuat inferensinya otomatis menjadi
lokal. Dokumen belum terbit hanya boleh diproses setelah penggunaan cloud
disetujui oleh pemilik risiko/keamanan informasi BPS. Bila tidak disetujui,
provider AI harus dialihkan ke layanan model internal BPS dan kontrak API-nya
disesuaikan.

Penyimpanan blob PDF di PostgreSQL memudahkan pilot dan pemeriksaan ulang, tetapi
bukan pilihan akhir untuk volume besar. Pada produksi, simpan objek PDF pada
storage yang disetujui BPS, simpan hanya pointer dan metadata di PostgreSQL,
serta tambahkan enkripsi, antivirus, retensi, dan audit akses.
