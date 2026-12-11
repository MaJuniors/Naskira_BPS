# Sumber referensi AI

Folder ini dapat diisi dengan file pedoman atau contoh pemantauan yang sudah
diverifikasi. Format yang didukung: `.pdf`, `.xlsx`, `.txt`, dan `.md`.

Saat backend dijalankan, file bawaan diindeks ke database dan cuplikan yang
relevan diberikan kepada model AI (Groq) saat cross-check kandidat temuan.
File publikasi biasa dan hasil chat tidak otomatis dianggap sebagai pedoman.

Sumber baru sebaiknya ditambah melalui tombol **Referensi AI** agar jenisnya
(pedoman resmi, contoh reviewer, atau pendukung) tersimpan dengan benar. Pada
Vercel, gunakan `DATABASE_URL` agar indeks unggahan tetap ada setelah cold start.
Unggahan langsung dapat dicari oleh RAG tanpa restart. Revisi dengan nama file
yang sama mengganti versi lama agar aturan lama dan baru tidak bercampur.

Paket menyertakan `Lampiran 6_juli.xlsx` sebagai contoh hasil pemantauan manusia
dan `Pedoman_Pembuatan_Publikasi_BPS_2023.txt` sebagai hasil ekstraksi teks
berlabel halaman dari PDF Pedoman Pembuatan Publikasi BPS Edisi 2023. File teks
memakai karakter form-feed sebagai pemisah halaman, sehingga parser dapat
menyimpan asal `PDF n` pada setiap cuplikan RAG.

PDF mentah tidak disertakan karena berukuran sekitar 35 MB dan melewati batas
upload Vercel. Sebelum dipakai di lingkungan instansi, pastikan versi pedoman
yang berlaku dan penggunaan contoh reviewer telah disetujui.
